"""The booking link a recorded fare keeps, when the host copies a fare tool's tracking link (2026-12-15).

Virail's `bookingUrl` is mostly a tracking link around the seller's page: an Awin link (`www.awin1.com/cread.php`)
whose `ued` holds a FlixBus search page, or an Impact link (`omio.sjv.io`) whose `u` holds an Omio link with a signed
token. They run to about 600 characters. In a replay of 21 ground fares recorded from Virail, 9 links did not work:
hosts cut the Awin link short or dropped its parameters, copied the Omio token wrong, or wrote an Omio link Virail
never gave. Hosts that took the FlixBus page out of `ued` themselves recorded a working link each time.

So a fare's `url` is read here before it is stored:
- an Awin link whose target is an https FlixBus search page (no user part, no other port) with both cities and a full
  date is stored as that page; a target of another site or form keeps the Awin link as given;
- an Awin link with no target, or a FlixBus target missing a city or the date, is refused with what to record instead;
- an Omio link carrying a token (`omio.sjv.io` with `u`, or `www.omio.<country>/links/<token>`) is kept as given when
  the token is whole (three parts, the date and both stations in it) and refused otherwise; the token's signature
  cannot be checked here. Omio's search widget link (`/links/<uuid>?departurePosTerm=…`, which `links` gives) is kept;
  any other `/links/` path is not a link Omio makes and is refused;
- any other address is kept as given. Kombo, Tictactrip and Deutsche Bahn partner links are short opaque codes with
  nothing to read.
The caller checks the address it gets back like any given address (http or https, with a host). No network call:
whether the page opens is not checked.
"""
from __future__ import annotations

import base64
import binascii
import json
import re
from datetime import date
from urllib.parse import parse_qs, urlsplit

FLIXBUS_SEARCH = "https://shop.global.flixbus.com/search"
RIDE_DATE = re.compile(r"(\d{2})\.(\d{2})\.(\d{4})")
ISO_DAY = re.compile(r"(\d{4})-(\d{2})-(\d{2})")
OMIO_HOST = re.compile(r"(?:www\.)?omio\.(?:[a-z]{2,3}|co\.uk|com\.[a-z]{2})")  # omio.com, www.omio.de, omio.co.uk
OMIO_WIDGET = re.compile(r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}")
TOKEN_PART = re.compile(r"[A-Za-z0-9_-]+")
SIGNATURE_LENGTH = 43  # an HS256 signature, base64url without padding


class Unusable(ValueError):
    """A tracking link that would not open the seller's page; the message says what to record instead."""


def kept(url: str, *, day: str | None = None) -> str:
    """The address a fare record keeps for `url`: the seller's page inside a whole Awin link, the link itself when it
    is not a tracking link or its target is whole, or `Unusable` when a link was cut, garbled or made up. `day`
    (YYYY-MM-DD, the fare's `date`) only fills in the address the refusal suggests."""
    parts = urlsplit(url)
    host = _host(parts)
    if parts.scheme not in ("http", "https"):
        return url
    if host in ("www.awin1.com", "awin1.com") and parts.path == "/cread.php":
        return _awin(parse_qs(parts.query), day) or url
    if host == "omio.sjv.io":
        if not _omio_whole((parse_qs(parts.query).get("u") or [""])[0]):
            raise Unusable(_OMIO_REFUSED)
    elif OMIO_HOST.fullmatch(host) and parts.path.startswith("/links/") and not _omio_whole(url):
        raise Unusable(_OMIO_REFUSED)
    return url


def _host(parts) -> str:
    return (parts.hostname or "").rstrip(".").lower()


def _awin(query: dict, day: str | None) -> str | None:
    """The FlixBus page inside an Awin link, None for a target of another site or form (the link is kept as given)."""
    target = (query.get("ued") or [""])[0]
    if not target:
        raise Unusable("is an Awin tracking link without its target (ued); it was cut when copied. Copy the fare "
                       "tool's bookingUrl whole, or record the seller's own page, or the prefilled page of "
                       "query(kind=\"links\") for this leg")
    parts = urlsplit(target)
    host = _host(parts)
    try:
        port = parts.port
    except ValueError:
        return None
    if (parts.scheme != "https" or parts.username is not None or port not in (None, 443) or parts.path != "/search"
            or not (host == "flixbus.com" or host.endswith(".flixbus.com"))):
        return None
    fields = {name: (values[0] if values else "") for name, values in parse_qs(parts.query).items()}
    missing = [name for name in ("departureCity", "arrivalCity") if not fields.get(name)]
    if not _ride_date(fields.get("rideDate", "")):
        missing.append("rideDate (DD.MM.YYYY)")
    if missing:
        raise Unusable(f"is an Awin tracking link whose FlixBus page (ued) lacks {', '.join(missing)}; it was cut when "
                       f"copied. Record the FlixBus page itself: {_flixbus_page(fields, day)}, or copy the fare "
                       "tool's bookingUrl whole, or the prefilled page of query(kind=\"links\") for this leg")
    return target


def _calendar_day(year: str, month: str, day: str) -> bool:
    try:
        date(int(year), int(month), int(day))
    except ValueError:
        return False
    return True


def _ride_date(text: str) -> bool:
    match = RIDE_DATE.fullmatch(text)
    return bool(match) and _calendar_day(match[3], match[2], match[1])


def _flixbus_page(fields: dict, day: str | None) -> str:
    match = ISO_DAY.fullmatch(day or "")
    ride = f"{match[3]}.{match[2]}.{match[1]}" if match and _calendar_day(*match.groups()) else "<DD.MM.YYYY>"
    return (f"{FLIXBUS_SEARCH}?departureCity={fields.get('departureCity') or '<id>'}"
            f"&arrivalCity={fields.get('arrivalCity') or '<id>'}&rideDate={ride}")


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


_OMIO_REFUSED = ("is an Omio link whose token is cut, garbled or not one the fare tool gave (a whole one has three "
                 "parts and names the date and both stations). Copy the fare tool's bookingUrl whole, or record the "
                 "operator's own page, or the prefilled Omio page of query(kind=\"links\") for this leg")
