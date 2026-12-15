"""The booking link a recorded fare keeps, when the host copies a fare tool's tracking link (2026-12-15).

Virail's `bookingUrl` is mostly a tracking link around the seller's page: an Awin link (`www.awin1.com/cread.php`)
whose `ued` holds a FlixBus search page, or an Impact link (`omio.sjv.io`) whose `u` holds an Omio link with a signed
token. They run to about 600 characters. In a replay of 21 ground fares recorded from Virail, 9 links did not work:
hosts cut the Awin link short or dropped its parameters, copied the Omio token wrong, or wrote an Omio link Virail
never gave. Hosts that took the FlixBus page out of `ued` themselves recorded a working link each time.

So a fare's `url` is read here before it is stored:
- an Awin link whose target is a FlixBus search page with both cities and a full date is stored as that page;
- an Awin link with no target, or a FlixBus target missing a city or the date, is refused with what to record instead;
- an Omio link (`omio.sjv.io` with `u`, or `www.omio.*/links/…`) is kept as given when its token is whole (three
  parts, the date and both stations in it) and refused otherwise; the token's signature cannot be checked here;
- any other address is kept as given. Kombo, Tictactrip and Deutsche Bahn partner links are short opaque codes with
  nothing to read; an Awin target that is not FlixBus is a format not seen yet.
No network call: whether the page opens is not checked.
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
TOKEN_PART = re.compile(r"[A-Za-z0-9_-]+")
SIGNATURE_LENGTH = 43  # an HS256 signature, base64url without padding


class Unusable(ValueError):
    """A tracking link that would not open the seller's page; the message says what to record instead."""


def kept(url: str, *, day: str | None = None) -> str:
    """The address a fare record keeps for `url`: the seller's page inside a whole Awin link, the link itself when it
    is not a tracking link or its target is whole, or `Unusable` when a link was cut or garbled. `day` (YYYY-MM-DD,
    the fare's `date`) only fills in the address the refusal suggests."""
    parts = urlsplit(url)
    host = (parts.hostname or "").lower()
    if host in ("www.awin1.com", "awin1.com") and parts.path == "/cread.php":
        return _awin(parse_qs(parts.query), day) or url
    if host == "omio.sjv.io":
        target = (parse_qs(parts.query).get("u") or [""])[0]
        if not _omio_whole(target):
            raise Unusable(_OMIO_REFUSED)
        return url
    if re.fullmatch(r"(www\.)?omio\.[a-z.]+", host) and parts.path.startswith("/links/"):
        if not _omio_whole(url):
            raise Unusable(_OMIO_REFUSED)
    return url


def _awin(query: dict, day: str | None) -> str | None:
    """The FlixBus page inside an Awin link, None for a target format not seen yet (the link is kept as given)."""
    target = (query.get("ued") or [""])[0]
    if not target:
        raise Unusable("is an Awin tracking link without its target (ued); it was cut when copied. Copy the fare "
                       "tool's bookingUrl whole, or record the seller's own page, or the prefilled page of "
                       "query(kind=\"links\") for this leg")
    parts = urlsplit(target)
    host = (parts.hostname or "").lower()
    if not (host == "flixbus.com" or host.endswith(".flixbus.com")) or parts.path != "/search":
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


def _ride_date(text: str) -> bool:
    match = RIDE_DATE.fullmatch(text)
    if not match:
        return False
    try:
        date(int(match[3]), int(match[2]), int(match[1]))
    except ValueError:
        return False
    return True


def _flixbus_page(fields: dict, day: str | None) -> str:
    ride = f"{day[8:10]}.{day[5:7]}.{day[:4]}" if day and re.fullmatch(r"\d{4}-\d{2}-\d{2}", day) else "<DD.MM.YYYY>"
    return (f"{FLIXBUS_SEARCH}?departureCity={fields.get('departureCity') or '<id>'}"
            f"&arrivalCity={fields.get('arrivalCity') or '<id>'}&rideDate={ride}")


def _omio_whole(link: str) -> bool:
    """An Omio link with a whole token: three base64url parts, a JSON payload naming the departure date and both
    stations, and a full-length signature. A token copied wrong in the middle can still pass."""
    parts = urlsplit(link)
    host = (parts.hostname or "").lower()
    if not re.fullmatch(r"(www\.)?omio\.[a-z.]+", host) or not parts.path.startswith("/links/"):
        return False
    pieces = parts.path[len("/links/"):].split(".")
    if len(pieces) != 3 or not all(TOKEN_PART.fullmatch(piece) for piece in pieces) or len(pieces[2]) != SIGNATURE_LENGTH:
        return False
    try:
        payload = json.loads(base64.urlsafe_b64decode(pieces[1] + "=" * (-len(pieces[1]) % 4)))
    except (binascii.Error, ValueError):
        return False
    return (isinstance(payload, dict) and bool(re.fullmatch(r"\d{4}-\d{2}-\d{2}", str(payload.get("departureDate", ""))))
            and payload.get("departurePosition") is not None and payload.get("arrivalPosition") is not None)


_OMIO_REFUSED = ("is an Omio link whose token is cut, garbled or not one the fare tool gave (a whole one has three "
                 "parts and names the date and both stations). Copy the fare tool's bookingUrl whole, or record the "
                 "operator's own page, or the prefilled Omio page of query(kind=\"links\") for this leg")
