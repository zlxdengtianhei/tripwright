"""Where places are: what is asked of the two map services, in which order, and which of their answers count."""
from __future__ import annotations

import asyncio
import time
from concurrent.futures import ThreadPoolExecutor

import httpx
import pytest

from tripwright.platform.planner import places
from tripwright.platform.planner.places import PlaceBook, PlaceFinder
from tripwright.providers.nominatim import NominatimProvider
from tripwright.providers.photon import PhotonProvider

BERLIN = (52.517, 13.395)


def feature(name: str, lat: float, lon: float, key: str = "tourism", value: str = "museum", **more) -> dict:
    return {"geometry": {"coordinates": [lon, lat]}, "properties": {"name": name, "osm_key": key, "osm_value": value, **more}}


class Services:
    """Both map services. ``photon`` and ``nominatim`` hold their answers by the words that are asked for."""

    def __init__(self) -> None:
        self.photon: dict[str, list[dict]] = {}
        self.nominatim: dict[str, list[tuple[float, float]]] = {"Berlin": [BERLIN]}
        self.asked: list[tuple[str, str]] = []
        self.at: list[float] = []
        self.requests: list[httpx.Request] = []
        self.down: set[str] = set()

    def __call__(self, request: httpx.Request) -> httpx.Response:
        service, text = "photon" if "photon" in request.url.host else "nominatim", request.url.params["q"].casefold()
        self.asked.append((service, text))
        self.at.append(time.monotonic())
        self.requests.append(request)
        if service in self.down:
            return httpx.Response(503)
        if service == "photon":
            return httpx.Response(200, json={"type": "FeatureCollection", "features": self.answers(self.photon, text)})
        return httpx.Response(200, json=[{"display_name": text, "lat": str(lat), "lon": str(lon), "address": {"country_code": "de"}, "place_id": 1, "osm_type": "node",
                                          "osm_id": 1, "importance": 0.5, "category": "tourism", "type": "museum"}
                                         for lat, lon in self.answers(self.nominatim, text)])

    @staticmethod
    def answers(known: dict[str, list], text: str) -> list:
        return next((answer for name, answer in known.items() if name.casefold() == text), [])


@pytest.fixture
def services():
    return Services()


@pytest.fixture
def look(services, tmp_path):
    """Look places up as the site does, each provider with its own pace; what the book says afterwards."""
    book = PlaceBook(tmp_path)
    pool = ThreadPoolExecutor(1)

    def look(*names: tuple[str, str], seconds: float = 8) -> list:
        async def until_known() -> None:
            client = httpx.AsyncClient(transport=httpx.MockTransport(services))
            finder = PlaceFinder(book, lambda request: asyncio.run_coroutine_threadsafe(request, loop),
                                 NominatimProvider(client=client, min_interval=0), PhotonProvider(client=client))
            loop, stopping = asyncio.get_running_loop(), asyncio.Event()
            work = asyncio.create_task(finder.run(stopping))
            try:
                async with asyncio.timeout(seconds):
                    while book.waiting(list(names)):
                        await asyncio.sleep(0.02)
            finally:
                stopping.set()
                await work
                await client.aclose()

        book.want(list(names))
        asyncio.run(until_known())
        return [book.look(*name) for name in names]

    yield look
    pool.shutdown()
    book.close()


def test_a_place_is_asked_for_near_its_city_and_only_once(look, services, tmp_path):
    services.photon["Naturkundemuseum"] = [feature("Museum für Naturkunde", 52.530, 13.379)]
    assert look(("Naturkundemuseum", "Berlin"))[0].at == (52.530, 13.379)
    assert services.asked == [("nominatim", "berlin"), ("photon", "naturkundemuseum")]
    west, south, east, north = map(float, services.requests[1].url.params["bbox"].split(","))
    assert west < 13.395 < east and south < 52.517 < north and north - south < 1
    assert "tripwright" in services.requests[1].headers["User-Agent"] and services.at[1] - services.at[0] >= 0.99
    assert look(("naturkundemuseum", "berlin"))[0].at == (52.530, 13.379) and len(services.asked) == 2


def test_what_is_called_after_a_place_does_not_stand_for_it(look, services):
    services.photon["Reichstag"] = [feature("Reichstag", 52.468, 13.528, value="artwork"), feature("Reichstag", 52.518, 13.373, "amenity", "taxi"),
                                    feature("Reichstagsgebäude", 52.519, 13.376, "building", "government")]
    services.photon["Buddy Bear"] = [feature("Buddy Bear", 52.500, 13.330, value="artwork")]
    assert [spot.at for spot in look(("Reichstag", "Berlin"), ("Buddy Bear", "Berlin"))] == [(52.519, 13.376), (52.500, 13.330)]


def test_a_short_code_is_never_taken_for_the_city_it_begins_like(look, services):
    services.photon["BER"] = [feature("Berlin", *BERLIN, "place", "city"), feature("Berliner Mauer", 52.534, 13.389)]
    services.nominatim["BER, Berlin"] = [(52.502, 13.301)]  # a travel agency
    services.photon["MAK"] = [feature("MAK – Museum für angewandte Kunst", 52.51, 13.38)]
    airport, museum = look(("BER", "Berlin"), ("MAK", "Berlin"))
    assert (airport.state, airport.at, museum.at) == ("unknown", None, (52.51, 13.38)) and ("nominatim", "ber, berlin") not in services.asked


def test_a_place_in_another_town_does_not_count_and_the_second_service_is_asked(look, services):
    services.photon["Sunshine"] = [feature("Sunshine", 51.050, 13.740)]
    services.nominatim["Sunshine, Berlin"] = [(48.2, 16.4), (52.499, 13.443)]
    assert look(("Sunshine", "Berlin"))[0].at == (52.499, 13.443)


def test_a_service_that_is_down_is_left_alone_and_asked_again_later(look, services, monkeypatch):
    monkeypatch.setattr(places, "PAUSE_S", 0.2)
    services.photon["Kitchen"] = [feature("Kitchen", 52.51, 13.40, "amenity", "restaurant")]
    look(("", "Berlin"))
    services.down = {"photon", "nominatim"}
    with pytest.raises(TimeoutError):
        look(("Kitchen", "Berlin"), seconds=4)
    assert len(services.asked) < 8
    services.down = set()
    assert look(("Kitchen", "Berlin"))[0].at == (52.51, 13.40)
