"""The time zone of a new trip, from the places it goes to."""
from __future__ import annotations

import logging
import re
from concurrent.futures import TimeoutError as FutureTimeout

from tripwright.providers.transitous import coords_timezone
from tripwright.service import Tripwright
from tripwright.site.privacy import REDACTED_BLOCKS, Policy, scan_text

log = logging.getLogger("tripwright.place_time")
UNKNOWN = "UTC"  # honest for a trip without a known place; the page says so, and the first plan that names one can set it
PATIENCE_S = 6.0
LONGEST_QUERY = 80  # characters of one place name or city sent to a map service
_SENTENCE_MARK = re.compile(r"[。！？!?；;\n]|(?<=\w)\.(?:\s|$)")
PLACE_ABBREVIATIONS = ("St", "Ste", "Mt", "Ft", "Dr", "Str", "Pl", "Sq", "Av", "Ave", "Rd", "Blvd", "Mr", "Mrs", "Ms", "No")
_ABBREVIATION = re.compile(r"\b(?:" + "|".join(PLACE_ABBREVIATIONS) + r")\.", re.I)
_MANY_WORDS = 10  # a place name may be long; a sentence is not sent to the map
_MAP_BLOCKS = (*REDACTED_BLOCKS, "web address", "secret in loose words")


def query_allowed(name: str, city: str) -> bool:
    """Whether a place or city may leave for a map service. Anything that looks private (a door code, phone, email,
    web address, booking or order number), is longer than a name or reads like a sentence is not sent."""
    cleaned = [" ".join(text.split()) for text in (name, city)]
    for clean in cleaned:
        without_abbreviations = _ABBREVIATION.sub(lambda match: match.group(0).replace(".", ""), clean)
        if len(clean) > LONGEST_QUERY or _SENTENCE_MARK.search(without_abbreviations) or len(clean.split()) > _MANY_WORDS:
            return False
    return not scan_text("\n".join(cleaned), Policy(blocks=_MAP_BLOCKS))


def time_zone_of(service: Tripwright, places: list[str]) -> str:
    """The zone of the first place the geocoder knows. A slow or unreachable geocoder does not stop the trip from being made."""
    for place in places[:3]:
        if not query_allowed(place, ""):
            continue
        try:
            found = service.jobs.submit(service.query_router.geocode.search(place, limit=1)).result(timeout=PATIENCE_S)
        except (Exception, FutureTimeout) as error:
            log.warning("no time zone for a new trip: %s", type(error).__name__)
            return UNKNOWN
        for hit in found.value or []:
            if zone := hit.tz or coords_timezone(hit.lat, hit.lon):
                return zone
    return UNKNOWN
