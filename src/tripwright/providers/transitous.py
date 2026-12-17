"""Transitous (MOTIS) transport, adapted from the October 21 transit service."""

from __future__ import annotations

import os
import re
import unicodedata
from dataclasses import dataclass, replace
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from . import coverage
from .base import Itinerary, Leg, Place, Sourced
from .common import HTTPProvider, ProviderError, RollingBudget, SharedLookups, budgeted, gather_cancel, validate_limit, validate_place

MODES = ("TRAM,SUBWAY,FERRY,BUS,COACH,RAIL,HIGHSPEED_RAIL,LONG_DISTANCE,NIGHT_RAIL,"
         "REGIONAL_FAST_RAIL,REGIONAL_RAIL,SUBURBAN,FUNICULAR,AERIAL_LIFT,CABLE_CAR,OTHER")
ATTRIBUTION = ("Public transport data: Transitous, MOTIS and the transport data providers listed at https://transitous.org/sources/; "
               "map data © OpenStreetMap contributors. Non-commercial use only.")
COORD = re.compile(r"^\s*(-?\d+(?:\.\d+)?)\s*,\s*(-?\d+(?:\.\d+)?)\s*$")
# Transitous's terms (https://transitous.org/api/): more than 720 of these in 24 hours needs the maintainers' agreement.
ROUTING = ("v6/plan", "v1/one-to-many", "v1/one-to-all")
ROUTING_PER_DAY = 720
RAIL_MODES = {"RAIL", "HIGHSPEED_RAIL", "LONG_DISTANCE", "NIGHT_RAIL", "REGIONAL_FAST_RAIL", "REGIONAL_RAIL", "SUBURBAN"}
STATION_WORDS = {"hbf": "hbf", "hauptbahnhof": "hbf", "bahnhof": "bahnhof", "bahnhst": "bahnhof", "bhf": "bahnhof",
                 "bf": "bahnhof", "station": "bahnhof"}
HUB = re.compile(r"hauptbahnhof|bahnhof|bahnhst|\bhbf\b|\bbhf\b|busterminal|busbahnhof|\bzob\b|station|terminal", re.I)

# Single-point recognition table for carpool / organized hitchhiking networks published as BUS in GTFS feeds
# (not guaranteed fixed-timetable buses). Add new operator or line keywords here; matched case-insensitively
# with a left word boundary against agency/route/line names (never stop names or headsigns, so a regular bus
# serving a "P+R Covoiturage" stop is not misclassified).
CARPOOL_TERMS: tuple[str, ...] = (
    "covoit",
    "carpool",
    "rideshar",
    "mitfahr",
    "rezopouce",
    "rezo pouce",
    "auto-stop",
    "autostop",
    "blablacar daily",
    "blablalines",
    "karos",
    "klaxit",
)
_CARPOOL_CHECK_MODES = frozenset({"BUS", "COACH", "FLEX", "OTHER", "ODM", "ON_DEMAND", "CARPOOL"})


def _fold_ascii(text: str) -> str:
    return "".join(ch for ch in unicodedata.normalize("NFKD", text) if not unicodedata.combining(ch)).casefold()


def is_carpool_text(text: str | None) -> bool:
    if not text:
        return False
    folded = _fold_ascii(str(text))
    return any(re.search(rf"(?<![a-z0-9]){re.escape(term)}", folded) for term in CARPOOL_TERMS)


def is_carpool_leg(item: dict) -> bool:
    """Whether a raw MOTIS leg is a carpool/rideshare line rather than a guaranteed fixed-timetable service."""
    raw_mode = str(item.get("mode") or "").upper()
    if raw_mode == "CARPOOL":
        return True
    if raw_mode not in _CARPOOL_CHECK_MODES:
        return False
    return any(
        is_carpool_text(item.get(field))
        for field in ("agencyName", "displayName", "routeShortName", "routeLongName", "tripShortName")
    )


def is_carpool(itinerary: Itinerary) -> bool:
    """Whether an itinerary uses any carpool/rideshare leg."""
    return any(leg.mode == "carpool" or bool(leg.extra.get("carpool")) for leg in itinerary.legs)


def usage_path() -> Path:
    """Where the route searches of the last 24 hours are counted across processes: TRIPWRIGHT_TRANSITOUS_USAGE, else
    the user's cache directory."""
    given = os.environ.get("TRIPWRIGHT_TRANSITOUS_USAGE")
    if given:
        return Path(given)
    return Path(os.environ.get("XDG_CACHE_HOME") or Path.home() / ".cache") / "tripwright" / "transitous-routing.log"


def shared_folder(usage: Path) -> Path:
    """Where the answers and pacing shared across processes live: TRIPWRIGHT_TRANSITOUS_SHARED, else beside the
    route-search counter (on a server, the data volume)."""
    given = os.environ.get("TRIPWRIGHT_TRANSITOUS_SHARED")
    return Path(given) if given else usage.parent / "transitous-shared"


def headsign(value) -> str | None:
    """A vehicle's destination sign, or None when the feed's value names nothing (Postbus 541 and 546 send "0")."""
    text = str(value or "").strip()
    return text if re.search(r"[^\W\d_]", text) else None


def words(text: str) -> set[str]:
    found = {word for word in re.split(r"[\W_]+", text.casefold()) if word}
    return {STATION_WORDS.get(word, word) for word in found}


def _folded_words(text: str) -> set[str]:
    folded = "".join(ch for ch in unicodedata.normalize("NFKD", text) if not unicodedata.combining(ch))
    return words(folded)


def _valid_iana(name: str | None) -> str | None:
    if not name or not isinstance(name, str) or name.startswith("Etc/"):
        return None
    try:
        ZoneInfo(name)
    except ZoneInfoNotFoundError:
        return None
    return name


def coords_timezone(lat: float, lon: float) -> str | None:
    """Offline IANA timezone for land coordinates via tzfpy (MIT code, ODbL data); ocean Etc/* zones return None."""
    if not (-90.0 <= lat <= 90.0 and -180.0 <= lon <= 180.0):
        return None
    try:
        import tzfpy
    except (ImportError, OSError):
        return None

    return _valid_iana(tzfpy.get_tz(float(lon), float(lat)))


def origin_timezone(resolved: dict) -> tuple[str, str] | None:
    """Return `(iana_zone, source)` for a resolved stop, cross-checking upstream `tz` against coordinates.

    When coordinates yield a valid land timezone that differs from the upstream stop's `tz`, the coordinate timezone
    wins so a wrong feed `tz` cannot shift departure times. Falls back to upstream `tz` when coordinates are absent or
    yield no land zone (e.g. ocean or unavailable `tzfpy`)."""
    upstream_tz = _valid_iana(resolved.get("tz"))
    lat, lon = resolved.get("lat"), resolved.get("lon")
    coords_tz = coords_timezone(float(lat), float(lon)) if lat is not None and lon is not None else None
    if coords_tz is not None:
        if upstream_tz is not None and coords_tz == upstream_tz:
            return upstream_tz, "origin_stop"
        return coords_tz, "origin_coords"
    if upstream_tz is not None:
        return upstream_tz, "origin_stop"
    return None


@dataclass(frozen=True)
class ResolvedEnd:
    sourced: Sourced[dict]
    hits: tuple[Place, ...] = ()
    raw_hits: tuple[Place, ...] = ()
    chosen: Place | None = None
    constrained: bool = False


@dataclass(frozen=True)
class ResolvedPair:
    origin: ResolvedEnd
    destination: ResolvedEnd


def _is_station(place: Place, *, has_modes: bool = False) -> bool:
    if has_modes and not place.modes:
        return False
    return bool((RAIL_MODES | {"COACH"}) & set(place.modes)) or bool(HUB.search(place.name))


def _is_local(text: str, place: Place) -> bool:
    said = _folded_words(text)
    return any(area_words and area_words <= said for area in place.areas for area_words in [_folded_words(area)])


def _credible(text: str, place: Place, *, has_modes: bool = False) -> bool:
    return _is_station(place, has_modes=has_modes) or (_is_local(text, place) and bool(place.modes))


def _top_hits(text: str, hits: list[Place]) -> list[Place]:
    said = words(text)
    if not hits:
        return []
    best_overlap = max(len(words(place.name) & said) for place in hits)
    return [place for place in hits if len(words(place.name) & said) == best_overlap]


def _anchor_country(end: ResolvedEnd) -> str | None:
    if end.chosen is None or not end.raw_hits:
        return None
    countries = {hit.country for hit in end.raw_hits}
    if len(countries) != 1 or None in countries:
        return None
    said = end.sourced.value["said"]
    has_modes = any(hit.modes for hit in end.raw_hits)
    if _credible(said, end.chosen, has_modes=has_modes):
        return next(iter(countries))
    return None


def _station_countries(hits: tuple[Place, ...]) -> set[str]:
    has_modes = any(hit.modes for hit in hits)
    return {hit.country for hit in hits if hit.country and _is_station(hit, has_modes=has_modes)}


def _blocked_weak_constrain(end: ResolvedEnd, other: ResolvedEnd) -> bool:
    """True when `end` is a weak/non-station pick that could match `other`'s country (or share a station country
    with a multi-country `other`), but `other` was not used as an anchor because its upstream hits span multiple
    countries or include unlocated stops."""
    if end.chosen is None or other.chosen is None or not end.raw_hits or not other.raw_hits:
        return False
    other_cc = {hit.country for hit in other.raw_hits}
    if len(other_cc) == 1 and None not in other_cc:
        return False
    said = end.sourced.value["said"]
    has_modes = any(hit.modes for hit in end.raw_hits)
    if _is_station(end.chosen, has_modes=has_modes) and end.sourced.value.get("how") != "closest name":
        return False
    if other.chosen.country and end.chosen.country != other.chosen.country:
        same_cc = [hit for hit in end.raw_hits if hit.country == other.chosen.country]
        if same_cc and _credible(said, ranked(said, same_cc)[0][0], has_modes=has_modes):
            return True
    other_top = _top_hits(other.sourced.value["said"], list(other.hits))
    other_top_cc = {hit.country for hit in other_top if hit.country}
    if len(other_top_cc) > 1 and (_station_countries(end.raw_hits) & _station_countries(other.raw_hits)):
        return True
    return False


def stop_candidates(hits: list[Place], limit: int = 5) -> list[dict]:
    """Candidate stops for an ambiguous end, rail/hub stops first while preserving upstream order within tier."""
    has_modes = any(hit.modes for hit in hits)
    ordered = sorted(enumerate(hits), key=lambda pair: (not _is_station(pair[1], has_modes=has_modes), pair[0]))
    seen: set[str | None] = set()
    output = []
    for _, place in ordered:
        if place.id in seen:
            continue
        seen.add(place.id)
        item = {"name": place.name, "country": place.country, "stop_id": place.id}
        if place.areas:
            item["area"] = ", ".join(place.areas[:2])
        if place.modes:
            item["modes"] = list(place.modes)
        output.append(item)
        if len(output) >= limit:
            break
    return output


def ambiguous_ends(pair: ResolvedPair, *, empty_results: bool = False) -> dict[str, dict]:
    """Identify text ends whose stop resolution cannot be trusted.

    Before routing (`empty_results=False`): flags multi-country collisions with weak/closest-name picks,
    cross-country weak picks, and a multi-country peer when it could not anchor an ambiguous weak pick,
    so the caller does not route to the wrong continent or pick a wrong timezone.
    After an empty routing result (`empty_results=True`, excluding known coverage gaps): also flags `closest name`,
    cross-country non-exact picks, non-credible stops, and multi-station cities where a bare city name matched one
    terminus among several (e.g. Paris -> Paris-Est / Paris-Nord).
    """
    flagged: dict[str, dict] = {}
    for end_name, end, other in (("origin", pair.origin, pair.destination), ("destination", pair.destination, pair.origin)):
        if end.chosen is None or not end.raw_hits:
            continue
        said = end.sourced.value["said"]
        how = end.sourced.value["how"]
        chosen = end.chosen
        other_cc = other.sourced.value.get("country")
        has_countries = any(hit.country for hit in end.hits) or any(hit.country for hit in end.raw_hits)
        has_modes = any(hit.modes for hit in end.raw_hits)
        top = _top_hits(said, list(end.hits))
        top_cc = {hit.country for hit in top if hit.country}
        has_unlocated = any(hit.country is None for hit in top) and bool(top_cc)
        multi_country = len(top_cc) > 1 or has_unlocated
        cross_country = bool(other_cc and ((chosen.country and chosen.country != other_cc) or (chosen.country is None and has_unlocated)))
        credible = _credible(said, chosen, has_modes=has_modes)
        why: str | None = None
        if not empty_results:
            if has_countries:
                if multi_country and (how == "closest name" or not credible):
                    why = "multiple_countries"
                elif cross_country and (not credible or (how == "closest name" and not _is_station(chosen, has_modes=has_modes))):
                    why = "cross_country"
        else:
            distinct_rail = {
                frozenset(_folded_words(hit.name))
                for hit in top
                if hit.country == chosen.country and (RAIL_MODES & set(hit.modes))
            }
            if how == "closest name":
                why = "closest_name"
            elif cross_country and (multi_country or not _is_station(chosen, has_modes=has_modes) or how != "first stop match"):
                why = "cross_country"
            elif has_countries and not credible:
                why = "weak_match"
            elif has_countries and _folded_words(chosen.name) != _folded_words(said) and len(distinct_rail) >= 2:
                why = "multiple_stations"
        if why:
            cands = stop_candidates(list(end.raw_hits))
            flagged[end_name] = {
                "said": said,
                "matched": chosen.name,
                "matched_country": chosen.country,
                "matched_stop_id": chosen.id,
                "how": how,
                "why": why,
                "has_rail_candidate": any(RAIL_MODES & set(c.get("modes") or ()) for c in cands),
                "candidates": cands,
            }
    if not empty_results:
        for end_name, end, other_name, other in (
            ("origin", pair.origin, "destination", pair.destination),
            ("destination", pair.destination, "origin", pair.origin),
        ):
            if end_name in flagged and other_name not in flagged and _blocked_weak_constrain(end, other):
                cands = stop_candidates(list(other.raw_hits))
                flagged[other_name] = {
                    "said": other.sourced.value["said"],
                    "matched": other.chosen.name,
                    "matched_country": other.chosen.country,
                    "matched_stop_id": other.chosen.id,
                    "how": other.sourced.value["how"],
                    "why": "multiple_countries",
                    "has_rail_candidate": any(RAIL_MODES & set(c.get("modes") or ()) for c in cands),
                    "candidates": cands,
                }
    return flagged


def ranked(text: str, hits: list[Place]) -> list[tuple[Place, str]]:
    """Stops for a typed name, best first, each with why (A8). Not the upstream's first match: "Bad Ischl" first finds a
    bus stop 4 km from the station. Order: most of the typed words in the stop's name; in the place the text names (a
    municipality or district of the stop); a train station or a bus or rail hub; then the upstream's order."""
    said = words(text)

    def local(place):
        return any(words(area) and words(area) <= said for area in place.areas)

    def station(place):
        return bool(RAIL_MODES & set(place.modes)) or bool(HUB.search(place.name))

    order = sorted(enumerate(hits), key=lambda pair: (-len(words(pair[1].name) & said), not local(pair[1]),
                                                       not station(pair[1]), pair[0]))
    best = order[0][1] if order else None
    output = []
    for position, place in order:
        if place is best and position == 0:
            why = "first stop match"
        elif place is best:
            why = "train station" if RAIL_MODES & set(place.modes) else ("hub" if HUB.search(place.name) else "closest name")
        else:
            why = "alternative"
        output.append((place, why))
    return output


def day_window(day: date, tz):
    start = datetime.combine(day, datetime.min.time(), tzinfo=tz)
    end = datetime.combine(day + timedelta(days=1), datetime.min.time(), tzinfo=tz)
    return start, {"timetableView": "true", "searchWindow": int(end.timestamp() - start.timestamp()), "numItineraries": 5}


_day_extra = day_window


def _local(value, tz):
    stamp = datetime.fromisoformat(value.replace("Z", "+00:00"))
    if stamp.tzinfo is None:
        raise ValueError("Upstream timestamp has no timezone")
    return stamp.astimezone(tz)


def normalize(payload, tz):
    output = []
    for itinerary in payload["itineraries"]:
        start = _local(itinerary["startTime"], tz)
        end = _local(itinerary["endTime"], tz)
        previous = start
        legs = []
        for item in itinerary["legs"]:
            depart = _local(item["startTime"], tz) if item.get("startTime") else previous
            arrive = (_local(item["endTime"], tz) if item.get("endTime") else
                      (depart.astimezone(timezone.utc) + timedelta(seconds=item["duration"])).astimezone(tz))
            if arrive.timestamp() < depart.timestamp():
                raise ValueError("Negative upstream leg duration")
            carpool = is_carpool_leg(item)
            extra = {key: item[key] for key in ("headsign", "agencyName", "realTime", "cancelled", "reservation", "alerts")
                     if key in item and (key != "headsign" or headsign(item[key]))}
            if carpool:
                extra["carpool"] = True
            legs.append(Leg(
                mode="carpool" if carpool else item["mode"].lower(), origin=item["from"]["name"], destination=item["to"]["name"],
                depart=depart, arrive=arrive,
                line=item.get("displayName") or item.get("routeShortName") or item.get("tripShortName"),
                platform=item["from"].get("track") or item["from"].get("scheduledTrack"),
                extra=extra))
            previous = arrive
        if not legs or legs[0].depart.timestamp() != start.timestamp() or legs[-1].arrive.timestamp() != end.timestamp():
            raise ValueError("Incomplete upstream itinerary")
        output.append(Itinerary(legs))
    return output


def end_view(payload_end: dict | None, resolved: dict) -> dict:
    """One end of a search as the upstream took it: the stop's name, ID and coordinates from the plan's own `from`/`to`
    (a stop ID alone has none until then), with how it was chosen from what was typed."""
    end = payload_end or {}
    name = end.get("name")
    view = dict(said=resolved.get("said"), how=resolved.get("how"),
                name=None if name in (None, "START", "END") else name, stop_id=end.get("stopId") or None,
                lat=end.get("lat", resolved.get("lat")), lon=end.get("lon", resolved.get("lon")))
    if view["name"] is None and resolved.get("how") not in ("coordinates", "place"):
        view["name"] = resolved.get("label")
    if resolved.get("alternatives"):
        view["alternatives"] = resolved["alternatives"]
    return view


class TransitousProvider(HTTPProvider):
    """Transitous's public MOTIS API; with `source` other than "transitous", a deployment's own MOTIS (sources.py):
    same API, its own attribution, and no Transitous route-search limit (its terms cover only their server)."""

    def __init__(self, base_url=None, *, timezone_name=None, routing_per_day=None, usage_file=None, source="transitous",
                 attribution=ATTRIBUTION, **kwargs):
        super().__init__(source, base_url or os.environ.get("TRIPWRIGHT_TRANSITOUS_API", "https://api.transitous.org/api"),
                         attribution=attribution, **kwargs)
        self.timezone_name = timezone_name
        if source != "transitous":
            self.routing = None
            return
        limit = routing_per_day or int(os.environ.get("TRIPWRIGHT_TRANSITOUS_ROUTING_PER_DAY") or ROUTING_PER_DAY)
        # Shared across processes when this instance talks to the real network (it made its own client) or a file is named.
        shared = usage_file or (usage_path() if self.owns_client or os.environ.get("TRIPWRIGHT_TRANSITOUS_USAGE") else None)
        self.routing = RollingBudget(limit, path=shared, source=self.source)
        if self.shared is None and shared:
            # Answers and pacing shared across processes, beside the shared counter (s4b): see SharedLookups.
            self.shared = SharedLookups(shared_folder(Path(shared)))
        reason = (f"At most {limit} route searches in 24 hours (Transitous's terms for one user); try again later "
                  "or check the operator's timetable by hand")
        self.budgets = {path: (self.routing, reason) for path in ROUTING}

    def coverage(self, meta: dict, language: str = "zh") -> list[dict]:
        """Whether this data could answer the search `meta` describes (its ends, days and the stops its results
        passed); see coverage.py."""
        days = [date.fromisoformat(day) for day in meta.get("days", [])]
        ends = [meta[key] for key in ("origin", "destination") if meta.get(key)]
        return coverage.assess(ends, days, language, stops=meta.get("stops", []))

    def feed_lists(self, meta: dict) -> set[str]:
        """The Transitous feed lists (regions: "at", "de", "au-nsw") the search `meta` describes touched."""
        ends = [meta[key] for key in ("origin", "destination") if meta.get(key)]
        return coverage.files_for(ends, meta.get("stops", []), coverage.load())

    @budgeted
    async def stops(self, text: str, *, limit=8, fresh=False):
        validate_limit(limit)
        text = str(text).strip()
        if not text:
            raise ValueError("query must not be empty")
        params = {"text": text, "type": "STOP", "numResults": max(limit, 5)}

        async def fetch():
            payload = await self.get_json("v1/geocode", params)
            hits = []
            for item in payload:
                if item.get("type") != "STOP" or item.get("lat", -1) == -1:
                    continue
                areas = tuple(area["name"] for area in item.get("areas") or [] if area.get("name") and (area.get("adminLevel") or 0) > 2)
                place = Place(item["name"], float(item["lat"]), float(item["lon"]), item["id"],
                              modes=tuple(item.get("modes") or ()), areas=areas,
                              country=item.get("country") or None, tz=item.get("tz") or None)
                validate_place(place)
                hits.append(place)
            return hits

        result = await self.cached("stops", params, fetch, ttl=timedelta(days=7), retention=timedelta(days=30), fresh=fresh)
        return replace(result, value=result.value[:limit])

    def _pick_end(self, text: str, hits: Sourced[list[Place]], subset: list[Place], *, constrained: bool = False) -> ResolvedEnd:
        order = ranked(text, subset)
        chosen, why = order[0]
        sourced = replace(hits, value={
            "place": chosen.id, "label": chosen.name, "lat": chosen.lat, "lon": chosen.lon,
            "how": why, "said": text, "alternatives": [place.name for place, _ in order[1:]],
            "country": chosen.country, "tz": chosen.tz,
        })
        return ResolvedEnd(sourced=sourced, hits=tuple(subset), raw_hits=tuple(hits.value), chosen=chosen, constrained=constrained)

    async def _resolve_end(self, location: Place | str, *, fresh=False) -> ResolvedEnd:
        stamp = self.clock()
        if isinstance(location, Place):
            validate_place(location)
            value = {"place": location.id or f"{location.lat},{location.lon}", "label": location.name,
                     "lat": location.lat, "lon": location.lon, "how": "place",
                     "country": location.country, "tz": location.tz}
        else:
            text = str(location).strip()
            match = COORD.fullmatch(text)
            if match:
                lat, lon = float(match[1]), float(match[2])
                validate_place(Place(text, lat, lon))
                value = {"place": f"{lat},{lon}", "label": f"{lat:.4f},{lon:.4f}", "lat": lat, "lon": lon, "how": "coordinates"}
            elif re.search(r"[:_]", text) and " " not in text:
                value = {"place": text, "label": text, "lat": None, "lon": None, "how": "stop id"}
            else:
                hits = await self.stops(text, limit=5, fresh=fresh)
                if not hits.value:
                    raise ProviderError(self.source, "PLACE_NOT_FOUND", f"No stop found for {text!r}", retryable=False)
                return self._pick_end(text, hits, hits.value)
        value.setdefault("said", str(location.name if isinstance(location, Place) else location).strip())
        return ResolvedEnd(sourced=Sourced(value, self.source, stamp, None, notes=[self.attribution]))

    @budgeted
    async def resolve(self, location: Place | str, *, fresh=False):
        """Resolve solver locations; raw stop IDs intentionally have unknown coordinates."""
        return (await self._resolve_end(location, fresh=fresh)).sourced

    @budgeted
    async def resolve_pair(self, origin: Place | str, destination: Place | str, *, fresh=False) -> ResolvedPair:
        """Resolve origin and destination together, constraining a weak/non-station cross-country pick only when the
        other end's upstream hits all belong to a single country and a credible stop exists there."""
        first, second = await gather_cancel(self._resolve_end(origin, fresh=fresh), self._resolve_end(destination, fresh=fresh))
        anchor_o, anchor_d = _anchor_country(first), _anchor_country(second)

        def constrain(end: ResolvedEnd, target: str | None) -> ResolvedEnd:
            if not target or end.chosen is None or end.chosen.country == target or not end.raw_hits:
                return end
            same_cc = [hit for hit in end.raw_hits if hit.country == target]
            if not same_cc:
                return end
            said = end.sourced.value["said"]
            has_modes = any(hit.modes for hit in end.raw_hits)
            candidate = ranked(said, same_cc)[0][0]
            if not _credible(said, candidate, has_modes=has_modes):
                return end
            # Keep any credible station picked cleanly (not closest name); only constrain weak/non-station picks,
            # and only when the other end's upstream hits are all in one country.
            if _is_station(end.chosen, has_modes=has_modes) and end.sourced.value.get("how") != "closest name":
                return end
            hits_sourced = replace(end.sourced, value=list(end.raw_hits))
            return self._pick_end(said, hits_sourced, same_cc, constrained=True)

        return ResolvedPair(origin=constrain(first, anchor_d), destination=constrain(second, anchor_o))

    @budgeted
    async def walk_minutes(self, origin: Place, destinations: list[Place], *, fresh=False, max_min=60):
        for place in [origin, *destinations]:
            validate_place(place)
        if not 1 <= max_min <= 1440:
            raise ValueError("max_min must be between 1 and 1440")
        params = {"one": f"{origin.lat};{origin.lon}", "many": ",".join(f"{place.lat};{place.lon}" for place in destinations),
                  "mode": "WALK", "max": max_min * 60, "maxMatchingDistance": 250, "arriveBy": "false"}

        async def fetch():
            payload = await self.get_json("v1/one-to-many", params)
            if len(payload) != len(destinations):
                raise ValueError("Wrong walking matrix size")
            values = []
            for item in payload:
                duration = item.get("duration")
                if duration is not None and duration < 0:
                    raise ValueError("Negative walking duration")
                values.append(round(duration / 60) if duration is not None else None)
            return values

        if not destinations:
            stamp = self.clock()
            return Sourced([], self.source, stamp, None, notes=[self.attribution])
        return await self.cached("walk", params, fetch, ttl=timedelta(days=30), retention=timedelta(days=60), fresh=fresh)

    async def _search(self, kind, origin, destination, when, *, arrive_by, limit, fresh, walk_min, extra, tz, resolved_ends=None):
        tries = [walk_min] if walk_min is not None else [20, 60]
        if any(not 1 <= minutes <= 90 for minutes in tries):
            raise ValueError("walk_min must be between 1 and 90")
        locations = list(resolved_ends) if resolved_ends is not None else await gather_cancel(
            self.resolve(origin, fresh=fresh), self.resolve(destination, fresh=fresh))
        provenance = []
        for minutes in tries:
            params = {"fromPlace": locations[0].value["place"], "toPlace": locations[1].value["place"],
                      "time": when.isoformat(timespec="seconds"), "arriveBy": str(arrive_by).lower(),
                      "transitModes": MODES, "maxPreTransitTime": minutes * 60, "maxPostTransitTime": minutes * 60,
                      "detailedLegs": "false", "detailedTransfers": "false", "numItineraries": limit, **extra}

            async def fetch():
                payload = await self.get_json("v6/plan", params)
                direct = [round(item["duration"] / 60) for item in payload.get("direct", [])
                          if item["legs"] and all(leg["mode"] == "WALK" for leg in item["legs"])]
                ends = {key: {name: payload[key][name] for name in ("name", "stopId", "lat", "lon") if name in payload[key]}
                        for key in ("from", "to") if isinstance(payload.get(key), dict)}
                stops = sorted({leg[end]["stopId"] for item in payload["itineraries"] for leg in item["legs"]
                                if leg.get("mode") != "WALK" for end in ("from", "to") if leg[end].get("stopId")})
                return {"itineraries": normalize(payload, tz), "walk_direct_min": min(direct) if direct else None,
                        "ends": ends, "stops": stops}

            result = await self.cached(kind, {**params, "_tz": str(tz)}, fetch,
                                       ttl=timedelta(minutes=30) if kind == "plan" else timedelta(hours=6),
                                       retention=timedelta(hours=24 if kind == "plan" else 48), fresh=fresh)
            direct, ends = result.value["walk_direct_min"], result.value.get("ends", {})
            result = replace(result, value=result.value["itineraries"],
                             notes=[*result.notes, *([f"Direct walking: {direct} minutes"] if direct is not None else [])],
                             meta=dict(origin=end_view(ends.get("from"), locations[0].value),
                                       destination=end_view(ends.get("to"), locations[1].value),
                                       days=[when.astimezone(tz).date().isoformat()], stops=result.value.get("stops", [])))
            provenance.append(result)
            if result.value:
                break
        if minutes != tries[0]:
            result = replace(result, notes=[*result.notes, f"No itineraries with {tries[0]} min walking; widened to {minutes} min"])
        inputs = [*(location for location in locations if location.valid_until is not None), *provenance]
        expiring = [item.valid_until for item in inputs if item.valid_until is not None]
        return replace(result, stale=any(item.stale for item in inputs), meta=result.meta,
                       fetched_at=min(item.fetched_at for item in inputs),
                       valid_until=min(expiring) if expiring else None,
                       notes=list(dict.fromkeys(note for item in inputs for note in item.notes)) + [note for note in result.notes if note not in inputs[-1].notes])

    @budgeted
    async def plan(self, origin, destination, when: datetime, *, arrive_by=False, limit=5,
                   fresh=False, timezone_name=None, walk_min=None, resolved_ends=None):
        validate_limit(limit)
        if not isinstance(when, datetime):
            raise ValueError("when must be a datetime")
        tz_name = timezone_name or self.timezone_name
        tz = ZoneInfo(tz_name) if tz_name else when.tzinfo
        if tz is None:
            raise ValueError("Provide a timezone-aware datetime or timezone_name")
        when = when.replace(tzinfo=tz) if when.tzinfo is None else when.astimezone(tz)
        result = await self._search("plan", origin, destination, when, arrive_by=arrive_by, limit=limit,
                                    fresh=fresh, walk_min=walk_min, extra={}, tz=tz, resolved_ends=resolved_ends)

        def _pick_key(itinerary: Itinerary):
            stamp = (itinerary.arrive if arrive_by else itinerary.depart).timestamp()
            return (is_carpool(itinerary), -stamp if arrive_by else stamp)

        ordered = sorted(result.value, key=_pick_key)[:limit]
        chosen = sorted(ordered, key=lambda itinerary: (is_carpool(itinerary), itinerary.depart.timestamp()))
        query_day = when.astimezone(tz).date()
        other_days = sorted({it.depart.astimezone(tz).date().isoformat() for it in chosen if it.depart.astimezone(tz).date() != query_day})
        meta = dict(result.meta, query_date=query_day.isoformat(), **({"other_days": other_days} if other_days else {}))
        return replace(result, value=chosen, meta=meta)

    @budgeted
    async def day(self, origin, destination, day: str, *, timezone_name=None, fresh=False, walk_min=None):
        tz_name = timezone_name or self.timezone_name
        if not tz_name:
            raise ValueError("timezone_name is required for a whole-day timetable")
        tz = ZoneInfo(tz_name)
        parsed = date.fromisoformat(day)
        start, extra = day_window(parsed, tz)
        result = await self._search("day", origin, destination, start, arrive_by=False, limit=5,
                                    fresh=fresh, walk_min=walk_min, extra=extra, tz=tz)
        seen, output = set(), []
        for itinerary in sorted(result.value, key=lambda item: (is_carpool(item), item.depart.timestamp(), item.arrive.timestamp())):
            key = (itinerary.depart.timestamp(), itinerary.arrive.timestamp(), tuple(leg.line for leg in itinerary.legs))
            if itinerary.depart.date() == parsed and key not in seen:
                seen.add(key)
                output.append(itinerary)
        return replace(result, value=output)
