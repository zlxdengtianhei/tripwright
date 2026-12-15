"""Transit naive-when timezone inference, country-aware stop disambiguation, and fare `place` unmatched fallback.

All test itineraries are fictional 2027 journeys; no network calls are made (in-process fake MOTIS upstreams).
"""
from __future__ import annotations

import asyncio
import sys
from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo

import httpx
import pytest

from tripwright.providers.transitous import TransitousProvider, coords_timezone
from tripwright.query import QueryRouter
from tripwright.service import Tripwright
from tripwright.storage import Store


def _stop_hit(
    name: str,
    stop_id: str,
    lat: float,
    lon: float,
    *,
    country: str | None = None,
    tz: str | None = None,
    modes: list[str] | None = None,
    areas: list[tuple[float, str]] | None = None,
) -> dict:
    item = {
        "type": "STOP",
        "name": name,
        "id": stop_id,
        "lat": lat,
        "lon": lon,
        "modes": modes if modes is not None else [],
        "areas": [{"adminLevel": level, "name": label} for level, label in (areas or [])],
    }
    if country is not None:
        item["country"] = country
    if tz is not None:
        item["tz"] = tz
    return item


class ScriptedMotis:
    """In-process MOTIS upstream: serves scripted geocode hits per query text and scripted itineraries per plan."""

    def __init__(
        self,
        geocodes: dict[str, list[dict]],
        *,
        itineraries_for=None,
    ):
        self.geocodes = geocodes
        self.itineraries_for = itineraries_for
        self.requests: list[httpx.Request] = []

    def plan_requests(self) -> list[httpx.Request]:
        return [req for req in self.requests if req.url.path.endswith("/plan")]

    async def handle(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        if request.url.path.endswith("geocode"):
            text = request.url.params["text"]
            return httpx.Response(200, json=self.geocodes.get(text, []))
        params = request.url.params
        from_place = params["fromPlace"]
        to_place = params["toPlace"]
        when = datetime.fromisoformat(params["time"])
        by_id = {hit["id"]: hit for hits in self.geocodes.values() for hit in hits}

        def end_obj(place: str, fallback: str) -> dict:
            if place in by_id:
                hit = by_id[place]
                return {"name": hit["name"], "stopId": place, "lat": hit["lat"], "lon": hit["lon"]}
            if "," in place:
                lat, lon = (float(p) for p in place.split(","))
                return {"name": fallback, "lat": lat, "lon": lon}
            return {"name": place, "stopId": place}

        from_obj = end_obj(from_place, "START")
        to_obj = end_obj(to_place, "END")
        if self.itineraries_for is not None:
            itineraries = self.itineraries_for(from_place, to_place, when, from_obj, to_obj)
        else:
            start_utc = (when + timedelta(minutes=15)).astimezone(timezone.utc)
            end_utc = start_utc + timedelta(hours=2, minutes=15)
            start_s = start_utc.strftime("%Y-%m-%dT%H:%M:%SZ")
            end_s = end_utc.strftime("%Y-%m-%dT%H:%M:%SZ")
            itineraries = [{
                "startTime": start_s,
                "endTime": end_s,
                "duration": 8100,
                "legs": [{
                    "mode": "LONG_DISTANCE",
                    "displayName": "EC 105",
                    "from": from_obj,
                    "to": to_obj,
                    "startTime": start_s,
                    "endTime": end_s,
                    "duration": 8100,
                    "realTime": False,
                }],
            }]
        return httpx.Response(200, json={
            "from": from_obj,
            "to": to_obj,
            "direct": [],
            "itineraries": itineraries,
        })


@pytest.fixture
def make_service(tmp_path):
    created: list[tuple[Tripwright, Store, httpx.AsyncClient | None]] = []

    def build(upstream: ScriptedMotis | None = None, *, language: str = "zh") -> Tripwright:
        store = Store(tmp_path / f"tw-{len(created)}.sqlite3")
        client = None
        if upstream is not None:
            client = httpx.AsyncClient(transport=httpx.MockTransport(upstream.handle))
            provider = TransitousProvider(
                client=client,
                min_interval=0,
                clock=lambda: datetime(2027, 3, 1, 10, 0, tzinfo=timezone.utc),
            )
            router = QueryRouter(store, transit=provider, mode="live")
        else:
            router = QueryRouter(store, mode="synthetic")
        service = Tripwright(store, query_router=router)
        created.append((service, store, client))
        service.turn("local", "查一下交通。" if language == "zh" else "Check transit options.", "seed")
        return service

    yield build
    for service, store, client in created:
        service.jobs.stop()
        store.close()
        if client is not None:
            asyncio.run(client.aclose())


def _query(service: Tripwright, kind: str, **arguments):
    return asyncio.run(service.query("local", kind, arguments))


# --- 1. Transit timezone inference ----------------------------------------------------------------------------------


def test_transit_naive_when_and_until_use_origin_stop_tz_and_say_so(make_service):
    upstream = ScriptedMotis({
        "Kraków Główny": [
            _stop_hit(
                "Kraków Główny", "pl-Polish-Trains_80416", 50.069, 19.948,
                country="PL", tz="Europe/Warsaw", modes=["HIGHSPEED_RAIL", "LONG_DISTANCE"],
                areas=[(4, "województwo małopolskie"), (6, "Kraków")],
            ),
        ],
        "Praha hlavní nádraží": [
            _stop_hit(
                "Praha, hlavni nadrazi", "cz-CZPTT_czptt:stop:CZ:57076", 50.083, 14.436,
                country="CZ", tz="Europe/Prague", modes=["LONG_DISTANCE", "NIGHT_RAIL"],
                areas=[(4, "Praha")],
            ),
        ],
    })
    service = make_service(upstream, language="zh")
    args = {
        "origin": "Kraków Główny",
        "destination": "Praha hlavní nádraží",
        "when": "2027-03-18T18:00",
        "until": "2027-03-19T00:00",
    }
    res = _query(service, "transit", **args)
    assert res["status"] == "sourced"
    assert res["timezone"] == "Europe/Warsaw"
    assert res["timezone_assumed"]["timezone"] == "Europe/Warsaw"
    assert res["timezone_assumed"]["source"] == "origin_stop"
    assert "destination_timezone" not in res["timezone_assumed"]  # both Warsaw and Prague are +01:00 in March
    assert "Kraków Główny" in res["timezone_assumed"]["text"]
    assert "Europe/Warsaw" in res["timezone_assumed"]["text"]
    assert res["sentences"][0] == res["timezone_assumed"]["text"]
    assert res["window"]["from"].startswith("2027-03-18T18:00:00+01:00")
    assert res["window"]["until"].startswith("2027-03-19T00:00:00+01:00")
    # Input dict not mutated
    assert args["when"] == "2027-03-18T18:00" and args["until"] == "2027-03-19T00:00"
    # Upstream received the localized instant
    sent_time = upstream.plan_requests()[0].url.params["time"]
    assert sent_time == "2027-03-18T18:00:00+01:00"


def test_transit_naive_when_falls_back_to_coords_lookup_when_stop_omits_tz(make_service):
    upstream = ScriptedMotis({
        "Kraków Główny": [
            _stop_hit(
                "Kraków Główny", "pl-Polish-Trains_80416", 50.069, 19.948,
                country="PL", tz=None, modes=["LONG_DISTANCE"], areas=[(6, "Kraków")],
            ),
        ],
        "Praha hlavní nádraží": [
            _stop_hit(
                "Praha, hlavni nadrazi", "cz-CZPTT_czptt:stop:CZ:57076", 50.083, 14.436,
                country="CZ", tz=None, modes=["LONG_DISTANCE"], areas=[(4, "Praha")],
            ),
        ],
    })
    service = make_service(upstream, language="en")
    res = _query(service, "transit", origin="Kraków Główny", destination="Praha hlavní nádraží", when="2027-03-18T18:00")
    assert res["status"] == "sourced"
    assert res["timezone"] == "Europe/Warsaw"
    assert res["timezone_assumed"]["source"] == "origin_coords"
    assert "origin's local time" in res["sentences"][0] and "Europe/Warsaw" in res["sentences"][0]

    # Coordinate origin directly (no geocode) also resolves via coords lookup
    coord_res = _query(service, "transit", origin="50.069,19.948", destination="50.083,14.436", when="2027-03-18T18:00")
    assert coord_res["status"] == "sourced"
    assert coord_res["timezone"] == "Europe/Warsaw"
    assert coord_res["timezone_assumed"]["source"] == "origin_coords"


def test_transit_explicit_offset_and_explicit_timezone_unchanged(make_service):
    upstream = ScriptedMotis({
        "Kraków Główny": [
            _stop_hit(
                "Kraków Główny", "pl-Polish-Trains_80416", 50.069, 19.948,
                country="PL", tz="Europe/Warsaw", modes=["LONG_DISTANCE"], areas=[(6, "Kraków")],
            ),
        ],
        "Praha hlavní nádraží": [
            _stop_hit(
                "Praha, hlavni nadrazi", "cz-CZPTT_czptt:stop:CZ:57076", 50.083, 14.436,
                country="CZ", tz="Europe/Prague", modes=["LONG_DISTANCE"], areas=[(4, "Praha")],
            ),
        ],
    })
    service = make_service(upstream, language="zh")
    with_offset = _query(
        service, "transit",
        origin="Kraków Główny", destination="Praha hlavní nádraží", when="2027-03-18T18:00+01:00",
    )
    assert with_offset["status"] == "sourced"
    assert "timezone_assumed" not in with_offset
    assert not any("未提供时区" in s for s in with_offset["sentences"])

    with_tz = _query(
        service, "transit",
        origin="Kraków Główny", destination="Praha hlavní nádraží",
        when="2027-03-18T18:00", timezone="Europe/Vienna",
    )
    assert with_tz["status"] == "sourced"
    assert with_tz["timezone"] == "Europe/Vienna"
    assert "timezone_assumed" not in with_tz
    assert not any("未提供时区" in s for s in with_tz["sentences"])


def test_transit_cross_timezone_endpoints_use_origin_tz_and_note_destination_tz(make_service):
    upstream = ScriptedMotis({
        "London St Pancras": [
            _stop_hit(
                "London St. Pancras Int.", "fr-eurostar_st_pancras", 51.531, -0.126,
                country="GB", tz="Europe/London", modes=["HIGHSPEED_RAIL"], areas=[(5, "Greater London")],
            ),
        ],
        "Paris Gare du Nord": [
            _stop_hit(
                "Paris Gare du Nord", "fr-eurostar_paris_nord", 48.881, 2.355,
                country="FR", tz="Europe/Paris", modes=["HIGHSPEED_RAIL"], areas=[(6, "Paris")],
            ),
        ],
    })
    service_zh = make_service(upstream, language="zh")
    res_zh = _query(
        service_zh, "transit",
        origin="London St Pancras", destination="Paris Gare du Nord", when="2027-03-18T09:00",
    )
    assert res_zh["status"] == "sourced"
    assert res_zh["timezone"] == "Europe/London"
    assert res_zh["timezone_assumed"]["timezone"] == "Europe/London"
    assert res_zh["timezone_assumed"]["destination_timezone"] == "Europe/Paris"
    assert "Europe/London" in res_zh["sentences"][0] and "Europe/Paris" in res_zh["sentences"][0]
    assert upstream.plan_requests()[0].url.params["time"] == "2027-03-18T09:00:00+00:00"

    service_en = make_service(upstream, language="en")
    res_en = _query(
        service_en, "transit",
        origin="London St Pancras", destination="Paris Gare du Nord", when="2027-03-18T09:00",
    )
    assert res_en["timezone"] == "Europe/London"
    assert "Europe/London" in res_en["sentences"][0] and "Europe/Paris" in res_en["sentences"][0]

    # Non-UTC origin offset (+01:00) vs destination (+02:00) reports true origin offset, not +00:00
    east_upstream = ScriptedMotis({
        "Warszawa Centralna": [
            _stop_hit(
                "Warszawa Centralna", "pl-Polish-Trains_5100065", 52.229, 21.003,
                country="PL", tz="Europe/Warsaw", modes=["LONG_DISTANCE"], areas=[(6, "Warszawa")],
            ),
        ],
        "Vilnius": [
            _stop_hit(
                "Vilnius", "lt-ltg_vilnius", 54.670, 25.284,
                country="LT", tz="Europe/Vilnius", modes=["LONG_DISTANCE"], areas=[(6, "Vilnius")],
            ),
        ],
    })
    east_svc = make_service(east_upstream, language="zh")
    east_res = _query(east_svc, "transit", origin="Warszawa Centralna", destination="Vilnius", when="2027-03-18T08:00")
    assert east_res["timezone"] == "Europe/Warsaw"
    assert east_res["timezone_assumed"]["destination_timezone"] == "Europe/Vilnius"
    assert "+01:00" in east_res["timezone_assumed"]["text"] and "+02:00" in east_res["timezone_assumed"]["text"]
    assert "+00:00" not in east_res["timezone_assumed"]["text"]


def test_transit_naive_when_refuses_with_offset_example_when_origin_tz_unknown(make_service):
    upstream = ScriptedMotis({})
    service = make_service(upstream, language="zh")
    # 1) Raw stop ID has no coordinates and no upstream tz
    with pytest.raises(ValueError) as exc_stop:
        _query(service, "transit", origin="pl-Polish-Trains_80416", destination="cz-CZPTT_57076", when="2027-03-18T18:00")
    msg = str(exc_stop.value)
    assert "timezone offset" in msg and "2027-03-18T18:00+01:00" in msg and "arguments.timezone" in msg

    # 2) Open-ocean coordinates return no land timezone
    assert coords_timezone(0.0, 0.0) is None
    with pytest.raises(ValueError, match=r"2027-03-18T18:00\+01:00.*arguments\.timezone"):
        _query(service, "transit", origin="0.0,0.0", destination="50.083,14.436", when="2027-03-18T18:00")

    # 3) Synthetic demo provider with a bare name (no coordinates, no resolve_pair)
    demo = make_service(None, language="zh")
    with pytest.raises(ValueError, match=r"2027-03-18T18:00\+01:00.*arguments\.timezone"):
        _query(demo, "transit", origin="Example Station", destination="Other Station", when="2027-03-18T18:00")

    # 4) Nonexistent DST spring-forward local time in origin's zone refuses cleanly
    dst_upstream = ScriptedMotis({
        "Kraków Główny": [
            _stop_hit(
                "Kraków Główny", "pl-Polish-Trains_80416", 50.069, 19.948,
                country="PL", tz="Europe/Warsaw", modes=["LONG_DISTANCE"], areas=[(6, "Kraków")],
            ),
        ],
        "Praha hlavní nádraží": [
            _stop_hit(
                "Praha, hlavni nadrazi", "cz-CZPTT_czptt:stop:CZ:57076", 50.083, 14.436,
                country="CZ", tz="Europe/Prague", modes=["LONG_DISTANCE"], areas=[(4, "Praha")],
            ),
        ],
    })
    dst_svc = make_service(dst_upstream, language="zh")
    with pytest.raises(ValueError, match=r"not a unique local time in Europe/Warsaw"):
        _query(dst_svc, "transit", origin="Kraków Główny", destination="Praha hlavní nádraží", when="2027-03-28T02:30")


def test_upstream_stop_tz_disagreeing_with_coords_uses_coords_tz(make_service):
    """R2: when an upstream feed attaches a wrong `tz` to a stop whose coordinates sit in a different timezone,
    trust the coordinates rather than silently shifting departure times to the wrong zone."""
    upstream = ScriptedMotis({
        "Denver Bus Concourse": [
            _stop_hit(
                "Denver Bus Concourse", "us-feed_denver_bus", 39.753, -105.000,
                country="US", tz="America/Chicago", modes=["COACH", "BUS"],
                areas=[(4, "Colorado"), (6, "Denver")],
            ),
        ],
        "Boulder": [
            _stop_hit(
                "Boulder", "us-feed_boulder", 40.015, -105.270,
                country="US", tz="America/Denver", modes=["BUS"],
                areas=[(4, "Colorado"), (6, "Boulder")],
            ),
        ],
    })
    service = make_service(upstream, language="zh")
    res = _query(
        service, "transit",
        origin="Denver Bus Concourse", destination="Boulder", when="2027-01-18T09:00",
    )
    assert res["status"] == "sourced"
    assert res["timezone"] == "America/Denver"
    assert res["timezone_assumed"]["timezone"] == "America/Denver"
    assert res["timezone_assumed"]["source"] == "origin_coords"
    assert "destination_timezone" not in res["timezone_assumed"]
    assert upstream.plan_requests()[0].url.params["time"] == "2027-01-18T09:00:00-07:00"


def test_missing_tzfpy_reports_unknown_timezone_with_offset_example_not_server_error(make_service, monkeypatch):
    """When tzfpy is missing or fails to import, coords_timezone degrades to None and naive coordinate queries
    raise the normal invalid-arguments timezone error (with offset example), never ModuleNotFoundError."""
    from tripwright.adapters.mcp import ToolError, expose_errors

    monkeypatch.setitem(sys.modules, "tzfpy", None)
    assert coords_timezone(50.069, 19.948) is None

    upstream = ScriptedMotis({
        "Kraków Główny": [
            _stop_hit(
                "Kraków Główny", "pl-Polish-Trains_80416", 50.069, 19.948,
                country="PL", tz="Europe/Warsaw", modes=["LONG_DISTANCE"], areas=[(6, "Kraków")],
            ),
        ],
        "Praha hlavní nádraží": [
            _stop_hit(
                "Praha, hlavni nadrazi", "cz-CZPTT_czptt:stop:CZ:57076", 50.083, 14.436,
                country="CZ", tz="Europe/Prague", modes=["LONG_DISTANCE"], areas=[(4, "Praha")],
            ),
        ],
    })
    service = make_service(upstream, language="zh")
    # Raw coordinates cannot look up a zone without tzfpy -> clean ValueError with offset example
    with pytest.raises(ValueError) as exc_info:
        _query(service, "transit", origin="50.069,19.948", destination="50.083,14.436", when="2027-03-18T18:00")
    msg = str(exc_info.value)
    assert "could not determine origin's timezone" in msg
    assert "2027-03-18T18:00+01:00" in msg
    assert "arguments.timezone" in msg

    # Through the MCP error boundary, it surfaces as a normal timezone ToolError, NOT "Unexpected server error"
    wrapped = expose_errors(service.query)
    with pytest.raises(ToolError) as mcp_exc:
        asyncio.run(wrapped("local", "transit", {
            "origin": "50.069,19.948", "destination": "50.083,14.436", "when": "2027-03-18T18:00",
        }))
    mcp_msg = str(mcp_exc.value)
    assert "Unexpected server error" not in mcp_msg
    assert "ModuleNotFoundError" not in mcp_msg
    assert "2027-03-18T18:00+01:00" in mcp_msg

    # Stops that still carry an upstream tz continue to work via origin_stop fallback
    ok = _query(
        service, "transit",
        origin="Kraków Główny", destination="Praha hlavní nádraží", when="2027-03-18T18:00",
    )
    assert ok["status"] == "sourced"
    assert ok["timezone"] == "Europe/Warsaw"
    assert ok["timezone_assumed"]["source"] == "origin_stop"


# --- 2. Country-aware transit stop resolution & ambiguity reporting -------------------------------------------------


BELFAST_HITS = [
    _stop_hit(
        "Belfast", "ie-transport-for-ireland_7020IR2162", 54.595, -5.940,
        country="GB", tz="Europe/London", modes=["REGIONAL_RAIL"],
        areas=[(4, "Northern Ireland"), (7, "Belfast City District")],
    ),
    _stop_hit(
        "Belfast", "nz-can-Metro-Christchurch_12355", -43.439, 172.636,
        country="NZ", tz="Pacific/Auckland", modes=["BUS"],
        areas=[(4, "Canterbury"), (6, "Christchurch City")],
    ),
    _stop_hit(
        "Belfast", "us-or-POINT_98", 44.423, -69.026,
        country="US", tz="America/New_York", modes=[],
        areas=[(4, "Maine"), (8, "Belfast")],
    ),
    _stop_hit(
        "Belfast Road", "gb-dft-bods_2800S41033B", 53.414, -2.911,
        country="GB", tz="Europe/London", modes=["BUS"],
        areas=[(4, "England"), (5, "Liverpool City Region")],
    ),
]

MADRID_HITS = [
    _stop_hit(
        "MADRID", "es-tenerife_8177", 28.335, -16.420,
        country="ES", tz="Atlantic/Canary", modes=["BUS"],
        areas=[(4, "Canarias"), (6, "Santa Cruz de Tenerife")],
    ),
    _stop_hit(
        "Madrid", "fr-cts_MADRI_01", 48.610, 7.707,
        country="FR", tz="Europe/Paris", modes=["BUS"],
        areas=[(4, "Grand Est")],
    ),
    _stop_hit(
        "MADRID", "fr-jybus_1:MAD", 45.844, 5.962,
        country="FR", tz="Europe/Paris", modes=["BUS"],
        areas=[(4, "Auvergne-Rhône-Alpes")],
    ),
]

PARIS_HITS = [
    _stop_hit(
        "Paris , -", "br-rio_3040", -22.865, -43.248,
        country="BR", tz="America/Sao_Paulo", modes=["BUS"],
        areas=[(4, "Rio de Janeiro")],
    ),
    _stop_hit(
        "Paris-Est", "de-DELFI_000008700011", 48.877, 2.359,
        country="FR", tz="Europe/Paris", modes=["HIGHSPEED_RAIL", "REGIONAL_RAIL"],
        areas=[(4, "Île-de-France"), (6, "Paris")],
    ),
    _stop_hit(
        "Paris-Nord", "fr-eurostar_paris_nord", 48.881, 2.355,
        country="FR", tz="Europe/Paris", modes=["HIGHSPEED_RAIL", "LONG_DISTANCE", "NIGHT_RAIL"],
        areas=[(4, "Île-de-France"), (6, "Paris")],
    ),
    _stop_hit(
        "Paris", "ca-on-Sudbury_1015", 46.492, -80.989,
        country="CA", tz="America/Toronto", modes=["BUS"],
        areas=[(4, "Ontario")],
    ),
]

EDINBURGH_HITS = [
    _stop_hit(
        "Edinburgh", "gb-national-rail_910GEDINBUR", 55.952, -3.188,
        country="GB", tz="Europe/London", modes=["LONG_DISTANCE", "NIGHT_RAIL", "REGIONAL_RAIL"],
        areas=[(4, "Scotland"), (6, "City of Edinburgh")],
    ),
]

DUBLIN_CONNOLLY_HITS = [
    _stop_hit(
        "Dublin Connolly", "ie-tfi_8220IR0131", 53.351, -6.250,
        country="IE", tz="Europe/Dublin", modes=["REGIONAL_RAIL"],
        areas=[(6, "County Dublin")],
    ),
]

BARCELONA_SANTS_HITS = [
    _stop_hit(
        "Barcelona Sants", "es-Ouigo_007171801", 41.379, 2.140,
        country="ES", tz="Europe/Madrid", modes=["HIGHSPEED_RAIL", "LONG_DISTANCE"],
        areas=[(4, "Catalunya"), (6, "Barcelona")],
    ),
]

NICE_HITS = [
    _stop_hit(
        "Nice-Ville", "fr-sncf_nice_ville", 43.705, 7.262,
        country="FR", tz="Europe/Paris", modes=["HIGHSPEED_RAIL", "LONG_DISTANCE", "REGIONAL_RAIL"],
        areas=[(4, "Provence-Alpes-Côte d'Azur"), (6, "Alpes-Maritimes")],
    ),
    _stop_hit(
        "Nice", "id-Transjakarta_B08125P", -6.056, 106.688,
        country="ID", tz="Asia/Jakarta", modes=["BUS"],
        areas=[(4, "Banten")],
    ),
]

VIENNA_HITS = [
    _stop_hit(
        "Vienna", "us-dc-WMATA_K08", 38.878, -77.272,
        country="US", tz="America/New_York", modes=["SUBWAY"],
        areas=[(4, "Virginia"), (6, "Fairfax County")],
    ),
    _stop_hit(
        "Vienna Central Station", "at-Railway_Pat:49:1349", 48.185, 16.376,
        country="AT", tz="Europe/Vienna", modes=["HIGHSPEED_RAIL", "LONG_DISTANCE", "NIGHT_RAIL"],
        areas=[(4, "Wien"), (9, "Favoriten")],
    ),
]

BAD_ISCHL_HITS = [
    _stop_hit(
        "Bad Ischl Bahnhof", "at-Railway_Pat:44:46500", 47.712, 13.627,
        country="AT", tz="Europe/Vienna", modes=["LONG_DISTANCE", "REGIONAL_RAIL"],
        areas=[(4, "Oberösterreich"), (8, "Bad Ischl")],
    ),
]


def test_same_country_other_end_constrains_belfast_and_vienna(make_service):
    upstream = ScriptedMotis({
        "Belfast": BELFAST_HITS,
        "Edinburgh": EDINBURGH_HITS,
        "Vienna": VIENNA_HITS,
        "Bad Ischl": BAD_ISCHL_HITS,
    })
    service = make_service(upstream, language="zh")

    # Belfast -> Edinburgh: Edinburgh anchors GB, so Belfast resolves to GB rail instead of US us-or-POINT_98!
    res = _query(service, "transit", origin="Belfast", destination="Edinburgh", when="2027-03-18T18:00")
    assert res["status"] == "sourced" and "ambiguous" not in res
    assert res["searched"]["origin"]["stop_id"] == "ie-transport-for-ireland_7020IR2162"
    assert res["timezone"] == "Europe/London"
    assert upstream.plan_requests()[0].url.params["fromPlace"] == "ie-transport-for-ireland_7020IR2162"

    # Vienna -> Bad Ischl: Bad Ischl anchors AT, so Vienna resolves to Vienna Central Station instead of US WMATA!
    res_at = _query(service, "transit", origin="Vienna", destination="Bad Ischl", when="2027-03-18T10:00+01:00")
    assert res_at["status"] == "sourced" and "ambiguous" not in res_at
    assert res_at["searched"]["origin"]["stop_id"] == "at-Railway_Pat:49:1349"


def test_cross_country_belfast_and_madrid_tenerife_report_ambiguous_with_candidates(make_service):
    upstream = ScriptedMotis({
        "Belfast": BELFAST_HITS,
        "Dublin Connolly": DUBLIN_CONNOLLY_HITS,
        "Madrid": MADRID_HITS,
        "Barcelona Sants": BARCELONA_SANTS_HITS,
    })
    service = make_service(upstream, language="zh")

    # Belfast (GB/NZ/US, unconstrained closest name US) -> Dublin Connolly (IE): refuses before /plan with candidates
    res = _query(service, "transit", origin="Belfast", destination="Dublin Connolly", when="2027-03-18T18:00")
    assert res["status"] == "unverified"
    assert "地名没认准" in res["reason"]
    assert "Nothing found" not in res["summary"] and "没查到班次" not in res["summary"]
    assert set(res["ambiguous"]) == {"origin"}
    cands = res["ambiguous"]["origin"]["candidates"]
    assert cands[0]["stop_id"] == "ie-transport-for-ireland_7020IR2162" and cands[0]["country"] == "GB"
    assert any(c["stop_id"] == "us-or-POINT_98" and c["country"] == "US" for c in cands)
    assert upstream.plan_requests() == []  # did not waste a /plan request

    # Retry using the candidate stop_id succeeds cleanly
    retry = _query(
        service, "transit",
        origin="ie-transport-for-ireland_7020IR2162", destination="Dublin Connolly", when="2027-03-18T18:00+00:00",
    )
    assert retry["status"] == "sourced" and "ambiguous" not in retry

    # Madrid (ES Tenerife bus + FR bus) -> Barcelona Sants (ES): NOT fooled by ES Tenerife bus stop,
    # and explicitly warns that no train station appears in the candidates (R3)
    upstream.requests.clear()
    res_mad = _query(service, "transit", origin="Madrid", destination="Barcelona Sants", when="2027-03-18T18:00+01:00")
    assert res_mad["status"] == "unverified"
    assert "地名没认准" in res_mad["reason"]
    assert set(res_mad["ambiguous"]) == {"origin"}
    assert res_mad["ambiguous"]["origin"]["has_rail_candidate"] is False
    assert "候选里没有火车站" in res_mad["sentences"][0]
    assert "城市＋车站名" in res_mad["sentences"][0]
    assert "stop_id" not in res_mad["alternative"]
    assert res_mad["ambiguous"]["origin"]["candidates"][0]["country"] == "ES"
    assert "Canarias" in res_mad["ambiguous"]["origin"]["candidates"][0]["area"]
    assert upstream.plan_requests() == []

    # Belfast has a GB rail candidate, so it does NOT emit the "no train station" warning and keeps stop_id guidance
    assert res["ambiguous"]["origin"]["has_rail_candidate"] is True
    assert "候选里没有火车站" not in res["sentences"][0]
    assert "stop_id" in res["alternative"]

    # English version of no-rail candidate warning
    service_en = make_service(upstream, language="en")
    res_mad_en = _query(
        service_en, "transit",
        origin="Madrid", destination="Barcelona Sants", when="2027-03-18T18:00+01:00",
    )
    assert res_mad_en["status"] == "unverified"
    assert "No train station" in res_mad_en["sentences"][0]
    assert "city + station name" in res_mad_en["sentences"][0]
    assert "stop_id" not in res_mad_en["alternative"]


def test_cross_border_credible_station_not_silently_rewritten_to_origin_country(make_service):
    """R1 regression: Basel (CH) -> Freiburg has credible rail stations in both DE (ranked first) and CH;
    must never silently rewrite DE Freiburg Hauptbahnhof to CH Fribourg/Freiburg. Same for Paris (FR) -> Luxembourg (LU).
    Weak non-station picks (Newcastle IE BUS) still constrain to a single-country credible anchor (Edinburgh GB)."""
    upstream = ScriptedMotis({
        "Basel": [
            _stop_hit(
                "Basel SBB", "ch-sbb_basel", 47.547, 7.590,
                country="CH", tz="Europe/Zurich", modes=["HIGHSPEED_RAIL", "LONG_DISTANCE", "REGIONAL_RAIL"],
                areas=[(4, "Basel-Stadt"), (8, "Basel")],
            ),
        ],
        "Freiburg": [
            _stop_hit(
                "Freiburg Hauptbahnhof", "de-delfi_freiburg_hbf", 47.997, 7.841,
                country="DE", tz="Europe/Berlin", modes=["HIGHSPEED_RAIL", "LONG_DISTANCE", "REGIONAL_RAIL"],
                areas=[(4, "Baden-Württemberg"), (6, "Freiburg im Breisgau")],
            ),
            _stop_hit(
                "Fribourg/Freiburg", "ch-sbb_fribourg", 46.803, 7.151,
                country="CH", tz="Europe/Zurich", modes=["LONG_DISTANCE", "REGIONAL_RAIL"],
                areas=[(4, "Fribourg/Freiburg"), (8, "Fribourg - Freiburg")],
            ),
        ],
        "Paris": PARIS_HITS,
        "Luxembourg": [
            _stop_hit(
                "Luxembourg", "lu-cfl_luxembourg", 49.600, 6.134,
                country="LU", tz="Europe/Luxembourg", modes=["HIGHSPEED_RAIL", "LONG_DISTANCE", "REGIONAL_RAIL"],
                areas=[(6, "Luxembourg")],
            ),
            _stop_hit(
                "Luxembourg", "fr-idfm_luxembourg", 48.846, 2.340,
                country="FR", tz="Europe/Paris", modes=["REGIONAL_RAIL", "BUS"],
                areas=[(4, "Île-de-France"), (6, "Paris")],
            ),
        ],
        "Newcastle": [
            _stop_hit(
                "Newcastle", "gb-nr_newcastle", 54.968, -1.617,
                country="GB", tz="Europe/London", modes=["LONG_DISTANCE", "REGIONAL_RAIL"],
                areas=[(4, "England"), (6, "Newcastle upon Tyne")],
            ),
            _stop_hit(
                "Lw Newcastle", "ie-tfi_galway_newcastle", 53.279, -9.063,
                country="IE", tz="Europe/Dublin", modes=["BUS"],
                areas=[(4, "Connacht"), (8, "Newcastle")],
            ),
        ],
        "Edinburgh": EDINBURGH_HITS,
    })
    service = make_service(upstream, language="zh")

    # 1) Basel (CH) -> Freiburg (DE ranked first, CH ranked second): NEVER silently pick CH
    for when_arg in ("2027-03-18T09:00+01:00", "2027-03-18T09:00"):
        res_bf = _query(service, "transit", origin="Basel", destination="Freiburg", when=when_arg)
        assert not (res_bf["status"] == "sourced" and res_bf["searched"]["destination"]["stop_id"] == "ch-sbb_fribourg")
        assert res_bf["status"] == "sourced"
        assert res_bf["searched"]["destination"]["stop_id"] == "de-delfi_freiburg_hbf"
        assert res_bf["searched"]["destination"]["name"] == "Freiburg Hauptbahnhof"

    # 2) Paris (FR) -> Luxembourg (LU ranked first, FR RER B second): keeps LU
    res_pl = _query(service, "transit", origin="Paris", destination="Luxembourg", when="2027-03-18T09:00+01:00")
    assert res_pl["status"] == "sourced"
    assert res_pl["searched"]["destination"]["stop_id"] == "lu-cfl_luxembourg"

    # 3) Newcastle (IE BUS closest name vs GB rail) -> Edinburgh (GB single-country anchor): still fixes weak pick
    res_ne = _query(service, "transit", origin="Newcastle", destination="Edinburgh", when="2027-03-18T09:00+00:00")
    assert res_ne["status"] == "sourced"
    assert res_ne["searched"]["origin"]["stop_id"] == "gb-nr_newcastle"


def test_boston_south_station_to_cambridge_keeps_us_origin_and_flags_cambridge(make_service):
    """Cross-ocean regression: Boston South Station (US rail first + GB subway) -> Cambridge (GB rail + KE/FR bus)
    must NEVER rewrite origin to GB (Boston Manor); origin stays US and empty routing flags Cambridge."""
    geocodes = {
        "Boston South Station": [
            _stop_hit(
                "Boston (South Station)", "us-flixbus_boston_south", 42.352, -71.055,
                country="US", tz="America/New_York", modes=["COACH", "REGIONAL_RAIL", "SUBWAY", "BUS"],
                areas=[(4, "Massachusetts"), (6, "Suffolk County")],
            ),
            _stop_hit(
                "Boston Manor Station", "gb-dft-bods_940GZZLUBOS", 51.496, -0.325,
                country="GB", tz="Europe/London", modes=["SUBWAY", "BUS"],
                areas=[(4, "England"), (5, "Greater London")],
            ),
        ],
        "Cambridge": [
            _stop_hit(
                "Cambridge", "gb-nr_cambridge", 52.194, 0.137,
                country="GB", tz="Europe/London", modes=["LONG_DISTANCE", "REGIONAL_RAIL"],
                areas=[(4, "England"), (6, "Cambridgeshire")],
            ),
            _stop_hit(
                "Cambridge", "ke-matatus_0500CAM", -1.320, 36.790,
                country="KE", tz="Africa/Nairobi", modes=["BUS"],
                areas=[(4, "Nairobi")],
            ),
            _stop_hit(
                "Cambridge", "fr-twisto_cabr01", 49.180, -0.360,
                country="FR", tz="Europe/Paris", modes=["BUS"],
                areas=[(4, "Normandie")],
            ),
        ],
    }

    def itineraries_for(from_place, to_place, when, from_obj, to_obj):
        if from_place.startswith("us-") and to_place.startswith("gb-"):
            return []
        # If origin were wrongly rewritten to GB, upstream would return a bogus London route
        start_s = (when + timedelta(minutes=10)).astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
        end_s = (when + timedelta(minutes=70)).astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
        return [{
            "startTime": start_s, "endTime": end_s, "duration": 3600,
            "legs": [{
                "mode": "SUBWAY", "displayName": "Piccadilly",
                "from": from_obj, "to": to_obj,
                "startTime": start_s, "endTime": end_s, "duration": 3600, "realTime": False,
            }],
        }]

    upstream = ScriptedMotis(geocodes, itineraries_for=itineraries_for)
    service = make_service(upstream, language="zh")

    # Direct resolve_pair check: origin stays US, never rewritten to GB
    pair = asyncio.run(service.query_router.transit.resolve_pair("Boston South Station", "Cambridge"))
    assert pair.origin.chosen is not None
    assert pair.origin.chosen.country == "US"
    assert pair.origin.chosen.id == "us-flixbus_boston_south"
    assert pair.origin.constrained is False

    # Query with explicit US offset and with naive time (inferred as America/New_York, not Europe/London)
    for when_arg, expected_offset in (("2027-01-18T09:00-05:00", "-05:00"), ("2027-01-18T09:00", "-05:00")):
        upstream.requests.clear()
        res = _query(service, "transit", origin="Boston South Station", destination="Cambridge", when=when_arg)
        assert res["status"] == "unverified"
        assert set(res["ambiguous"]) == {"destination"}
        assert res["ambiguous"]["destination"]["said"] == "Cambridge"
        assert res["ambiguous"]["destination"]["why"] == "cross_country"
        assert "origin" not in res["ambiguous"]
        plans = upstream.plan_requests()
        assert len(plans) == 2  # tries 20 min then 60 min walk
        assert all(req.url.params["fromPlace"] == "us-flixbus_boston_south" for req in plans)
        assert all(req.url.params["time"].endswith(expected_offset) for req in plans)


def test_transoceanic_credible_stations_kept_and_reported_ambiguous_when_empty(make_service):
    """Credible stations are never silently rewritten across countries, even across oceans; when cross-ocean
    routing returns empty, ambiguous ends and their candidates are reported."""
    upstream = ScriptedMotis(
        {
            "Chicago Union Station": [
                _stop_hit(
                    "Chicago Union Station", "us-amtrak_CHI", 41.879, -87.640,
                    country="US", tz="America/Chicago", modes=["LONG_DISTANCE", "REGIONAL_RAIL"],
                    areas=[(4, "Illinois"), (6, "Cook County")],
                ),
            ],
            "Birmingham": [
                _stop_hit(
                    "Birmingham New Street", "gb-nr_bham", 52.478, -1.899,
                    country="GB", tz="Europe/London", modes=["LONG_DISTANCE", "REGIONAL_RAIL"],
                    areas=[(4, "England"), (6, "West Midlands")],
                ),
                _stop_hit(
                    "Birmingham", "us-amtrak_BHM", 33.513, -86.806,
                    country="US", tz="America/Chicago", modes=["LONG_DISTANCE"],
                    areas=[(4, "Alabama"), (6, "Jefferson County")],
                ),
                _stop_hit(
                    "Birmingham", "ca-sudbury_4595", 46.500, -80.990,
                    country="CA", tz="America/Toronto", modes=["BUS"],
                    areas=[(4, "Ontario")],
                ),
            ],
            "Cambridge": [
                _stop_hit(
                    "Cambridge", "gb-nr_cambridge", 52.194, 0.137,
                    country="GB", tz="Europe/London", modes=["LONG_DISTANCE", "REGIONAL_RAIL"],
                    areas=[(4, "England"), (6, "Cambridgeshire")],
                ),
                _stop_hit(
                    "Cambridge", "ke-matatus_0500CAM", -1.320, 36.790,
                    country="KE", tz="Africa/Nairobi", modes=["BUS"],
                    areas=[(4, "Nairobi")],
                ),
                _stop_hit(
                    "Cambridge", "fr-twisto_cabr01", 49.180, -0.360,
                    country="FR", tz="Europe/Paris", modes=["BUS"],
                    areas=[(4, "Normandie")],
                ),
            ],
            "London": [
                _stop_hit(
                    "London Bridge", "gb-nr_london_bridge", 51.505, -0.086,
                    country="GB", tz="Europe/London", modes=["REGIONAL_RAIL", "SUBURBAN"],
                    areas=[(4, "England"), (5, "Greater London")],
                ),
                _stop_hit(
                    "London", "ca-viarail_93", 42.981, -81.247,
                    country="CA", tz="America/Toronto", modes=["LONG_DISTANCE"],
                    areas=[(4, "Ontario"), (8, "London")],
                ),
                _stop_hit(
                    "London", "rs-beograd_20269", 44.810, 20.460,
                    country="RS", tz="Europe/Belgrade", modes=["BUS"],
                    areas=[(4, "Beograd")],
                ),
            ],
        },
        itineraries_for=lambda *_: [],
    )
    service = make_service(upstream, language="zh")

    # 1) Chicago Union Station (US) -> Birmingham (GB first, US Amtrak second): keeps original pick, flags destination
    res_cb = _query(
        service, "transit",
        origin="Chicago Union Station", destination="Birmingham", when="2027-03-18T09:00-06:00",
    )
    assert res_cb["status"] == "unverified"
    assert set(res_cb["ambiguous"]) == {"destination"}
    assert any(c["stop_id"] == "us-amtrak_BHM" for c in res_cb["ambiguous"]["destination"]["candidates"])

    # 2) Cambridge (GB/KE/FR) -> London (CA Via Rail vs GB London Bridge): no silent rewrite, flags both ends
    res_cl = _query(service, "transit", origin="Cambridge", destination="London", when="2027-03-18T09:00+00:00")
    assert res_cl["status"] == "unverified"
    assert set(res_cl["ambiguous"]) == {"origin", "destination"}
    assert any(c["stop_id"] == "gb-nr_london_bridge" for c in res_cl["ambiguous"]["destination"]["candidates"])


def test_weak_pick_only_constrained_when_anchor_hits_all_in_one_country(make_service):
    """A weak/non-station pick is constrained to the other end's country only when ALL upstream hits of the
    anchor belong to a single country; otherwise neither end is rewritten and both ends report ambiguous."""
    cambridge_multi = [
        _stop_hit(
            "Cambridge", "gb-nr_cambridge", 52.194, 0.137,
            country="GB", tz="Europe/London", modes=["LONG_DISTANCE", "REGIONAL_RAIL"],
            areas=[(4, "England"), (6, "Cambridgeshire")],
        ),
        _stop_hit(
            "Cambridge", "ke-matatus_0500CAM", -1.320, 36.790,
            country="KE", tz="Africa/Nairobi", modes=["BUS"],
            areas=[(4, "Nairobi")],
        ),
        _stop_hit(
            "Cambridge", "fr-twisto_cabr01", 49.180, -0.360,
            country="FR", tz="Europe/Paris", modes=["BUS"],
            areas=[(4, "Normandie")],
        ),
    ]
    newcastle_hits = [
        _stop_hit(
            "Newcastle", "gb-nr_newcastle", 54.968, -1.617,
            country="GB", tz="Europe/London", modes=["LONG_DISTANCE", "REGIONAL_RAIL"],
            areas=[(4, "England"), (6, "Newcastle upon Tyne")],
        ),
        _stop_hit(
            "Lw Newcastle", "ie-tfi_galway_newcastle", 53.279, -9.063,
            country="IE", tz="Europe/Dublin", modes=["BUS"],
            areas=[(4, "Connacht"), (8, "Newcastle")],
        ),
    ]
    london_multi = [
        _stop_hit(
            "London Bridge", "gb-nr_london_bridge", 51.505, -0.086,
            country="GB", tz="Europe/London", modes=["REGIONAL_RAIL", "SUBURBAN"],
            areas=[(4, "England"), (5, "Greater London")],
        ),
        _stop_hit(
            "London", "ca-viarail_93", 42.981, -81.247,
            country="CA", tz="America/Toronto", modes=["LONG_DISTANCE"],
            areas=[(4, "Ontario"), (8, "London")],
        ),
        _stop_hit(
            "London", "rs-beograd_20269", 44.810, 20.460,
            country="RS", tz="Europe/Belgrade", modes=["BUS"],
            areas=[(4, "Beograd")],
        ),
    ]
    edinburgh_with_unlocated = [
        *EDINBURGH_HITS,
        _stop_hit(
            "Edinburgh", "xx-unlocated_ed", 55.950, -3.190,
            country=None, tz=None, modes=["BUS"], areas=[],
        ),
    ]
    upstream = ScriptedMotis({
        "Belfast": BELFAST_HITS,
        "Newcastle": newcastle_hits,
        "Cambridge": cambridge_multi,
        "London": london_multi,
        "Edinburgh": EDINBURGH_HITS,
        "Edinburgh Partial": edinburgh_with_unlocated,
    })
    service = make_service(upstream, language="zh")

    # 1) Belfast (weak US) -> Cambridge (GB/KE/FR): multi-country anchor rejected -> both ends ambiguous, no /plan
    res_bc = _query(service, "transit", origin="Belfast", destination="Cambridge", when="2027-03-18T09:00+00:00")
    assert res_bc["status"] == "unverified"
    assert set(res_bc["ambiguous"]) == {"origin", "destination"}
    assert upstream.plan_requests() == []

    # 2) Newcastle (weak IE closest name) -> Cambridge (GB/KE/FR): both ends ambiguous, no /plan
    res_nc = _query(service, "transit", origin="Newcastle", destination="Cambridge", when="2027-03-18T09:00+00:00")
    assert res_nc["status"] == "unverified"
    assert set(res_nc["ambiguous"]) == {"origin", "destination"}
    assert upstream.plan_requests() == []

    # 3) Newcastle (weak IE) -> London (CA/GB/RS): no shared-country fallback -> both ends ambiguous, no /plan
    res_nl = _query(service, "transit", origin="Newcastle", destination="London", when="2027-03-18T09:00+00:00")
    assert res_nl["status"] == "unverified"
    assert set(res_nl["ambiguous"]) == {"origin", "destination"}
    assert upstream.plan_requests() == []

    # 4) Anchor with an unlocated (country=None) hit is NOT all-in-one-country -> both ends ambiguous
    res_ep = _query(service, "transit", origin="Belfast", destination="Edinburgh Partial", when="2027-03-18T09:00+00:00")
    assert res_ep["status"] == "unverified"
    assert set(res_ep["ambiguous"]) == {"origin", "destination"}
    assert upstream.plan_requests() == []

    # 5) Contrast: anchor with ALL hits in GB (Edinburgh) still constrains weak picks cleanly
    res_ne = _query(service, "transit", origin="Newcastle", destination="Edinburgh", when="2027-03-18T09:00+00:00")
    assert res_ne["status"] == "sourced" and "ambiguous" not in res_ne
    assert res_ne["searched"]["origin"]["stop_id"] == "gb-nr_newcastle"


def test_zero_mode_ghost_station_with_empty_results_reports_ambiguous_with_real_station_first(make_service):
    """When a feed contains a zero-mode ghost stop whose name contains 'Station' alongside real served stations,
    an empty timetable result reports ambiguity with the real served station ranked first."""
    upstream = ScriptedMotis(
        {
            "Denver Union Station": [
                _stop_hit(
                    "Union Station", "us-real_denver_union", 39.754, -105.001,
                    country="US", tz="America/Denver", modes=["COACH", "REGIONAL_RAIL", "TRAM", "BUS"],
                    areas=[(4, "Colorado"), (6, "Denver")],
                ),
                _stop_hit(
                    "Denver Union Station Bus Concourse", "us-ghost_nebraska", 40.825, -98.343,
                    country="US", tz="America/Chicago", modes=[],
                    areas=[(4, "Nebraska"), (6, "Hall County")],
                ),
            ],
            "Boulder": [
                _stop_hit(
                    "Boulder", "us-real_boulder", 40.015, -105.270,
                    country="US", tz="America/Denver", modes=["BUS"],
                    areas=[(4, "Colorado"), (6, "Boulder")],
                ),
            ],
        },
        itineraries_for=lambda *_: [],
    )
    service = make_service(upstream, language="zh")
    res = _query(service, "transit", origin="Denver Union Station", destination="Boulder", when="2027-01-18T09:00")
    assert res["status"] == "unverified"
    assert set(res["ambiguous"]) == {"origin"}
    assert res["ambiguous"]["origin"]["why"] == "weak_match"
    assert res["ambiguous"]["origin"]["candidates"][0]["stop_id"] == "us-real_denver_union"


def test_paris_to_nice_empty_result_reports_ambiguous_instead_of_nothing_found(make_service):
    upstream = ScriptedMotis(
        {"Paris": PARIS_HITS, "Nice": NICE_HITS},
        itineraries_for=lambda *_: [],  # night train leaves from Austerlitz, so Paris-Est -> Nice-Ville finds 0
    )
    service_en = make_service(upstream, language="en")
    res = _query(service_en, "transit", origin="Paris", destination="Nice", when="2027-03-18T21:00+01:00")
    assert res["status"] == "unverified"
    assert "Stop not clearly identified" in res["reason"]
    assert "Nothing found" not in res["summary"]
    assert set(res["ambiguous"]) == {"origin"}
    assert res["ambiguous"]["origin"]["why"] == "multiple_stations"
    cand_names = [c["name"] for c in res["ambiguous"]["origin"]["candidates"]]
    assert "Paris-Est" in cand_names and "Paris-Nord" in cand_names


def test_both_ends_ambiguous_lists_both_ends_and_never_coerces_paris_to_french_madrid(make_service):
    upstream = ScriptedMotis({
        "Belfast": BELFAST_HITS,
        "Madrid": MADRID_HITS,
        "Paris": PARIS_HITS,
    })
    service = make_service(upstream, language="zh")

    # Both ends ambiguous: Belfast -> Madrid
    both = _query(service, "transit", origin="Belfast", destination="Madrid", when="2027-03-18T18:00")
    assert both["status"] == "unverified"
    assert set(both["ambiguous"]) == {"origin", "destination"}
    assert "起点 'Belfast'" in both["reason"] and "终点 'Madrid'" in both["reason"]
    assert len(both["sentences"]) == 3  # origin + destination + retry instruction
    assert upstream.plan_requests() == []

    # Paris (FR anchor) -> Madrid (has FR bus stops): must NOT coerce Madrid into a French bus stop!
    pm = _query(service, "transit", origin="Paris", destination="Madrid", when="2027-03-18T18:00+01:00")
    assert pm["status"] == "unverified"
    assert set(pm["ambiguous"]) == {"destination"}
    assert upstream.plan_requests() == []


def test_valid_cross_border_exact_stations_keep_normal_empty_message_when_timetable_empty(make_service):
    upstream = ScriptedMotis(
        {
            "Kraków Główny": [
                _stop_hit(
                    "Kraków Główny", "pl-Polish-Trains_80416", 50.069, 19.948,
                    country="PL", tz="Europe/Warsaw", modes=["LONG_DISTANCE"], areas=[(6, "Kraków")],
                ),
            ],
            "Praha hlavní nádraží": [
                _stop_hit(
                    "Praha, hlavni nadrazi", "cz-CZPTT_czptt:stop:CZ:57076", 50.083, 14.436,
                    country="CZ", tz="Europe/Prague", modes=["LONG_DISTANCE"], areas=[(4, "Praha")],
                ),
            ],
        },
        itineraries_for=lambda *_: [],
    )
    service = make_service(upstream, language="en")
    res = _query(
        service, "transit",
        origin="Kraków Główny", destination="Praha hlavní nádraží", when="2027-03-18T18:00+01:00",
    )
    assert res["status"] == "sourced" and "ambiguous" not in res
    assert res["connections"] == []


def test_transit_closest_name_empty_reports_ambiguous_while_coverage_gap_keeps_coverage_note(make_service, monkeypatch):
    monkeypatch.setenv("TRIPWRIGHT_NOW", "2027-03-01T10:00:00+01:00")
    # Single-country stop resolved only via "closest name" with 0 itineraries -> reports ambiguous
    closest_upstream = ScriptedMotis(
        {
            "München Hbf": [
                _stop_hit(
                    "München Hbf", "de-DELFI_8000261", 48.140, 11.558,
                    country="DE", tz="Europe/Berlin", modes=["LONG_DISTANCE"], areas=[(6, "München")],
                ),
            ],
            "Bergblick": [
                _stop_hit(
                    "Bergblick Talstation", "de-DELFI_99001", 47.492, 11.095,
                    country="DE", tz="Europe/Berlin", modes=["BUS"], areas=[(6, "Garmisch")],
                ),
                _stop_hit(
                    "Bergblick", "de-DELFI_99002", 47.610, 11.820,
                    country="DE", tz="Europe/Berlin", modes=["BUS"], areas=[(6, "Bergblick")],
                ),
            ],
        },
        itineraries_for=lambda *_: [],
    )
    service = make_service(closest_upstream, language="zh")
    res = _query(service, "transit", origin="München Hbf", destination="Bergblick", when="2027-03-18T09:00+01:00")
    assert res["status"] == "unverified"
    assert "destination" in res["ambiguous"]
    assert res["ambiguous"]["destination"]["why"] == "closest_name"
    assert "Nothing found" not in res["summary"]
    assert "地名没认准" in res["reason"]

    # When 0 itineraries are caused by a known timetable coverage gap (`not_yet`, real at-oebb feed beyond 2026),
    # keep the coverage note instead of misreporting an ambiguous stop
    oebb_upstream = ScriptedMotis(
        {
            "Wien Hbf": [
                _stop_hit(
                    "Wien Hauptbahnhof", "at-oebb_1290401", 48.185, 16.377,
                    country="AT", tz="Europe/Vienna", modes=["LONG_DISTANCE"], areas=[(6, "Wien")],
                ),
            ],
            "Alpenblick": [
                _stop_hit(
                    "Alpenblick Bergstation", "at-oebb_99001", 47.420, 12.110,
                    country="AT", tz="Europe/Vienna", modes=["BUS"], areas=[(6, "Kufstein")],
                ),
                _stop_hit(
                    "Alpenblick", "at-oebb_99002", 47.610, 13.820,
                    country="AT", tz="Europe/Vienna", modes=["BUS"], areas=[(6, "Alpenblick")],
                ),
            ],
        },
        itineraries_for=lambda *_: [],
    )
    cov_svc = make_service(oebb_upstream, language="zh")
    cov_res = _query(cov_svc, "transit", origin="Wien Hbf", destination="Alpenblick", when="2027-11-18T09:00+01:00")
    assert "ambiguous" not in cov_res
    assert cov_res["status"] == "unverified"
    assert any(n["kind"] == "not_yet" for n in cov_res["coverage"])


def test_routed_transit_resolve_pair_delegates_to_selected_provider(tmp_path):
    """RoutedTransit delegates resolve_pair to the regional MOTIS source when both ends sit in its area,
    otherwise to the default Transitous provider."""
    from tripwright.providers.sources import Local, RoutedTransit

    local_motis = ScriptedMotis({
        "Hallstatt Bahnhof": [
            _stop_hit(
                "Hallstatt Bahnhof", "at-local_1", 47.562, 13.660,
                country="AT", tz="Europe/Vienna", modes=["REGIONAL_RAIL"], areas=[(6, "Hallstatt")],
            ),
        ],
        "Bad Ischl": [
            _stop_hit(
                "Bad Ischl Bahnhof", "at-local_2", 47.713, 13.627,
                country="AT", tz="Europe/Vienna", modes=["REGIONAL_RAIL"], areas=[(6, "Bad Ischl")],
            ),
        ],
    })
    default_motis = ScriptedMotis({
        "Belfast": BELFAST_HITS,
        "Edinburgh": EDINBURGH_HITS,
    })

    async def run():
        async with (
            httpx.AsyncClient(transport=httpx.MockTransport(local_motis.handle)) as lc,
            httpx.AsyncClient(transport=httpx.MockTransport(default_motis.handle)) as dc,
        ):
            local_p = TransitousProvider("https://local.test/api", client=lc)
            default_p = TransitousProvider("https://default.test/api", client=dc)
            entry = {
                "id": "salzkammergut",
                "name": {"en": "Salzkammergut", "zh": "Salzkammergut"},
                "api": "https://local.test/api",
                "bbox": [13.0, 47.0, 14.5, 48.0],
                "datasets": ["at-local"],
                "match": ["hallstatt"],
                "realtime": True,
                "attribution": "Local test",
            }
            routed = RoutedTransit(default_p, [Local(entry, local_p)])
            in_area = await routed.resolve_pair("Hallstatt Bahnhof", "Bad Ischl")
            assert in_area.origin.chosen is not None and in_area.origin.chosen.id == "at-local_1"
            assert in_area.destination.chosen is not None and in_area.destination.chosen.id == "at-local_2"

            outside = await routed.resolve_pair("Belfast", "Edinburgh")
            assert outside.origin.chosen is not None and outside.origin.chosen.country == "GB"
            assert outside.origin.constrained is True

    asyncio.run(run())


# --- 3. web_evidence(type="fare") `place` unmatched fallback --------------------------------------------------------


@pytest.mark.parametrize("place_val,label", [
    ("Zermatt", "ski resort"),
    ("Chamonix", "ski resort"),
    ("Mittenwald", "small town"),
    ("Hallstatt", "small town"),
    ("Paris Gare de Lyon", "station name"),
    ("Basel SBB", "station name"),
    ("Termini", "bare station"),
])
def test_fare_unmatched_place_is_stored_and_listed_in_unmatched(make_service, monkeypatch, place_val, label):
    monkeypatch.setenv("TRIPWRIGHT_NOW", "2027-03-01T10:00:00+01:00")
    service = make_service(None, language="zh")
    res = _query(
        service, "web_evidence",
        type="fare", read_from="connector",
        url=f"https://www.trivago.com/{place_val.replace(' ', '-').lower()}",
        quote="165 EUR / night", claim=f"Alpine Lodge {place_val} 2027-03-18",
        date="2027-03-18", place=place_val,
    )
    assert res["status"] == "sourced", (label, res)
    assert res["evidence"]["place"] == place_val
    assert [u["field"] for u in res["unmatched"]] == ["place"]
    assert res["unmatched"][0]["value"] == place_val
    assert "unmatched" in res["summary"]

    # Re-sending the same page+quote+unmatched place reuses cleanly and still reports unmatched
    dup = _query(
        service, "web_evidence",
        type="fare", read_from="connector",
        url=f"https://www.trivago.com/{place_val.replace(' ', '-').lower()}",
        quote="165 EUR / night", claim=f"Alpine Lodge {place_val} 2027-03-18",
        date="2027-03-18", place=place_val,
    )
    assert dup.get("reused") is True
    assert [u["field"] for u in dup["unmatched"]] == ["place"]


def test_fare_place_structural_errors_still_refused_and_known_place_unchanged(make_service, monkeypatch):
    monkeypatch.setenv("TRIPWRIGHT_NOW", "2027-03-01T10:00:00+01:00")
    service = make_service(None, language="zh")
    base = dict(
        type="fare", read_from="connector", url="https://www.trivago.com/hotel",
        quote="120 EUR", claim="Hotel 2027-03-18", date="2027-03-18",
    )
    # Empty / whitespace
    for empty in ("", "   "):
        with pytest.raises(ValueError, match=r"arguments\.place"):
            _query(service, "web_evidence", **base, place=empty)
    # Non-string
    for bad_type in (123, ["Munich"], {"name": "Munich"}):
        with pytest.raises(ValueError, match=r"arguments\.place must be"):
            _query(service, "web_evidence", **base, place=bad_type)
    # Multiple IATA codes
    for multi in ("MUC / FCO", "CDG, ORY", "New York EWR JFK"):
        with pytest.raises(ValueError, match=r"more than one code"):
            _query(service, "web_evidence", **base, place=multi)
    # Conflict with from/to
    with pytest.raises(ValueError, match=r"do not go together"):
        _query(service, "web_evidence", **base, place="Zermatt", **{"from": "ZRH", "to": "GVA"})
    # Known city still has no `unmatched`
    ok = _query(service, "web_evidence", **base, place="Munich")
    assert ok["status"] == "sourced" and ok["evidence"]["place"] == "Munich"
    assert "unmatched" not in ok


def test_unmatched_fare_place_never_prefix_guesses_another_city_for_stays(make_service, monkeypatch):
    """D-53: recording place='Frankfurt (Oder)' must NOT silence an overnight reminder in Frankfurt am Main (FRA),
    while recording place='Mittenwald' DOES clear an overnight reminder in Mittenwald."""
    monkeypatch.setenv("TRIPWRIGHT_NOW", "2027-03-01T10:00:00+01:00")
    service = make_service(None, language="zh")
    # Create an overnight in Frankfurt am Main (FRA) on 2027-06-10
    _query(
        service, "links",
        legs=[
            {"from": "LHR", "to": "FRA", "date": "2027-06-10"},
            {"from": "FRA", "to": "VIE", "date": "2027-06-11"},
        ],
    )
    # Record a room fare for "Frankfurt (Oder)" (unmatched!) — must NOT clear FRA!
    res_oder = _query(
        service, "web_evidence",
        type="fare", read_from="connector", url="https://www.trivago.com/frankfurt-oder",
        quote="90 EUR", claim="Hotel Oder 2027-06-10", date="2027-06-10", place="Frankfurt (Oder)",
    )
    assert res_oder["status"] == "sourced"
    assert [u["field"] for u in res_oder["unmatched"]] == ["place"]
    assert "stay" in res_oder and any(n["place"] == "Frankfurt am Main" for n in res_oder["stay"]["nights"])

    # Now create an overnight in Mittenwald on 2027-07-10 and clear it with place="Mittenwald"
    svc2 = make_service(None, language="zh")
    _query(
        svc2, "links",
        legs=[
            {"from": "Munich", "to": "Mittenwald", "date": "2027-07-10", "by": "train"},
            {"from": "Mittenwald", "to": "Innsbruck", "date": "2027-07-11", "by": "train"},
        ],
    )
    res_mw = _query(
        svc2, "web_evidence",
        type="fare", read_from="connector", url="https://www.trivago.com/mittenwald",
        quote="130 EUR", claim="Gasthof Mittenwald 2027-07-10", date="2027-07-10", place="Mittenwald",
    )
    assert res_mw["status"] == "sourced"
    assert [u["field"] for u in res_mw["unmatched"]] == ["place"]
    assert "stay" not in res_mw  # Mittenwald night cleared by exact folded name match


def test_unmatched_fare_place_on_pending_trip_mismatch_path(make_service, monkeypatch):
    monkeypatch.setenv("TRIPWRIGHT_NOW", "2027-03-01T10:00:00+01:00")
    service = make_service(None, language="zh")
    res = asyncio.run(service.query_router.query(
        "local", "web_evidence",
        {
            "type": "fare", "read_from": "connector",
            "url": "https://www.trivago.com/zermatt-other-trip",
            "quote": "210 EUR / night", "claim": "Hotel Zermatt 2027-09-12",
            "date": "2027-09-12", "place": "Zermatt",
        },
        None, language="zh",
        defer_trip_mismatch={"current": "spring-2027", "say": "Held outside current trip."},
    ))
    assert res["status"] == "sourced"
    assert res["stored_in_trip"] is None
    assert res["evidence"]["place"] == "Zermatt"
    assert [u["field"] for u in res["unmatched"]] == ["place"]
