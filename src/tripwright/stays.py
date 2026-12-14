"""The nights a trip spends on the way, read from dated legs (2026-12-13).

Replays of a question where the user stays an extra day on the way home and never says "hotel" (nine cells, three
builds): hosts priced that night in 1 of 9. A word match cannot tell such a message from a day trip, and a room step
the price block always carries did not move it. What can tell is the itinerary: a leg that arrives somewhere on one day
and the next leg that leaves the same place on a later day put a night there.

Where the service sees dated legs before a host answers: the stored plan's travel blocks (at `turn`), the legs a host
sends to `query(kind="links")`, and the leg each recorded fare's claim names ("VIE→CDG 2027-06-18 …"). In 24 replayed
overnight questions (second round) no host stored a plan, every host recorded its flight fares and sent only the
ground leg to links, so neither alone showed the night; the session's legs together do. A recorded fare's answer
tells a night until a room price for it is recorded; links tells the nights its legs make or that were not told yet.
The links legs are kept in the service's memory for 12 hours, like a fare, and never stored.

Only dates and places: no clock times (a links leg has none), no model (principle 8). A night ride the host declares
with `arrive` (later than `date`) on a bus or train leg stands on its own as `on_board` with `ways` (`ride` and
`room_instead`), and later fare answers check structured fields (`from`/`to`/`date`/`arrive` and `date`/`place`) to
report what is still missing. For ordinary legs, a stay of more than MAX_NIGHTS nights is a trip's destination, not a
stop on the way: whether the user needs a room there is a question of its own, and pricing one in every flight answer
would be noise. A night at the trip's start (the earliest leg's origin), or one the plan already gives a base or a stay
booking, gets nothing.
"""
from __future__ import annotations

import re
from datetime import date as Date
from functools import cache

MAX_NIGHTS = 2
STAY_KINDS = {"stay", "hotel", "hostel", "lodging", "accommodation", "room", "apartment", "airbnb", "住宿", "酒店", "民宿", "青旅",
              "旅馆"}


def resolved(text: str) -> str | None:
    """The flight code a place name gives, or the code its first or last words give: a station ("Paris Gare de Lyon",
    "Wien Hbf") or a name with a word before it ("One-way London Heathrow") is the town it names."""
    from tripwright.render import links

    def named(name: str) -> str | None:
        """A part of a name counts only when the table knows it as one place, never as a bare code ("One", "Hbf")."""
        found = links.flight_place(name)
        return found if found is not None and not isinstance(found, links.Unsure) else None

    try:
        return links.code(text)
    except ValueError:
        pass
    words = text.split()
    # the first words, longest first (a station: "Paris Gare de Lyon" is Paris, not Lyon), then the last words
    # ("One-way London Heathrow")
    for part in [words[:size] for size in range(len(words) - 1, 0, -1)] + \
            [words[-size:] for size in range(len(words) - 1, 0, -1)]:
        found = named(" ".join(part))
        if found:
            return found
    return None


def keys(name, by: str | None = None) -> frozenset[str]:
    """What a place name is known as: its folded name, its bus and train city, its flight code and that airport's
    city ("BVA" and "Paris" are one place for a night: BVA is a Paris airport). On a leg by air a town's name is its
    airport, so flying from "Beauvais" is flying from Paris. On a leg by ground it is the town itself and stops at its
    own code: the table gives some towns' airports to a bigger city an hour away, and a bus to such a town does not stay
    in that city. A leg of unknown mode reads a bus and train city's name as the town."""
    from tripwright.render import links

    text = str(name or "").strip()
    if not text:
        return frozenset()
    found = {"name:" + links.folded(text)}
    ground = links.ground_names().get(links.folded(text))
    if ground:
        found.add("ground:" + ground)
    code = resolved(text)
    if code:
        places = links.flight_places()["places"]
        found.add("code:" + code)
        town = by == "ground" or (by is None and ground)
        if ("airport", code) in places and not town:
            found.add("code:" + places[("airport", code)][2])
    return frozenset(found)


# A recorded fare's claim, as hosts write it (2026-12-13 replays, 85 a build): "VIE→CDG 2027-06-18 06:15 …",
# "Austrian OS417 LHR→VIE, 14 Jun 2027", "CDG→LGW / STN→VIE 8 Jun 2027 18:40", "JFK→LHR 06/22 20:05",
# "One-way London Heathrow to Paris, 14 Jun 2027" (the shapes of the replays' claims; places and dates invented). The leg is the first code (or name) to the last, on the first date.
CODE_CHAIN = re.compile(r"(?<![A-Za-z])[A-Z]{3}(?:\s*(?:→|->|⇒|➝|⟶|/|,\s*(?=[A-Z]{3}\s*(?:→|->)))\s*[A-Z]{3}(?![A-Za-z]))+")
CODE = re.compile(r"(?<![A-Za-z])[A-Z]{3}(?![A-Za-z])")
NAME = r"[A-ZÀ-Þ][\w'’.-]*(?:\s+[A-ZÀ-Þ][\w'’.-]*){0,3}"
NAME_LEG = re.compile(rf"({NAME})\s*(?:→|->|⇒|\bto\b)\s*({NAME})")
MONTHS = {name: number for number, names in enumerate(
    (("jan", "january"), ("feb", "february"), ("mar", "march"), ("apr", "april"), ("may",), ("jun", "june"),
     ("jul", "july"), ("aug", "august"), ("sep", "sept", "september"), ("oct", "october"), ("nov", "november"),
     ("dec", "december")), 1) for name in names}
MONTH = r"(jan(?:uary)?|feb(?:ruary)?|mar(?:ch)?|apr(?:il)?|may|june?|july?|aug(?:ust)?|sept?(?:ember)?|oct(?:ober)?|nov(?:ember)?|dec(?:ember)?)"
DATES = (
    ("ymd", re.compile(r"(?<!\d)(\d{4})-(\d{1,2})-(\d{1,2})(?!\d)")),
    ("cn", re.compile(r"(?:(\d{4})\s*年\s*)?(\d{1,2})\s*月\s*(\d{1,2})\s*[日号]")),
    ("dmy", re.compile(rf"(?<![\d:])(\d{{1,2}})(?:st|nd|rd|th)?\s+{MONTH}\.?,?(?:\s+(\d{{4}}))?(?![a-z])", re.IGNORECASE)),
    ("mdy", re.compile(rf"(?<![a-z]){MONTH}\.?\s+(\d{{1,2}})(?:st|nd|rd|th)?(?!\d|:)(?:,?\s+(\d{{4}}))?", re.IGNORECASE)),
    ("slash", re.compile(r"(?<![\d/:])(\d{1,2})/(\d{1,2})(?:/(\d{2,4}))?(?![\d/:])")),
)


def first_date(text: str, today: Date) -> Date | None:
    """The first date written in a claim; a date without a year is the next one on or after a month before today."""
    found = []
    for kind, pattern in DATES:
        for match in pattern.finditer(text):
            groups = match.groups()
            if kind == "ymd":
                year, month, number = groups
            elif kind == "cn":
                year, month, number = groups
            elif kind == "dmy":
                number, month, year = groups[0], MONTHS[groups[1].casefold()], groups[2]
            elif kind == "mdy":
                month, number, year = MONTHS[groups[0].casefold()], groups[1], groups[2]
            else:
                first, second, year = (int(groups[0]), int(groups[1]), groups[2])
                if first > 12 >= second:
                    number, month = first, second
                elif second > 12 >= first:
                    month, number = first, second
                else:
                    continue  # 05/03: March or May, not read
                year = (2000 + int(year) if year and len(year) == 2 else year)
            try:
                when = Date(int(year) if year else today.year, int(month), int(number))
            except ValueError:
                continue
            if not year and (today - when).days > 31:
                when = when.replace(year=when.year + 1)
            found.append((match.start(), when))
    return min(found)[1] if found else None


ROOM = re.compile(r"hotel|hostel|motel|\broom|check-?in|per night|/\s*night|apartment|guest ?house|\bb&b\b|\binn\b|"
                  r"酒店|宾馆|賓館|旅馆|旅館|民宿|青旅|住宿|入住|每晚|一晚|房", re.IGNORECASE)


def room_day(claim, today: Date) -> str | None:
    """The check-in day a room fare's claim gives ("Hotel Example, Paris, check-in 2027-06-17, …"): a claim that
    names a room and a date and no route (claim_leg), else None."""
    text = str(claim or "")
    if not ROOM.search(text) or claim_leg(text, today):
        return None
    found = first_date(text, today)
    return found.isoformat() if found else None


RETURN = re.compile(r"\breturn(?:ing)?\b|\binbound\b|\s\+\s|返程|回程", re.IGNORECASE)


def _structured_leg_end(value: str) -> str:
    """Resolve a structured fare `from`/`to` value for overnight leg matching.
    Ground-city names whose code is only an airport of a nearby bigger city keep their town name so `stays.keys` does
    not collapse a bus town into that bigger city; every other validated place uses `links.fare_place` (e.g. 'BER',
    'KGS', 'YXU', 'FLO', 'Basel') so 3-letter city names and country-qualified secondary cities never collide."""
    from tripwright.render import links

    text = str(value or "").strip()
    try:
        resolved_code = links.fare_place(text)
    except ValueError:
        return text
    places = links.flight_places()["places"]
    if (links.ground_names().get(links.folded(text))
            and ("airport", resolved_code) in places
            and ("city", resolved_code) not in places):
        return text
    return resolved_code


def _ground_fare_place(value: str | None) -> str | None:
    """Resolve a ground leg endpoint (city, alias, or station name such as 'Wien Hbf', 'Basel SBB', 'Florence') to a
    canonical value accepted by `links.fare_place`. Ground towns whose airport belongs to a nearby bigger city keep their
    canonical town name so `same_place` does not merge them into that bigger city."""
    from tripwright.render import links

    text = str(value or "").strip()
    if not text:
        return None
    candidates = [text]
    try:
        gc = links.ground_city(text)
    except ValueError:
        gc = None
    if gc:
        for alias in gc["names"]:
            if alias not in candidates:
                candidates.append(alias)
    places = links.flight_places()["places"]
    for candidate in candidates:
        try:
            code = links.fare_place(candidate)
        except ValueError:
            continue
        ground_key = links.ground_names().get(links.folded(candidate))
        if ground_key and ("airport", code) in places and ("city", code) not in places:
            return links.ground_cities()[ground_key]["names"][0]
        return code
    return None


def _fare_end_code(value: str | None, *, ground_fallback: bool = False) -> str | None:
    """Normalize a fare's `from`/`to` (or a night ride's endpoint when `ground_fallback=True`) via PR #36's
    `links.fare_place` lookup so aliases, cases, scripts and ground cities compare on one canonical key."""
    from tripwright.render import links

    text = str(value or "").strip()
    if not text:
        return None
    try:
        return links.fare_place(text)
    except ValueError:
        if not ground_fallback:
            return None
    resolved_ground = _ground_fare_place(text)
    if not resolved_ground:
        return None
    try:
        return links.fare_place(resolved_ground)
    except ValueError:
        return None


def claim_leg(claim, today: Date, *, date: str | None = None,
              origin: str | None = None, destination: str | None = None,
              arrive: str | None = None) -> tuple | None:
    """The leg a fare describes, (from, to, YYYY-MM-DD, mode[, arrive]), or None when it names no route or no date.
    When structured `origin` and `destination` are given (from `web_evidence`'s `from`/`to`), use them directly instead
    of parsing routes from `claim`; when structured `date` is also given, `claim` is not read at all. Without
    structured `origin`/`destination`, fall back to `claim`: codes first ("CDG→LGW / STN→VIE": CDG to VIE), else two
    names around an arrow or "to", taking the way out only for a round trip."""
    if origin and destination:
        when = day(date) if date else first_date(RETURN.split(str(claim or ""), maxsplit=1)[0], today)
        if when is None:
            return None
        start, end = _structured_leg_end(origin), _structured_leg_end(destination)
        if start.casefold() == end.casefold():
            return None
        from tripwright.render import links
        try:
            if links.fare_place(origin) == links.fare_place(destination):
                return None
        except ValueError:
            pass
        base = (start, end, when.isoformat(), None)
        return base + ((arrive,) if arrive else ())
    text = RETURN.split(str(claim or ""), maxsplit=1)[0]
    when = day(date) if date else first_date(text, today)
    if when is None:
        return None
    plain = re.sub(r"\([^()]*\)", " ", text)  # "KEF(FI)", "(Icelandair FI451)": what is in brackets is no stop
    chains = CODE_CHAIN.findall(plain)
    if chains:
        codes = [code for chain in chains for code in CODE.findall(chain)]
        if codes[0] != codes[-1]:
            return codes[0], codes[-1], when.isoformat(), "air"
    named = NAME_LEG.search(plain)
    if named and resolved(named[1]) and resolved(named[2]):
        return named[1], named[2], when.isoformat(), None
    return None


def shown(name: str, by: str | None = None) -> str:
    """The name a night's place is given in the step and the stay links: the city a code or an airport belongs to
    ("BVA" is Paris, "Wien Hbf" is Vienna); on a leg by ground a town keeps its own name."""
    from tripwright.render import links

    code = resolved(name)
    places = links.flight_places()
    if not code or ("city", code) not in places["places"] and ("airport", code) not in places["places"]:
        return name
    town = by == "ground" or (by is None and links.ground_names().get(links.folded(name)))
    if ("city", code) not in places["places"]:  # an airport alone (BVA): its city, unless a bus or train went there
        if town:
            return name
        code = places["places"][("airport", code)][2]
    spellings = places["spellings"].get(("city", code))
    return spellings[0] if spellings else name


def night_key(night: dict) -> tuple[str, str]:
    """One night, however its place is written ("Vienna", "VIE", "Wien" are one key)."""
    return night["checkin"], resolved(night["place"]) or night["place"].casefold()


def _place_tokens(name: str, by: str | None = None) -> frozenset[str]:
    """Place identifiers (city/airport codes, ground city key, folded canonical city name) used to match a structured
    room fare's `place` against a night without guessing from free-form claim text."""
    from tripwright.render import links

    text = str(name or "").strip()
    if not text:
        return frozenset()
    try:
        code = links.fare_place(text)
    except ValueError:
        return keys(text, by)
    tokens = {"name:" + links.folded(text)}
    ground = links.ground_names().get(links.folded(text))
    if ground:
        tokens.add("ground:" + ground)
    places = links.flight_places()["places"]
    spellings = links.flight_places()["spellings"]
    if ("city", code) in places:
        tokens.add("code:" + code)
        primary = spellings.get(("city", code), [None])[0]
        if primary:
            tokens.add("city_name:" + links.folded(primary))
    elif ("airport", code) in places:
        tokens.add("code:" + code)
        city = places[("airport", code)][2]
        town = by == "ground" or (by is None and ground)
        if not town:
            tokens.add("code:" + city)
            primary = spellings.get(("city", city), [None])[0]
            if primary:
                tokens.add("city_name:" + links.folded(primary))
    else:
        ground_code = links.ground_names().get(links.folded(code))
        if ground_code:
            tokens.add("ground:" + ground_code)
    return frozenset(tokens)


def _night_tokens(night: dict) -> frozenset[str]:
    """Place identifiers for a night, preferring an explicit 3-letter IATA code in its arrive/leave leg (which
    distinguishes shared names such as FLR/FLO or BCN/BLA) before falling back to `night['place']`."""
    leg_parts = []
    for field, index in (("arrive", 1), ("leave", 0)):
        leg_text = str(night.get(field) or "")
        if " → " in leg_text:
            part = leg_text.rsplit(" ", 1)[0].split(" → ", 1)[index].strip()
            if part:
                leg_parts.append(part)
    # Explicit 3-letter uppercase IATA code on the leg (e.g. "VIE → BLA", "VIE → FLR", "VIE → CDG") is unambiguous.
    code_tokens: set[str] = set()
    for part in leg_parts:
        if re.fullmatch(r"[A-Z]{3}", part):
            code_tokens.update(_place_tokens(part))
    if any(token.startswith("code:") for token in code_tokens):
        return frozenset(code_tokens)
    tokens = set(_place_tokens(night["place"]))
    if not any(token.startswith("code:") for token in tokens):
        for part in leg_parts:
            tokens.update(_place_tokens(part))
    return frozenset(tokens)


def same_place(night: dict, place: str) -> bool:
    """Whether a structured room fare's `place` refers to the same city as `night`."""
    from tripwright.render import links

    left = _night_tokens(night)
    right = _place_tokens(place)
    left_codes = {token for token in left if token.startswith("code:")}
    right_codes = {token for token in right if token.startswith("code:")}
    if left_codes and right_codes:
        return bool(left_codes & right_codes)
    left_ground = {token for token in left if token.startswith("ground:")}
    right_ground = {token for token in right if token.startswith("ground:")}
    if left_ground and right_ground:
        return bool(left_ground & right_ground)
    left_names = {token.removeprefix("name:") for token in left if token.startswith("name:")}
    right_city_names = {token.removeprefix("city_name:") for token in right if token.startswith("city_name:")}
    if left_names & right_city_names:
        return True
    return links.folded(night["place"]) == links.folded(place)


def unpriced(found: list[dict], priced: list[tuple[str, str | None]]) -> list[dict]:
    """The nights in `found` not yet covered by a recorded room fare. Each entry in `priced` is `(checkin, place)`:
    when `place` is set, only that city on that check-in date is cleared; when `place` is None, any night on that
    check-in date is cleared (the fallback when the host did not pass `place`)."""
    return [
        night for night in found
        if not any(
            fare_day == night["checkin"] and (fare_place is None or same_place(night, fare_place))
            for fare_day, fare_place in priced
        )
    ]


def day(value) -> Date | None:
    try:
        return Date.fromisoformat(str(value))
    except ValueError:
        return None  # YYYY-MM, a month of prices: no night to read


def nights(legs: list[tuple], *, booked: set[str] | None = None) -> list[dict]:
    """The nights on the way: for each leg (from, to, YYYY-MM-DD, and "air" or "ground" when known) the first leg
    that leaves the place it reaches, on the same day or later; a later day puts the nights between there. Legs may
    come in any order and hold alternatives (two buses on two days): each arrival is read on its own, and one place and
    check-in is given once. A leg within one place (Newark to JFK, both New York) neither arrives nor leaves: a
    same-day change of airport does not take the night away. `booked` holds the check-in dates the plan already
    sleeps somewhere. A leg's fifth item, the day it arrives as the host declared it (`arrive` on a links leg), later
    than its date makes the nights up to then ones on board (`on_board`): a night bus or train. Whether the user rides
    or sleeps there instead is the user's choice; `ways` in the step lists both (2026-12-14)."""
    dated = []
    for leg in legs:
        when = day(leg[2])
        if when is None:
            continue
        by = mode(leg)
        start, there = keys(leg[0], by), keys(leg[1], by)
        if start & there:
            continue
        reached = day(leg[4]) if len(leg) > 4 and leg[4] else None
        dated.append((leg[0], leg[1], when, start, there, by, reached))
    if not dated:
        return []
    home = min(dated, key=lambda leg: leg[2])[3]
    booked_days = booked or set()
    # Declared night rides (`arrive > date`) run first so an earlier plain leg to the same city never shadows `on_board`.
    ordered = [leg for leg in dated if leg[6] and leg[6] > leg[2]] + [leg for leg in dated if not (leg[6] and leg[6] > leg[2])]
    found, seen = [], set()
    for origin, destination, arrived, start, there, by, reached in ordered:
        if not there or there & home:
            continue
        made: list[dict] = []
        if reached and reached > arrived:  # a declared night ride stands on its own regardless of onward legs or span
            onward = sorted((leg for leg in dated if leg[3] & there and not leg[4] & there and leg[2] >= reached),
                            key=lambda leg: leg[2])
            leaves = onward[0] if onward else None
            ride = dict(origin=origin, destination=destination, date=arrived.isoformat(), arrive=reached.isoformat())
            if arrived.isoformat() not in booked_days:
                made.append(dict(
                    place=shown(destination, by),
                    checkin=arrived.isoformat(),
                    checkout=reached.isoformat(),
                    nights=(reached - arrived).days,
                    arrive=f"{origin} → {destination} {arrived.isoformat()}",
                    on_board=ride,
                    **({"leave": f"{leaves[0]} → {leaves[1]} {leaves[2].isoformat()}"} if leaves else {}),
                ))
            if leaves is not None and leaves[2] > reached:
                after = (leaves[2] - reached).days
                if after <= MAX_NIGHTS and reached.isoformat() not in booked_days:
                    made.append(dict(
                        place=shown(destination, by),
                        checkin=reached.isoformat(),
                        checkout=leaves[2].isoformat(),
                        nights=after,
                        arrive=f"{origin} → {destination} {arrived.isoformat()}",
                        leave=f"{leaves[0]} → {leaves[1]} {leaves[2].isoformat()}",
                        reached=reached.isoformat(),
                    ))
        else:
            onward = sorted((leg for leg in dated if leg[3] & there and not leg[4] & there and leg[2] >= arrived),
                            key=lambda leg: leg[2])
            if not onward or onward[0][2] == arrived:
                continue
            leaves = onward[0]
            count = (leaves[2] - arrived).days
            if count > MAX_NIGHTS or arrived.isoformat() in booked_days:
                continue
            made.append(dict(
                place=shown(destination, by), checkin=arrived.isoformat(), checkout=leaves[2].isoformat(), nights=count,
                arrive=f"{origin} → {destination} {arrived.isoformat()}",
                leave=f"{leaves[0]} → {leaves[1]} {leaves[2].isoformat()}",
            ))
        for each in made:
            key = night_key(each)  # CDG, ORY and Paris are one place: one night (2026-12-13 review)
            if key in seen:
                continue
            seen.add(key)
            found.append(each)
    return sorted(found, key=lambda night: night["checkin"])


GROUND_MODES = {"ground", "bus", "coach", "train", "rail", "railway", "ferry", "boat", "car", "drive", "taxi", "walk",
                "transit"}
AIR_MODES = {"air", "flight", "fly", "plane"}


def mode(leg: tuple) -> str | None:
    """A leg's "air" or "ground", from its fourth item (a links leg's `by`, a plan block's `mode`); None if unknown."""
    said = str(leg[3]).strip().casefold() if len(leg) > 3 and leg[3] else ""
    return "air" if said in AIR_MODES else "ground" if said in GROUND_MODES else None


def plan_legs(plan: dict | None) -> tuple[list[tuple], set[str]]:
    """The stored plan's travel blocks as legs (from, to, the day's date), place IDs read as their names, and the
    dates whose night the plan already places (a day `base`, a stay booking that is not cancelled)."""
    plan = plan or {}
    names = {place["id"]: place.get("name") or place.get("name_local") or place["id"] for place in plan.get("places") or []}
    legs, booked = [], set()
    for entry in plan.get("days") or []:
        when = str(entry.get("date"))
        if entry.get("base"):
            booked.add(when)
        for option in entry.get("plans") or []:
            for track in option.get("tracks") or []:
                for block in track.get("blocks") or []:
                    end = block.get("destination") or block.get("place")
                    if block.get("kind") == "travel" and block.get("origin") and end:
                        legs.append((names.get(block["origin"], block["origin"]), names.get(end, end), when,
                                     block.get("mode")))
    for booking in plan.get("bookings") or []:
        if str(booking.get("kind", "")).casefold() in STAY_KINDS and booking.get("status") != "cancelled":
            booked.add(str(booking.get("date")))
    return legs, booked


@cache
def city_points() -> dict[str, tuple[float, float]]:
    """render/city_coords.tsv (OpenTravelData, generated by scripts/build_city_coords.py): a city code's centre."""
    from importlib.resources import files

    points = {}
    for line in (files("tripwright.render") / "city_coords.tsv").read_text(encoding="utf-8").splitlines():
        if line and not line.startswith("#"):
            code, lat, lon = line.split("\t")
            points[code] = (float(lat), float(lon))
    return points


def point(place: str) -> tuple[float, float] | None:
    """Where a night's place is: its city's centre, an airport's city's ("BVA" is Paris), or None."""
    from tripwright.render import links

    code = resolved(place)
    places = links.flight_places()["places"]
    if code and ("city", code) not in places and ("airport", code) in places:
        code = places[("airport", code)][2]
    return city_points().get(code) if code else None


def trivago(night: dict, adults: int = 1, language: str = "zh") -> dict:
    """The connected trivago tool's call for one night, ready to send: the city's centre from city_coords.tsv (trivago's
    own description asks the caller for the coordinates); a place the table does not know leaves them to the host."""
    found = point(night["place"])
    if found:
        north, east = found
    else:
        north = f"<{night['place']} 市中心的纬度>" if language != "en" else f"<latitude of central {night['place']}>"
        east = f"<{night['place']} 市中心的经度>" if language != "en" else f"<longitude of central {night['place']}>"
    return dict(tool="trivago-accommodation-radius-search", arguments=dict(
        latitude=north, longitude=east, arrival=night["checkin"], departure=night["checkout"], adults=adults, rooms=1))


def claim(night: dict, adults: int = 1, language: str = "zh") -> str:
    if language == "en":
        return (f"<which property>, {night['place']}, check-in {night['checkin']}, check-out {night['checkout']}, "
                f"{adults} adult{'s' if adults > 1 else ''}, <per night or for the stay>")
    return f"<哪家>，{night['place']}，{night['checkin']} 入住、{night['checkout']} 退房，{adults} 人，<每晚价还是总价>"


def listing(night: dict, language: str) -> str:
    """One night as the step lists it. A night on board says so (plural when spanning multiple nights); a room after a
    night ride is checked into on the day the ride arrives."""
    ride = night.get("on_board")
    if ride:
        leg = f"{ride['origin']} → {ride['destination']}"
        leave = night.get("leave")
        if language == "en":
            tail = f"; leave {leave}" if leave else ""
            if night["nights"] > 1:
                return (f"{night['place']}, {night['nights']} nights on board ({night['checkin']} to {night['checkout']}; "
                        f"{leg}, leaves {ride['date']}, arrives {ride['arrive']}{tail})")
            return (f"{night['place']}, the night of {night['checkin']} on board ({leg}, leaves {ride['date']}, arrives "
                    f"{ride['arrive']}{tail})")
        tail = f"；{leave} 走" if leave else ""
        if night["nights"] > 1:
            return (f"{night['place']} {night['checkin']} 至 {night['checkout']} 共 {night['nights']} 晚在车上"
                    f"（{leg} {ride['date']} 出发、{ride['arrive']} 到{tail}）")
        return f"{night['place']} {night['checkin']} 晚在车上（{leg} {ride['date']} 出发、{ride['arrive']} 到{tail}）"
    if night.get("reached"):
        if language == "en":
            return (f"{night['place']}, {night['checkin']} to {night['checkout']} (arrive {night['arrive']} overnight, "
                    f"on {night['reached']}; leave {night['leave']})")
        return (f"{night['place']} {night['checkin']} 入住、{night['checkout']} 退房（{night['arrive']} 出发、"
                f"{night['reached']} 到，{night['leave']} 走）")
    if language == "en":
        return f"{night['place']}, {night['checkin']} to {night['checkout']} (arrive {night['arrive']}, leave {night['leave']})"
    return f"{night['place']} {night['checkin']} 入住、{night['checkout']} 退房（{night['arrive']} 到，{night['leave']} 走）"


WAYS = {
    "zh": "在车上的一晚带 ways：ride 是坐这一程，room_instead 是同一天白天的车（room_instead.ride）加这一晚住宿"
          "（room_instead.night，含 trivago、links 和带 date、place 的 record）；记价照各自的 record.arguments 填"
          "（ride 带 from、to、date、arrive；room_instead.ride 带 from、to、date；room_instead.night 带 date、place），"
          "两条都标价，让用户选。",
    "en": " A night on board has `ways`: `ride` (that ride) and `room_instead` (`room_instead.ride` for a daytime ride "
          "the same day plus `room_instead.night` for that night's room, with its `trivago`, `links`, and `record` "
          "carrying `date` and `place`). Record each price with its `record.arguments` (`ride`: `from`, `to`, `date`, "
          "`arrive`; `room_instead.ride`: `from`, `to`, `date`; `room_instead.night`: `date`, `place`); price both so "
          "the user can choose.",
}


def say(found: list[dict], language: str = "zh") -> str:
    """The step, as one to do before answering (2026-12-13: told "if the plan sleeps there, price that night too",
    hosts in 10 replays wrote "I haven't priced a hotel, I can if you like" and priced none). It says the trivago call
    is filled in only when it is: a place without coordinates leaves them to the host (2026-12-13 review). The host no
    longer judges whether a leg arrives the next day: an `arrive` it declares does (2026-12-14: told to skip a night on
    a bus, hosts in replays skipped nights the user could have slept in)."""
    filled = all(isinstance(trivago(night)["arguments"]["latitude"], float) for night in found)
    has_on_board = any(night.get("on_board") for night in found)
    all_on_board = bool(found) and all(night.get("on_board") for night in found)
    if language == "en":
        listed = "; ".join(listing(night, language) for night in found)
        call = ("make the night's `trivago` call as given (its arguments are filled in)" if filled else
                "make the night's `trivago` call, first putting the city centre's coordinates where it has angle brackets")
        if all_on_board:
            step2 = ("2. Record each price you quote first: query(kind='web_evidence', "
                     "arguments=ways.*.record.arguments) (use each way's own `record.arguments` under `ways`, with its "
                     "structured fields and `claim`). ")
        elif has_on_board:
            step2 = ("2. Record each price you quote first: query(kind='web_evidence', "
                     "arguments=stay.record.arguments) with the night's `claim` for ordinary nights, and each "
                     "`ways.*.record.arguments` for nights on board. ")
        else:
            step2 = ("2. Record each room price you quote first: query(kind='web_evidence', "
                     "arguments=stay.record.arguments), with the night's `claim`. ")
        return (f"Before you answer, price the night on the way; do not offer to look it up later: {listed}. The total "
                f"includes this night. 1. With trivago connected, {call}; without it, give the night's `links` and say "
                f"the price is on the page. {step2}3. In the answer give two or three rooms, "
                "per night or for the stay, and add the night to the total. Dates are each leg's departure date: a bus "
                "or train that arrives the next day gets `arrive` (its arrival date) in links, and its night is listed "
                "as one on board." + (WAYS["en"] if has_on_board else ""))
    listed = "；".join(listing(night, language) for night in found)
    call = "照那一晚的 trivago 原样调（参数已填好）" if filled else "照那一晚的 trivago 调，尖括号里的经纬度先填上那座城中心的"
    if all_on_board:
        step2 = ("② 写进回答的每个价先记一条：query(kind='web_evidence', arguments=ways.*.record.arguments)"
                 "（车票和房价各自照 ways 下对应的 record.arguments 填，含结构化字段与 claim）。")
    elif has_on_board:
        step2 = ("② 写进回答的每个价先记一条：普通夜照 query(kind='web_evidence', arguments=stay.record.arguments) "
                 "与那一晚的 claim 填；在车上的一晚照各自 ways.*.record.arguments 填。")
    else:
        step2 = "② 写进回答的每个房价先记一条：query(kind='web_evidence', arguments=stay.record.arguments)，claim 照那一晚的 claim 填。"
    return (f"写回答前先查途中这一晚的房价，不要改成问用户要不要查：{listed}。总价要把这一晚算进去。"
            f"① 连着 trivago：{call}；没连就给那一晚的 links，写明价在页面上。"
            f"{step2}"
            "③ 回答里给两三家，写每晚价还是总价，总价算进这一晚。日期按各段的出发日算：第二天才到的大巴、火车，在 links 那一段写上 "
            "arrive（到达日），那一晚就列成在车上。" + (WAYS["zh"] if has_on_board else ""))


MISSING_FIELDS = {
    "zh": {
        "ride": "ride（照 ways.ride.record 带 from、to、date、arrive）",
        "room_instead.ride": "room_instead.ride（照 ways.room_instead.ride.record 带 from、to、date）",
        "room_instead.night": "room_instead.night（照 ways.room_instead.night.record 带 date、place）",
    },
    "en": {
        "ride": "ride (with from, to, date, arrive as in ways.ride.record)",
        "room_instead.ride": "room_instead.ride (with from, to, date as in ways.room_instead.ride.record)",
        "room_instead.night": "room_instead.night (with date, place as in ways.room_instead.night.record)",
    },
}


def reminder(found: list[dict], language: str = "zh") -> str:
    """What a fare's `say` adds when its recording tells a night: the line hosts follow points to the step. A night on
    board names each unpriced item in `missing` together with the structured fields its template requires."""
    words = "en" if language == "en" else "zh"

    def item(night):
        unpriced_ways = night.get("missing")
        if not unpriced_ways:
            return f"{night['place']} {night['checkin']}"
        described = [MISSING_FIELDS[words].get(name, name) for name in unpriced_ways]
        if words == "en":
            return f"{night['place']} {night['checkin']}, {' and '.join(described)} not priced yet"
        return f"{night['place']} {night['checkin']} 还缺 {'、'.join(described)}的价"

    listed = ("; " if words == "en" else "；").join(item(night) for night in found)
    if any(night.get("missing") for night in found):
        if words == "en":
            return f" Before answering, one more step: price what `stay` still misses ({listed}), and record it."
        return f"写回答前还有一步：照 stay 把还缺的价查了、记了（{listed}）。"
    if words == "en":
        return f" Before answering, one more step: price the night on the way ({listed}) as `stay` says, and add it to the total."
    return f"写回答前还有一步：照 stay 查途中那一晚（{listed}）的房价、记价，总价算进去。"


def missing(night: dict, fares: list[dict]) -> list[str]:
    """Which parts of a night on board's two ways have no structured fare recorded yet (never reads `claim` text):
    - `ride`: fare with `from`/`to` matching the night ride, `date == ride.date`, and `arrive == ride.arrive`;
    - `room_instead.ride`: fare with `from`/`to` matching the night ride, `date == ride.date`, and no `arrive` (or
      `arrive == date`);
    - `room_instead.night`: room fare with structured `date == night.checkin` and `place` matching the night's town."""
    ride = night["on_board"]
    want_origin = _fare_end_code(ride["origin"], ground_fallback=True)
    want_dest = _fare_end_code(ride["destination"], ground_fallback=True)
    target_place = _ground_fare_place(ride["destination"])
    room_night = (dict(night, place=target_place, arrive=f"{ride['origin']} → {target_place} {ride['date']}")
                  if target_place else night)
    rode = day_rode = roomed = False
    for record in fares:
        fare_date = record.get("date")
        if not fare_date:
            continue
        fare_place = record.get("place")
        if fare_place:
            if fare_date == night["checkin"] and same_place(room_night, fare_place):
                roomed = True
            continue
        fare_from, fare_to = record.get("from"), record.get("to")
        if not (fare_from and fare_to and want_origin and want_dest):
            continue
        if fare_date != ride["date"]:
            continue
        if _fare_end_code(fare_from) != want_origin or _fare_end_code(fare_to) != want_dest:
            continue
        fare_arrive = record.get("arrive")
        if fare_arrive == ride["arrive"]:
            rode = True
        elif fare_arrive is None or fare_arrive == ride["date"]:
            day_rode = True
    return [name for name, done in (
        ("ride", rode),
        ("room_instead.ride", day_rode),
        ("room_instead.night", roomed),
    ) if not done]


def ways(night: dict, adults: int, language: str, currency: str | None) -> dict:
    """A night on board's two ways, as data (principle 8: the service lists them, the user chooses): `ride`, that
    ride's same-day bus and train search and its record; `room_instead`, a ride the same day from the same search and
    a room in the town for that night, with its trivago call, stay links and record. Record slots carry structured
    `from`/`to`/`date`/`arrive` (night ride), `from`/`to`/`date` (daytime ride), and `date`/`place` (room)."""
    from tripwright import fares
    from tripwright.render import links

    ride, en = night["on_board"], language == "en"
    leg, people = f"{ride['origin']} → {ride['destination']}", f"{adults} adult{'s' if adults > 1 else ''}" if en else f"{adults} 人"
    try:
        rows = links.search_links(ground=[(ride["origin"], ride["destination"], ride["date"])], adults=adults, currency=currency)
    except ValueError:
        try:
            rows = links.search_links(
                ground=[(shown(ride["origin"], "ground"), shown(ride["destination"], "ground"), ride["date"])],
                adults=adults, currency=currency,
            )
        except ValueError:
            rows = []
    try:
        stays_rows = links.search_links(place=night["place"], checkin=night["checkin"], checkout=night["checkout"],
                                        adults=adults, currency=currency)
    except ValueError:
        stays_rows = []
    from_val = _ground_fare_place(ride["origin"])
    to_val = _ground_fare_place(ride["destination"])
    leg_ends = {"from": from_val, "to": to_val} if from_val and to_val else {}
    place = {"place": to_val} if to_val else {}

    def record(claim_text, **more):
        return dict(fares.RECORD[language], arguments=dict(fares.RECORD[language]["arguments"], **more, claim=claim_text))

    searched = [dict(site=row["site"], url=row["url"]) for row in rows]
    return dict(
        ride=dict(leg=leg, date=ride["date"], arrive=ride["arrive"], links=searched, record=record(
            f"<which departure>, {leg}, leaves {ride['date']}, arrives {ride['arrive']}, {people}" if en else
            f"<哪一班>，{leg}，{ride['date']} 出发、{ride['arrive']} 到，{people}",
            **leg_ends, date=ride["date"], arrive=ride["arrive"])),
        room_instead=dict(
            ride=dict(leg=leg, date=ride["date"], links=searched, record=record(
                f"<which departure>, {leg}, {ride['date']} by day, {people}" if en else
                f"<哪一班>，{leg}，{ride['date']} 白天，{people}",
                **leg_ends, date=ride["date"])),
            night=dict(place=night["place"], checkin=night["checkin"], checkout=night["checkout"],
                       trivago=trivago(night, adults, language), links=[dict(site=row["site"], url=row["url"]) for row in stays_rows],
                       record=record(claim(night, adults, language), date=night["checkin"], **place))))


def block(found: list[dict], language: str = "zh", *, adults: int = 1, currency: str | None = None) -> dict:
    """`stay`: the step, then each night with its trivago call, its stay links and the claim of its recording call; a
    night on board with its two `ways` in their place."""
    from tripwright import fares
    from tripwright.render import links

    words = "en" if language == "en" else "zh"
    listed = []
    for night in found:
        if night.get("on_board"):
            listed.append(dict(night, ways=ways(night, adults, words, currency)))
            continue
        try:
            rows = links.search_links(place=night["place"], checkin=night["checkin"], checkout=night["checkout"],
                                      adults=adults, currency=currency)
        except ValueError:
            rows = []
        listed.append(dict(night, trivago=trivago(night, adults, words),
                           links=[dict(site=row["site"], url=row["url"]) for row in rows], claim=claim(night, adults, words)))
    return dict(say=say(found, words), nights=listed, record=fares.RECORD[words])
