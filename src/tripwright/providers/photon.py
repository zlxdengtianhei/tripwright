"""Place search on komoot's public Photon server (photon.komoot.io), at most one request a second."""
from __future__ import annotations

import re
from datetime import timedelta

from .base import Place
from .common import HTTPProvider, budgeted, validate_limit, validate_place

ATTRIBUTION = "Geocoding: Photon by komoot, © OpenStreetMap contributors (https://www.openstreetmap.org/copyright), ODbL."
SHORT = 3  # letters: Photon completes words, so "BER" alone would be Berlin
_REGIONS = {"city", "town", "county", "state", "region", "country"}
# What is called after the place somebody means, and often listed before it.
_NAMED_AFTER = {"artwork", "taxi", "parking", "bus_stop", "stop", "platform", "motorway_junction"}


class PhotonProvider(HTTPProvider):
    def __init__(self, base_url="https://photon.komoot.io", **kwargs):
        kwargs["min_interval"] = max(1.0, kwargs.get("min_interval", 1.0))
        kwargs["concurrency"] = 1
        kwargs.setdefault("hourly_budget", 3600)
        super().__init__("photon", base_url, attribution=ATTRIBUTION, **kwargs)

    @budgeted
    async def search(self, text: str, *, within: tuple[float, float, float, float], limit=5):
        """``within``: west, south, east, north. Photon matches names in the language of the place, so a word that means
        a city here can mean a hamlet there; only what lies in this frame counts."""
        validate_limit(limit)
        params = {"q": text, "limit": limit, "bbox": ",".join(f"{edge:.3f}" for edge in within)}

        async def fetch():
            found, last = [], []
            for feature in (await self.get_json("api/", params))["features"]:
                (lon, lat), about = feature["geometry"]["coordinates"], feature["properties"]
                name, kind = str(about.get("name") or ""), about.get("osm_value")
                if about.get("osm_key") == "place" and kind in _REGIONS and name.casefold() != text.casefold():
                    continue
                if len(text) <= SHORT and text.casefold() not in re.findall(r"\w+", name.casefold()):
                    continue
                named = ", ".join(str(about[key]) for key in ("name", "street", "district", "city") if about.get(key))
                place = Place(named, float(lat), float(lon), country=about.get("countrycode"))
                validate_place(place)
                (last if kind in _NAMED_AFTER else found).append(place)
            return found + last

        return await self.cached("search", params, fetch, ttl=timedelta(days=7), retention=timedelta(days=30))
