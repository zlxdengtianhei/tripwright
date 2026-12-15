"""The booking link a recorded fare keeps, when the host copies a fare tool's tracking link (2026-12-15).

Virail's `bookingUrl` is mostly a tracking link around the seller's page: an Awin link (`www.awin1.com/cread.php`)
whose `ued` holds a FlixBus search page, or an Impact link (`omio.sjv.io`) whose `u` holds an Omio link with a signed
token. They run to about 600 characters. Hosts cut, garble, or invent them; refusing the whole fare call caused hosts
to drop the price instead of retrying.

So a fare's `url` is inspected here before it is stored:
- an Awin link whose target is an https FlixBus search page (no user part, no other port) with both cities and a full
  date is stored silently as that page (`action="unwrapped"`); a target of another site or form keeps the Awin link as
  given (`action="kept"`);
- a whole Omio token link, Omio's own search widget link (`/links/<uuid>?departurePosTerm=…`, which `links` gives), and
  any other non-tracking address are kept as given (`action="kept"`);
- a cut Awin link, a FlixBus target missing a city or a real date, or a cut, garbled, or made-up Omio link is NOT
  stored and does NOT refuse the fare: the service builds its own prefilled search page (`render.links.flixbus_trip` /
  `omio_trip`) for that leg and date (`action="replaced"`). When origin, destination, date, or city IDs are unavailable,
  the fare is still accepted without a link (`url=None`, `action="dropped"`).

The caller still validates any non-None returned address with `public_url` (http or https, with a host). Offline: no
network call is made.
"""
from __future__ import annotations

import base64
import binascii
import json
import re
from dataclasses import dataclass
from datetime import date as Date
from urllib.parse import parse_qs, urlsplit

RIDE_DATE = re.compile(r"(\d{2})\.(\d{2})\.(\d{4})")
ISO_DAY = re.compile(r"(\d{4})-(\d{2})-(\d{2})")
OMIO_HOST = re.compile(r"(?:www\.)?omio\.(?:[a-z]{2,3}|co\.uk|com\.[a-z]{2})")  # omio.com, www.omio.de, omio.co.uk
OMIO_WIDGET = re.compile(r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}")
TOKEN_PART = re.compile(r"[A-Za-z0-9_-]+")
SIGNATURE_LENGTH = 43  # an HS256 signature, base64url without padding
ROUTE_SEP = re.compile(r"\s*(?:→|->|⇒|➝|⟶|\bto\b)\s*", re.IGNORECASE)
RIGHT_STOP = re.compile(
    r"(?:\d{4}[-/.]\d{1,2}[-/.]\d{1,2}|\d{4}\s*年|\d{1,2}\s*(?:jan|feb|mar|apr|may|jun|jul|aug|sep|oct|nov|dec)\b"
    r"|\b(?:jan|feb|mar|apr|may|jun|jul|aug|sep|oct|nov|dec)\w*\.?\s+\d{1,2}\b|\d{1,2}/\d{1,2}|[,，(（;；€£$]|$)",
    re.IGNORECASE,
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
    claim: str | None = None,
    today: Date | None = None,
) -> LinkOutcome:
    """Inspect a fare's `url`: unwrap whole Awin→FlixBus links, keep valid links unchanged, and replace cut/made-up
    Awin or Omio links with the service's prefilled search page (or drop the link when no prefilled page can be built)."""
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
            claim=claim,
            today=today,
            reason_zh=reason_zh,
            reason_en=reason_en,
            fallback_source=fallback_source,
        )
    if host == "omio.sjv.io":
        if not _omio_whole((parse_qs(parts.query).get("u") or [""])[0]):
            return _fallback(
                prefer="omio",
                origin=origin,
                destination=destination,
                day=day,
                claim=claim,
                today=today,
                reason_zh="Omio 链接的签名串被截断、不完整或非比价工具生成",
                reason_en="the Omio link's token is cut, garbled, or not one the fare tool gave",
                fallback_source="omio.com",
            )
    elif OMIO_HOST.fullmatch(host) and parts.path.startswith("/links/") and not _omio_whole(url):
        return _fallback(
            prefer="omio",
            origin=origin,
            destination=destination,
            day=day,
            claim=claim,
            today=today,
            reason_zh="Omio 链接的签名串被截断、不完整或属于自编路径",
            reason_en="the Omio /links/ address has a cut, garbled, or made-up token",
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
    host = _host(parts)
    try:
        port = parts.port
    except ValueError:
        return "kept", None
    if (parts.scheme != "https" or parts.username is not None or port not in (None, 443) or parts.path != "/search"
            or not (host == "flixbus.com" or host.endswith(".flixbus.com"))):
        return "kept", None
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


def _calendar_day(year: str, month: str, day: str) -> bool:
    try:
        Date(int(year), int(month), int(day))
    except ValueError:
        return False
    return True


def _ride_date(text: str) -> bool:
    match = RIDE_DATE.fullmatch(text)
    return bool(match) and _calendar_day(match[3], match[2], match[1])


def _omio_whole(link: str) -> bool:
    """An https Omio `/links/` address that opens a search: Omio's widget link (a UUID), or a whole token: three
    base64url parts, a JSON header, a JSON payload naming a real departure date and both stations, and a full-length
    signature. A token copied wrong in the middle can still pass."""
    parts = urlsplit(link)
    if parts.scheme != "https" or parts.username is not None or not OMIO_HOST.fullmatch(_host(parts)) \
            or not parts.path.startswith("/links/"):
        return False
    tail = parts.path[len("/links/"):]
    if OMIO_WIDGET.fullmatch(tail):
        return True
    pieces = tail.split(".")
    if len(pieces) != 3 or not all(TOKEN_PART.fullmatch(piece) for piece in pieces) or len(pieces[2]) != SIGNATURE_LENGTH:
        return False
    header, payload = _json_part(pieces[0]), _json_part(pieces[1])
    if not isinstance(header, dict) or not isinstance(payload, dict):
        return False
    day = ISO_DAY.fullmatch(str(payload.get("departureDate", "")))
    return (bool(day) and _calendar_day(*day.groups())
            and payload.get("departurePosition") not in (None, "") and payload.get("arrivalPosition") not in (None, ""))


def _json_part(piece: str):
    try:
        return json.loads(base64.urlsafe_b64decode(piece + "=" * (-len(piece) % 4)))
    except (binascii.Error, ValueError):
        return None


def _ground_place_name(text: str) -> str | None:
    """Resolve a city/station name or 3-letter IATA city/airport code to a name `ground_city_lookup` recognizes."""
    from tripwright.render import links

    cleaned = str(text or "").strip()
    if not cleaned:
        return None
    if links.ground_city_lookup(cleaned) is not None:
        return cleaned
    if re.fullmatch(r"[A-Za-z]{3}", cleaned):
        table = links.flight_places()
        upper = cleaned.upper()
        city_code = upper if ("city", upper) in table["places"] else (
            table["places"][("airport", upper)][2] if ("airport", upper) in table["places"] else None
        )
        if city_code:
            for spelling in table["spellings"].get(("city", city_code), ()):
                if links.ground_city_lookup(spelling) is not None:
                    return spelling
    return None


def _match_left_place(left: str) -> str | None:
    """Find the longest trailing city/station/code name on the left of a route arrow (e.g. 'Bus Salzburg' -> 'Salzburg',
    'TGV Paris Gare de Lyon' -> 'Paris Gare de Lyon', '火车 维也纳' -> '维也纳')."""
    text = re.sub(r"[\s,，:：;；()（）\-–—]+$", "", left).strip()
    if not text:
        return None
    # Split by whitespace first (handles Latin multi-word names and space-separated prefixes)
    words = text.split()
    for start in range(len(words)):
        candidate = " ".join(words[start:])
        if found := _ground_place_name(candidate):
            return found
    # Also scan trailing CJK/unspaced substrings (e.g. '维也纳' at end of '火车维也纳')
    tail = words[-1]
    for start in range(1, len(tail)):
        if found := _ground_place_name(tail[start:]):
            return found
    return None


def _match_right_place(right: str) -> str | None:
    """Find the longest leading city/station/code name on the right of a route arrow."""
    head = RIGHT_STOP.split(right.strip(), maxsplit=1)[0]
    text = re.sub(r"[\s,，:：;；()（）\-–—]+$", "", head).strip()
    if not text:
        return None
    words = text.split()
    for end in range(len(words), 0, -1):
        candidate = " ".join(words[:end])
        if found := _ground_place_name(candidate):
            return found
    first = words[0]
    for end in range(len(first) - 1, 0, -1):
        if found := _ground_place_name(first[:end]):
            return found
    return None


def _extract_leg(
    origin: str | None,
    destination: str | None,
    day: str | None,
    claim: str | None,
    today: Date | None,
) -> tuple[str | None, str | None, str | None]:
    from tripwright import stays

    resolved_day = day if (day and stays.day(day)) else None
    outbound = stays.RETURN.split(str(claim or ""), maxsplit=1)[0]
    if resolved_day is None and outbound:
        found_day = stays.first_date(outbound, today or Date.today())
        if found_day is not None:
            resolved_day = found_day.isoformat()
    o_name = origin.strip() if isinstance(origin, str) and origin.strip() else None
    d_name = destination.strip() if isinstance(destination, str) and destination.strip() else None
    if (o_name is None or d_name is None) and outbound:
        plain = re.sub(r"\([^()]*\)", " ", outbound)
        for match in ROUTE_SEP.finditer(plain):
            left_part = _match_left_place(plain[:match.start()])
            right_part = _match_right_place(plain[match.end():])
            if left_part and right_part:
                o_name = o_name or left_part
                d_name = d_name or right_part
                break
    return o_name, d_name, resolved_day


def _fallback(
    *,
    prefer: str,
    origin: str | None,
    destination: str | None,
    day: str | None,
    claim: str | None,
    today: Date | None,
    reason_zh: str,
    reason_en: str,
    fallback_source: str,
) -> LinkOutcome:
    from tripwright.render import links

    o_raw, d_raw, resolved_day = _extract_leg(origin, destination, day, claim, today)
    missing_zh, missing_en = [], []
    if not (o_raw and d_raw):
        missing_zh.append("起终点")
        missing_en.append("origin/destination")
    if not resolved_day:
        missing_zh.append("日期")
        missing_en.append("date")
    if missing_zh:
        return LinkOutcome(
            url=None,
            action="dropped",
            reason_zh=reason_zh,
            reason_en=reason_en,
            why_no_prefill_zh=f"拿不到{'和'.join(missing_zh)}，造不出预填搜索页",
            why_no_prefill_en=f"missing {' and '.join(missing_en)}, so no prefilled search page could be built",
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
            why_no_prefill_zh=f"服务地面城市表里没有 {shown}，造不出预填搜索页",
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
        why_no_prefill_zh="服务城市表缺少对应站点的搜索号，造不出预填搜索页",
        why_no_prefill_en="the city table lacks search IDs for this site, so no prefilled search page could be built",
        source=fallback_source,
    )
