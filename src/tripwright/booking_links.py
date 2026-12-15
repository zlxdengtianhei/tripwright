"""The booking link a recorded fare keeps, when the host copies a fare tool's tracking link (2026-12-15).

Virail's `bookingUrl` is mostly a tracking link around the seller's page: an Awin link (`www.awin1.com/cread.php`)
whose `ued` holds a FlixBus search page, or an Impact link (`omio.sjv.io`) whose `u` holds an Omio link with a signed
token. They run to about 600 characters. Hosts cut, garble, or invent them; refusing the whole fare call caused hosts
to drop the price instead of retrying.

So a fare's `url` is inspected here before it is stored:
- an Awin link whose target is an https FlixBus `/search` page (no user part, no other port) with both cities and a
  real date is stored silently as that page (`action="unwrapped"`); a complete non-FlixBus target or non-https/unsafe
  target keeps the Awin link as given (`action="kept"`);
- a whole Omio token link (three base64url parts, JSON header/payload naming a real departure date and both stations,
  43-char signature), a complete Omio search widget link (`/links/<uuid>?departurePosTerm=...&arrivalPosTerm=...&departureDate=YYYY-MM-DD`,
  which `links` gives), and any other non-tracking address are kept as given (`action="kept"`); note that a structurally
  complete fake token cannot be cryptographically verified offline and is kept as given;
- a cut Awin link (missing `ued`, truncated before a complete FlixBus `/search` page, or missing a city/real date),
  an incomplete Omio widget link (missing `departurePosTerm`, `arrivalPosTerm`, or valid `departureDate`), or an Omio
  link with a cut/incomplete token or recognizable made-up path is NOT stored and does NOT refuse the fare: when
  structured `from`, `to`, and `date` are all provided and match the service's ground-city table (exact city/station
  name, a known city name followed by a fixed whitelist station suffix such as `Hbf` or `Ostbahnhof`, or a
  country-checked IATA city/airport code — never first-word fallback), the service builds its own prefilled search page
  (`render.links.flixbus_trip` / `omio_trip`) (`action="replaced"`). It never guesses origin, destination, or date from
  free-text `claim` (D-70): when structured `from`, `to`, or `date` is missing (or a city/station is not recognized),
  the fare is still accepted without a link (`url=None`, `action="dropped"`).

The caller still validates any non-None returned address with `public_url` (http or https, with a host). Offline: no
network call is made.
"""
from __future__ import annotations

import base64
import binascii
import json
import re
import unicodedata
from dataclasses import dataclass
from datetime import date as Date
from urllib.parse import parse_qs, urlsplit

RIDE_DATE = re.compile(r"(\d{2})\.(\d{2})\.(\d{4})")
ISO_DAY = re.compile(r"(\d{4})-(\d{2})-(\d{2})")
OMIO_HOST = re.compile(r"(?:www\.)?omio\.(?:[a-z]{2,3}|co\.uk|com\.[a-z]{2})")  # omio.com, www.omio.de, omio.co.uk
OMIO_WIDGET = re.compile(r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}")
TOKEN_PART = re.compile(r"[A-Za-z0-9_-]+")
SIGNATURE_LENGTH = 43  # an HS256 signature, base64url without padding
_FLIXBUS_PREFIXES = (
    "https://shop.global.flixbus.com/search",
    "https://global.flixbus.com/search",
    "https://www.flixbus.com/search",
    "https://shop.flixbus.com/search",
)


@dataclass(frozen=True)
class LinkOutcome:
    url: str | None
    action: str  # "kept" | "unwrapped" | "replaced" | "dropped"
    reason_zh: str | None = None
    reason_en: str | None = None
    why_no_prefill_zh: str | None = None
    why_no_prefill_en: str | None = None
    source: str | None = None  # fallback domain when url is None


def resolve(
    url: str,
    *,
    day: str | None = None,
    origin: str | None = None,
    destination: str | None = None,
) -> LinkOutcome:
    """Inspect a fare's `url`: unwrap whole Awin->FlixBus links, keep valid links unchanged, and replace cut or
    recognizably malformed Awin/Omio links with the service's prefilled search page when structured `origin`,
    `destination`, and `day` are present (or drop the link otherwise — never guessing from free text)."""
    parts = urlsplit(url)
    host = _host(parts)
    if parts.scheme not in ("http", "https"):
        return LinkOutcome(url=url, action="kept")
    if host in ("www.awin1.com", "awin1.com") and parts.path == "/cread.php":
        status, value = _inspect_awin(parse_qs(parts.query))
        if status == "unwrapped":
            return LinkOutcome(url=value, action="unwrapped")
        if status == "kept":
            return LinkOutcome(url=url, action="kept")
        reason_zh, reason_en, fallback_source = value
        return _fallback(
            prefer="flixbus",
            origin=origin,
            destination=destination,
            day=day,
            reason_zh=reason_zh,
            reason_en=reason_en,
            fallback_source=fallback_source,
        )
    if host == "omio.sjv.io":
        problem = _inspect_omio((parse_qs(parts.query).get("u") or [""])[0])
        if problem is not None:
            return _fallback(
                prefer="omio",
                origin=origin,
                destination=destination,
                day=day,
                reason_zh=problem[0],
                reason_en=problem[1],
                fallback_source="omio.com",
            )
    elif OMIO_HOST.fullmatch(host) and parts.path.startswith("/links/"):
        problem = _inspect_omio(url)
        if problem is not None:
            return _fallback(
                prefer="omio",
                origin=origin,
                destination=destination,
                day=day,
                reason_zh=problem[0],
                reason_en=problem[1],
                fallback_source="omio.com",
            )
    return LinkOutcome(url=url, action="kept")


def _host(parts) -> str:
    return (parts.hostname or "").rstrip(".").lower()


def _inspect_awin(query: dict) -> tuple[str, object]:
    """Classify an Awin tracking link: `("unwrapped", flixbus_url)`, `("kept", None)`, or
    `("bad", (reason_zh, reason_en, fallback_source))`."""
    target = (query.get("ued") or [""])[0]
    if not target:
        return "bad", (
            "Awin 跳转链接缺少目标页（ued），复制时被截断",
            "the Awin tracking link lacks its target (ued) and was cut when copied",
            "awin1.com",
        )
    parts = urlsplit(target)
    if parts.scheme == "":
        if target.startswith("//"):
            return "kept", None
        return "bad", (
            "Awin 链接里的目标页被截断，不是完整的 FlixBus 搜索页",
            "the target inside the Awin link was cut before a complete FlixBus /search page",
            "flixbus.com",
        )
    try:
        port = parts.port
    except ValueError:
        return "kept", None
    if parts.scheme != "https" or parts.username is not None or port not in (None, 443):
        return "kept", None
    host = _host(parts)
    if host == "flixbus.com" or host.endswith(".flixbus.com"):
        if parts.path != "/search":
            return "bad", (
                "Awin 链接里的目标不是完整的 FlixBus 搜索页（/search），复制时被截断",
                "the target inside the Awin link is not a complete FlixBus /search page and was cut when copied",
                host,
            )
        fields = {name: (values[0] if values else "") for name, values in parse_qs(parts.query).items()}
        missing = [name for name in ("departureCity", "arrivalCity") if not fields.get(name)]
        if not _ride_date(fields.get("rideDate", "")):
            missing.append("rideDate (DD.MM.YYYY)")
        if missing:
            listed = ", ".join(missing)
            return "bad", (
                f"Awin 链接里的 FlixBus 搜索页缺少 {listed}，复制时被截断",
                f"the FlixBus page inside the Awin link lacks {listed} and was cut when copied",
                host,
            )
        return "unwrapped", target
    if not host or "." not in host or "%" in host or any(p.startswith(target.lower()) for p in _FLIXBUS_PREFIXES):
        return "bad", (
            "Awin 链接里的目标页被截断，不是完整的 FlixBus 搜索页",
            "the target inside the Awin link was cut before a complete FlixBus /search page",
            "flixbus.com",
        )
    return "kept", None


def _calendar_day(year: str, month: str, day: str) -> bool:
    try:
        Date(int(year), int(month), int(day))
    except ValueError:
        return False
    return True


def _iso_day(text: str | None) -> str | None:
    if not isinstance(text, str):
        return None
    cleaned = text.strip()
    match = ISO_DAY.fullmatch(cleaned)
    return cleaned if match and _calendar_day(*match.groups()) else None


def _ride_date(text: str) -> bool:
    match = RIDE_DATE.fullmatch(text)
    return bool(match) and _calendar_day(match[3], match[2], match[1])


def _inspect_omio(link: str) -> tuple[str, str] | None:
    """Return None when `link` is a complete https Omio `/links/` search page:
    - Omio's search widget (`/links/<uuid>`) with non-empty `departurePosTerm`, `arrivalPosTerm`, and a real
      `departureDate` (`YYYY-MM-DD`); or
    - a structurally whole token: three base64url parts, JSON header, JSON payload naming a real departure date and
      both stations, and a 43-char signature (a structurally valid fake token cannot be verified offline and passes).
    Otherwise return `(reason_zh, reason_en)`."""
    parts = urlsplit(link)
    try:
        port = parts.port
    except ValueError:
        port = -1
    if (parts.scheme != "https" or parts.username is not None or port not in (None, 443)
            or not OMIO_HOST.fullmatch(_host(parts)) or not parts.path.startswith("/links/")):
        return (
            "Omio 链接被截断、不完整或属于可识别的自编路径",
            "the Omio link is cut, incomplete, or a recognizable made-up path",
        )
    tail = parts.path[len("/links/"):]
    if OMIO_WIDGET.fullmatch(tail):
        fields = {name: (values[0] if values else "") for name, values in parse_qs(parts.query).items()}
        if (fields.get("departurePosTerm", "").strip() and fields.get("arrivalPosTerm", "").strip()
                and _iso_day(fields.get("departureDate", "")) is not None):
            return None
        return (
            "Omio 预填链接缺少出发地、到达地或有效日期（departureDate），复制时被截断",
            "the Omio prefilled search link lacks departurePosTerm, arrivalPosTerm, or a valid departureDate",
        )
    pieces = tail.split(".")
    if len(pieces) != 3 or not all(TOKEN_PART.fullmatch(piece) for piece in pieces) or len(pieces[2]) != SIGNATURE_LENGTH:
        return (
            "Omio 链接的签名串被截断、不完整或属于可识别的自编路径",
            "the Omio /links/ address has a cut, incomplete, or recognizable made-up path/token",
        )
    header, payload = _json_part(pieces[0]), _json_part(pieces[1])
    if not isinstance(header, dict) or not isinstance(payload, dict):
        return (
            "Omio 链接的签名串被截断、不完整或属于可识别的自编路径",
            "the Omio /links/ address has a cut, incomplete, or recognizable made-up path/token",
        )
    if (_iso_day(str(payload.get("departureDate", ""))) is not None
            and payload.get("departurePosition") not in (None, "") and payload.get("arrivalPosition") not in (None, "")):
        return None
    return (
        "Omio 链接的签名串缺少有效出发日期或两端车站",
        "the Omio token lacks a valid departureDate or both stations",
    )


def _json_part(piece: str):
    try:
        return json.loads(base64.urlsafe_b64decode(piece + "=" * (-len(piece) % 4)))
    except (binascii.Error, ValueError):
        return None


def _ascii_fold(text: str) -> str:
    return "".join(ch for ch in unicodedata.normalize("NFKD", text) if not unicodedata.combining(ch)).casefold()


# Fixed whitelist of unambiguous European station suffixes allowed after a known ground city name
# (matched case- and accent-insensitively at a whitespace/hyphen boundary, with optional trailing dot).
# Multi-word suffixes come first; non-whitelisted suffixes such as "London Ontario" or "London St Pancras" stay None.
STATION_SUFFIXES: tuple[str, ...] = (
    "Stazione Centrale",
    "Central Station",
    "Main Station",
    "Train Station",
    "Railway Station",
    "Bus Station",
    "Gare Centrale",
    "Hauptbahnhof",
    "Ostbahnhof",
    "Westbahnhof",
    "Südbahnhof",
    "Nordbahnhof",
    "Centralstation",
    "Bahnhof",
    "Centrale",
    "Centraal",
    "Stazione",
    "Estación",
    "Central",
    "Station",
    "Termini",
    "Gare",
    "Hbf",
    "Bhf",
    "HB",
)

_STATION_SUFFIX_PATTERNS: tuple[re.Pattern[str], ...] = tuple(
    re.compile(
        r"^(?P<city>.+?)[\s\-]+"
        + r"[\s\-]+".join(re.escape(part) for part in _ascii_fold(suffix).split())
        + r"\.?$"
    )
    for suffix in STATION_SUFFIXES
)


def _lookup_ground_key(text: str, names: dict[str, str], stations: dict[str, str], folded) -> str | None:
    """Match an exact folded ground city/station name, or a known ground city name followed by one fixed-whitelist
    station suffix (never falling back to arbitrary first-word prefixes)."""
    f = folded(text)
    if key := names.get(f) or stations.get(f):
        return key
    plain = _ascii_fold(text.strip())
    for pattern in _STATION_SUFFIX_PATTERNS:
        match = pattern.match(plain)
        if match and (key := names.get(folded(match["city"]))):
            return key
    return None


def _ground_place_name(text: str) -> str | None:
    """Resolve a structured city/station name or 3-letter IATA city/airport code strictly against
    `ground_cities.yaml` (exact folded city or station name, a known city name followed by one fixed-whitelist
    station suffix such as `Hbf` or `Ostbahnhof`, optional `City, CC` qualifier, or country-checked IATA city
    mapping — never using the 34-city first-word prefix fallback)."""
    from tripwright.render import links

    cleaned = str(text or "").strip()
    if not cleaned:
        return None
    cities = links.ground_cities()
    names = links.ground_names()
    stations = links.ground_station_names()
    qualified = links.GROUND_QUALIFIED.match(cleaned)
    if qualified and qualified["country"].upper() in links._known_countries():
        cc = qualified["country"].upper()
        key = _lookup_ground_key(qualified["name"].strip(), names, stations, links.folded)
        if key and cities[key].get("country") == cc:
            return f"{cities[key]['names'][0]}, {cc}"
        return None
    if key := _lookup_ground_key(cleaned, names, stations, links.folded):
        city = cities[key]
        return f"{city['names'][0]}, {city['country']}" if city.get("country") else city["names"][0]
    if re.fullmatch(r"[A-Za-z]{3}", cleaned):
        table = links.flight_places()
        upper = cleaned.upper()
        if ("city", upper) in table["places"]:
            city_country, _, city_code, _ = table["places"][("city", upper)]
        elif ("airport", upper) in table["places"]:
            city_country, _, city_code, _ = table["places"][("airport", upper)]
        else:
            city_country, city_code = None, None
        if city_code:
            for spelling in table["spellings"].get(("city", city_code), ()):
                if (key := names.get(links.folded(spelling))) and cities[key].get("country") == city_country:
                    return f"{cities[key]['names'][0]}, {city_country}"
    return None


def _fallback(
    *,
    prefer: str,
    origin: str | None,
    destination: str | None,
    day: str | None,
    reason_zh: str,
    reason_en: str,
    fallback_source: str,
) -> LinkOutcome:
    from tripwright.render import links

    o_raw = origin.strip() if isinstance(origin, str) and origin.strip() else None
    d_raw = destination.strip() if isinstance(destination, str) and destination.strip() else None
    resolved_day = _iso_day(day)
    missing_zh, missing_en = [], []
    if not (o_raw and d_raw):
        missing_zh.append("起终点")
        missing_en.append("origin/destination")
    if not resolved_day:
        missing_zh.append("日期")
        missing_en.append("date")
    if missing_zh:
        joined_zh = "或".join(missing_zh) if len(missing_zh) == 2 else missing_zh[0]
        joined_en = " and ".join(missing_en) if len(missing_en) == 2 else missing_en[0]
        return LinkOutcome(
            url=None,
            action="dropped",
            reason_zh=reason_zh,
            reason_en=reason_en,
            why_no_prefill_zh=f"缺结构化{joined_zh}，没换预填页；要链接请调 query(kind=links)",
            why_no_prefill_en=f"missing structured {joined_en}, so no prefilled page was built; call query(kind=links) if you need a link",
            source=fallback_source,
        )
    o_city = _ground_place_name(o_raw)
    d_city = _ground_place_name(d_raw)
    if not (o_city and d_city):
        unlisted = [raw for raw, city in ((o_raw, o_city), (d_raw, d_city)) if not city]
        shown = "、".join(repr(x) for x in unlisted)
        shown_en = ", ".join(repr(x) for x in unlisted)
        return LinkOutcome(
            url=None,
            action="dropped",
            reason_zh=reason_zh,
            reason_en=reason_en,
            why_no_prefill_zh=f"服务地面城市表里没有 {shown}，没换预填页；要链接请去运营方官网搜",
            why_no_prefill_en=f"{shown_en} is not in the service's ground-city table, so no prefilled search page could be built",
            source=fallback_source,
        )
    builders = (links.flixbus_trip, links.omio_trip) if prefer == "flixbus" else (links.omio_trip,)
    for builder in builders:
        try:
            built = builder(o_city, d_city, resolved_day)
        except ValueError:
            built = None
        if built:
            return LinkOutcome(
                url=built,
                action="replaced",
                reason_zh=reason_zh,
                reason_en=reason_en,
            )
    return LinkOutcome(
        url=None,
        action="dropped",
        reason_zh=reason_zh,
        reason_en=reason_en,
        why_no_prefill_zh="服务城市表缺少对应站点的搜索号，没换预填页",
        why_no_prefill_en="the city table lacks search IDs for this site, so no prefilled search page could be built",
        source=fallback_source,
    )
