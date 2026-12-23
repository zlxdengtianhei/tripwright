"""The time zone of a new trip, from the places it goes to."""
from __future__ import annotations

import logging
from concurrent.futures import TimeoutError as FutureTimeout

from tripwright.providers.transitous import coords_timezone
from tripwright.service import Tripwright

log = logging.getLogger("tripwright.place_time")
UNKNOWN = "UTC"  # honest for a trip without a known place; the page says so, and the first plan that names one can set it
PATIENCE_S = 6.0


def time_zone_of(service: Tripwright, places: list[str]) -> str:
    """The zone of the first place the geocoder knows. A slow or unreachable geocoder does not stop the trip from being made."""
    for place in places[:3]:
        try:
            found = service.jobs.submit(service.query_router.geocode.search(place, limit=1)).result(timeout=PATIENCE_S)
        except (Exception, FutureTimeout) as error:
            log.warning("no time zone for a new trip: %s", type(error).__name__)
            return UNKNOWN
        for hit in found.value or []:
            if zone := hit.tz or coords_timezone(hit.lat, hit.lon):
                return zone
    return UNKNOWN
