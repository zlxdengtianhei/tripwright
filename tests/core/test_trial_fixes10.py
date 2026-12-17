"""trial-fixes10: public share page map/links/coords/flex fixes and Transitous carpool/next-day fixes.

All fixtures use an invented 2027 Lake Lindenberg (Seehausen / Waldkamm) trip and synthetic MOTIS JSON only.
No live network calls.
"""
from __future__ import annotations

import asyncio
import json
import re
import time
from copy import deepcopy
from datetime import datetime, timezone
from zoneinfo import ZoneInfo

import httpx
import pytest

from tripwright.providers.transitous import TransitousProvider, normalize
from tripwright.query import QueryRouter
from tripwright.service import Tripwright
from tripwright.site.share import ShareBlocked, share_site
from tripwright.storage import Store

NOW = datetime(2027, 5, 1, 9, 0, tzinfo=timezone.utc)
TZ = ZoneInfo("Europe/Vienna")


def _block(identifier, start, end, kind, **fields):
    return dict(
        dict(
            id=identifier, start=start, end=end, kind=kind, certainty="estimated",
            place=None, text=None, mode=None, line=None, note=None, options=[], walk_minutes=None,
        ),
        **fields,
    )


def _hiking_plan(*, with_coords: bool = True, all_missing_coords: bool = False) -> dict:
    trailhead_coords = None if all_missing_coords else ([47.4125, 13.1842] if with_coords else None)
    lookout_coords = None  # intentionally missing coordinates for mixed-case tests
    cabin_coords = None if all_missing_coords else [47.4281, 13.2015]
    return dict(
        id="2027-06-seehausen",
        title="林登湖畔徒步两天（虚构）",
        start="2027-06-14",
        end="2027-06-15",
        timezone="Europe/Vienna",
        areas=["Seehausen"],
        default_pace="relaxed",
        budgets={},
        people=[dict(id="p1", name="Lukas Muster")],
        places=[
            dict(
                id="trailhead-nord",
                kind="hiking",
                priority="must",
                name="北岭步道起点",
                name_local="Waldkamm Nord Trailhead, Seehausen",
                area="Seehausen",
                coords=trailhead_coords,
                links=[
                    "https://trails.example.org/waldkamm-north",
                    "[路线图与GPX](https://maps.example.org/waldkamm-gpx)",
                    "tel:+43 555 019876",
                    "javascript:alert(1)",
                ],
            ),
            dict(
                id="panorama-hut",
                kind="viewpoint",
                priority="must",
                name="松岭观景木屋",
                name_local="Kiefernkogel Panorama Hut, Seehausen",
                area="Seehausen",
                coords=lookout_coords,
                links=["https://www.huts.example.org/kiefernkogel"],
            ),
            dict(
                id="valley-inn",
                kind="food",
                priority="recommended",
                name="谷底小馆",
                name_local="Gasthof Talblick, Hauptstrasse 9, Seehausen",
                area="Seehausen",
                coords=cabin_coords,
                links=[],
            ),
            dict(
                id="stay-linden",
                kind="hotel",
                name="林登湖畔旅馆",
                name_local="Pension Lindenblick, Uferweg 4, 5432 Seehausen",
                area="Seehausen",
                coords=[47.4050, 13.1750],
            ),
        ],
        bookings=[
            dict(
                id="bk-inn",
                date="2027-06-14",
                kind="lodging",
                status="booked",
                subject=["p1"],
                place="stay-linden",
                fares=[],
                what="Pension Lindenblick 一晚",
            ),
        ],
        days=[
            dict(
                date="2027-06-14",
                title="北岭环线徒步",
                area="Seehausen",
                pace="relaxed",
                base="stay-linden",
                sunset="20:58",
                notes="带防风外套。",
                rain_plan="改走湖岸平路。",
                anchors=[dict(id="a-bus", time="08:30", text="出发坐班车去北岭起点", subject=["p1"], buffer_minutes=10)],
                candidates={},
                plans=[
                    dict(
                        id="P1",
                        name="主方案：北岭环线",
                        tracks=[
                            dict(
                                subject=["p1"],
                                blocks=[
                                    _block("b-bus", "08:30", "09:00", "travel", certainty="fixed",
                                           text="镇中心 → 北岭步道起点", mode="区域巴士 402", line="402"),
                                    _block("b-start", "09:00", "09:30", "visit", certainty="fixed", place="trailhead-nord"),
                                    _block(
                                        "b-ridge-flex", "09:30", "12:00", "flex",
                                        text="北岭山脊环线徒步：松林岔口 → 石桥 → 观景平台（约 6.5 km，爬升 340 m）",
                                        note="岔口按 12 号红白路标走，下坡略滑建议带登山杖。",
                                    ),
                                    _block("b-hut", "12:00", "13:00", "visit", place="panorama-hut"),
                                    _block("b-lunch", "13:30", "14:45", "meal", place="valley-inn"),
                                ],
                            )
                        ],
                    )
                ],
            ),
            dict(
                date="2027-06-15",
                title="纯自由路线日",
                area="Seehausen",
                pace="relaxed",
                base="stay-linden",
                anchors=[],
                candidates={},
                plans=[
                    dict(
                        id="P1",
                        name="湖畔漫步",
                        tracks=[
                            dict(
                                subject=["p1"],
                                blocks=[
                                    _block(
                                        "b-lake-flex", "10:00", "12:30", "flex",
                                        text="湖岸步道环行：东码头 → 苇塘木栈道 → 旧磨坊",
                                    ),
                                ],
                            )
                        ],
                    )
                ],
            ),
        ],
    )


def _section(html: str, start: str, end: str) -> str:
    return html[html.index(start):html.index(end)]


# ======================================================================================
# 1. Public page map: coords on live map, missing-coord places listed under map with links,
#    and propose receipt reminds host to fill missing coordinates for must-go/planned places
# ======================================================================================

def test_item1_mixed_coords_show_live_map_and_list_unplaced_places_with_map_links(tmp_path):
    plan = _hiking_plan(with_coords=True)
    result = share_site(plan, tmp_path / "site", now=NOW, redact=False)
    html = (result["out"] / "2027-06-14.html").read_text(encoding="utf-8")
    figure = _section(html, 'class="figcol"', 'class="listcol"')

    # Places with coords go onto the live base map (Leaflet JSON payload)
    assert 'id="map-day"' in figure
    data = json.loads(re.search(r'<script type="application/json" id="map-day">(.*?)</script>', html, re.S).group(1))
    assert [pt["label"] for pt in data["points"]] == ["1", "3"]

    # Place without coords (#2 panorama-hut) is listed right under the map with a usable map link
    assert 'class="unplaced"' in figure
    unplaced = re.search(r'<ul class="unplaced">.*?</ul>', figure, re.S).group(0)
    assert "松岭观景木屋" in unplaced
    assert 'href="https://www.google.com/maps/search/?api=1&amp;query=Kiefernkogel%20Panorama%20Hut%2C%20Seehausen"' in unplaced
    # Placed items (#1, #3) are NOT repeated in the unplaced list
    assert "北岭步道起点" not in unplaced
    assert "谷底小馆" not in unplaced


def test_item1_all_missing_coords_still_lists_places_under_map_with_usable_links(tmp_path):
    plan = _hiking_plan(all_missing_coords=True)
    result = share_site(plan, tmp_path / "site", now=NOW, redact=False)
    html = (result["out"] / "2027-06-14.html").read_text(encoding="utf-8")
    figure = _section(html, 'class="figcol"', 'class="listcol"')

    assert 'class="unplaced"' in figure
    unplaced = re.search(r'<ul class="unplaced">.*?</ul>', figure, re.S).group(0)
    assert "北岭步道起点" in unplaced and "松岭观景木屋" in unplaced and "谷底小馆" in unplaced
    assert unplaced.count("google.com/maps/search/?api=1&amp;query=") == 3


def test_item1_propose_reminds_host_of_missing_coords_without_blocking_commit(tmp_path, monkeypatch):
    monkeypatch.setenv("TRIPWRIGHT_NOW", "2027-06-01T10:00:00+02:00")
    monkeypatch.setenv("TRIPWRIGHT_NOW_SET_AT", str(time.time()))
    store = Store(tmp_path / "coords.sqlite3")
    service = Tripwright(store)
    try:
        plan = _hiking_plan(with_coords=True)
        t0 = service.turn("alice", "帮我把林登湖畔两天徒步存成行程", "t0", scenario="plan")
        draft = service.propose("alice", ctx_id=t0["ctx_id"], base_version=0, plan=plan, idempotency_key="p1")

        assert draft["status"] == "proposed"
        assert "missing_coords" in draft
        missing = draft["missing_coords"]
        assert [p["id"] for p in missing["places"]] == ["panorama-hut"]
        assert "coords" in missing["note"] and ("官网" in missing["note"] or "地图" in missing["note"])

        # Does NOT block commit (no conflict, no refusal)
        version = service.commit("alice", draft["draft_id"], "c1", accept_unverified=True)
        assert version["number"] == 1

        # Once coordinates are filled, missing_coords reminder disappears
        filled = deepcopy(plan)
        next(p for p in filled["places"] if p["id"] == "panorama-hut")["coords"] = [47.4210, 13.1920]
        t1 = service.turn("alice", "补上观景木屋坐标", "t1", scenario="replan")
        draft2 = service.propose("alice", ctx_id=t1["ctx_id"], base_version=1, plan=filled, idempotency_key="p2")
        assert "missing_coords" not in draft2
    finally:
        service.jobs.stop()
        store.close()


# ======================================================================================
# 2. Place links displayed on public page, honoring share.py and privacy rules
# ======================================================================================

def test_item2_place_links_appear_on_public_page_and_respect_privacy(tmp_path):
    plan = _hiking_plan(with_coords=True)
    # Extra raw fields as stored in custom YAML (phone, confirmation_number) must still never surface
    plan["places"][0]["phone"] = "+43 555 019876"
    plan["places"][3]["phone"] = "+43 555 012345"
    plan["bookings"][0]["confirmation_number"] = "REF99887766"
    result = share_site(plan, tmp_path / "site", now=NOW, redact=False)
    html = (result["out"] / "2027-06-14.html").read_text(encoding="utf-8")
    places_sec = _section(html, "Places to go", "Getting around")

    # Safe http/https links appear (plain URL shows host label, markdown link shows its label)
    assert 'href="https://trails.example.org/waldkamm-north"' in places_sec
    assert "trails.example.org" in places_sec
    assert 'href="https://maps.example.org/waldkamm-gpx"' in places_sec
    assert "路线图与GPX" in places_sec
    assert 'href="https://www.huts.example.org/kiefernkogel"' in places_sec
    assert "huts.example.org" in places_sec

    # Non-http(s) links (tel:, javascript:), phone numbers, and booking references stay out
    assert "tel:" not in html
    assert "javascript:" not in html
    assert "+43 555 019876" not in html
    assert "+43 555 012345" not in html
    assert "REF99887766" not in html

    # A link containing a booking reference is still blocked by the privacy scan
    leaking = deepcopy(plan)
    leaking["places"][0]["links"] = ["https://trails.example.org/confirm?ref=HM99887766A"]
    with pytest.raises(ShareBlocked) as caught:
        share_site(leaking, tmp_path / "blocked", now=NOW, redact=False)
    assert "booking reference" in caught.value.findings


# ======================================================================================
# 3. Places with coordinates use coordinate map URLs instead of name search
# ======================================================================================

def test_item3_places_with_coords_use_coordinate_map_links_not_name_search(tmp_path):
    plan = _hiking_plan(with_coords=True)
    result = share_site(plan, tmp_path / "site", now=NOW, redact=False)
    html = (result["out"] / "2027-06-14.html").read_text(encoding="utf-8")
    places_sec = _section(html, "Places to go", "Getting around")

    # trailhead-nord (47.4125, 13.1842) and valley-inn (47.4281, 13.2015) use coordinate links
    assert 'href="https://www.google.com/maps/search/?api=1&amp;query=47.4125,13.1842"' in places_sec
    assert "query=Waldkamm%20Nord" not in places_sec
    assert 'href="https://www.google.com/maps/search/?api=1&amp;query=47.4281,13.2015"' in places_sec
    assert "query=Gasthof%20Talblick" not in places_sec

    # panorama-hut has no coords -> falls back to local-name search
    assert 'href="https://www.google.com/maps/search/?api=1&amp;query=Kiefernkogel%20Panorama%20Hut%2C%20Seehausen"' in places_sec

    # Map pin JSON carries the coordinate href too
    data = json.loads(re.search(r'<script type="application/json" id="map-day">(.*?)</script>', html, re.S).group(1))
    assert data["points"][0]["href"] == "https://www.google.com/maps/search/?api=1&query=47.4125,13.1842"


# ======================================================================================
# 4. Placeless flex blocks with route/place description are visible on the day page
# ======================================================================================

def test_item4_placeless_flex_blocks_are_visible_in_main_day_view_without_consuming_pins(tmp_path):
    plan = _hiking_plan(with_coords=True)
    result = share_site(plan, tmp_path / "site", now=NOW, redact=False)

    # Day 1: flex block appears in time order inside "Places to go", does NOT steal pin numbers
    day1 = (result["out"] / "2027-06-14.html").read_text(encoding="utf-8")
    places_sec = _section(day1, "Places to go", "Getting around")
    assert "北岭山脊环线徒步：松林岔口 → 石桥 → 观景平台（约 6.5 km，爬升 340 m）" in places_sec
    assert "岔口按 12 号红白路标走" in places_sec
    # Pin numbering stays 1 (trailhead), 2 (hut), 3 (valley inn) in order, with flex between 1 and 2
    pins = re.findall(r'<span class="pin (fixed|visit|opt)">([0-9A-Z]+)</span>', places_sec)
    assert pins == [("fixed", "1"), ("visit", "2"), ("visit", "3")]
    assert places_sec.index("北岭步道起点") < places_sec.index("北岭山脊环线徒步") < places_sec.index("松岭观景木屋")

    # Day 2: a day with ONLY a placeless flex block still shows it outside the collapsed timeline
    day2 = (result["out"] / "2027-06-15.html").read_text(encoding="utf-8")
    before_fold = day2[:day2.index("<details")]
    assert "湖岸步道环行：东码头 → 苇塘木栈道 → 旧磨坊" in before_fold


# ======================================================================================
# 5a. Transitous carpool lines recognized, labelled mode=carpool, warned not guaranteed,
#     and ordered after scheduled services
# ======================================================================================

def _motis_itinerary(dep_iso: str, arr_iso: str, *, mode: str = "BUS", line: str = "402", agency: str = "RegioBus",
                     route_long: str | None = None, origin: str = "Seehausen Zentrum", dest: str = "Waldkamm Nord") -> dict:
    leg = {
        "mode": mode,
        "displayName": line,
        "agencyName": agency,
        "from": {"name": origin, "stopId": "xx_test:1"},
        "to": {"name": dest, "stopId": "xx_test:2"},
        "startTime": dep_iso,
        "endTime": arr_iso,
    }
    if route_long is not None:
        leg["routeLongName"] = route_long
    return {"startTime": dep_iso, "endTime": arr_iso, "legs": [leg]}


def _fake_transitous_service(tmp_path, payload: dict, *, clock_iso: str = "2027-06-14T06:30:00+02:00"):
    moment = datetime.fromisoformat(clock_iso)

    async def handle(request: httpx.Request) -> httpx.Response:
        if request.url.path.endswith("geocode"):
            text = request.url.params.get("text", "")
            return httpx.Response(200, json=[{
                "type": "STOP",
                "id": f"xx_test:{text}",
                "name": text,
                "lat": 47.41,
                "lon": 13.18,
                "country": "AT",
                "tz": "Europe/Vienna",
                "modes": ["BUS"],
            }])
        return httpx.Response(200, json=payload)

    client = httpx.AsyncClient(transport=httpx.MockTransport(handle))
    provider = TransitousProvider(client=client, min_interval=0, clock=lambda: moment)
    store = Store(tmp_path / "transit.sqlite3")
    service = Tripwright(store, query_router=QueryRouter(store, transit=provider))
    return service, provider, client, store


def test_item5a_carpool_lines_labelled_warned_and_sorted_after_scheduled_services(tmp_path):
    from tripwright.providers.transitous import CARPOOL_TERMS, is_carpool_leg

    # Single-point recognition table works for Covoit / covoiturage and does not misclassify regular bus or rail
    assert "covoit" in CARPOOL_TERMS
    assert is_carpool_leg({"mode": "BUS", "agencyName": "M covoit'Lignes", "displayName": "C1"})
    assert is_carpool_leg({"mode": "BUS", "agencyName": "Regio", "routeLongName": "Ligne de covoiturage Nord"})
    assert not is_carpool_leg({"mode": "BUS", "agencyName": "RegioBus", "displayName": "402"})
    assert not is_carpool_leg({"mode": "BUS", "agencyName": "BlaBlaCar Bus", "displayName": "B12"})
    assert not is_carpool_leg({"mode": "REGIONAL_RAIL", "agencyName": "SNCF", "headsign": "P+R Covoiturage"})

    # Mixed payload: carpool departs EARLIER (07:30) than scheduled bus (08:15)
    payload = {
        "from": {"name": "Seehausen Zentrum", "stopId": "xx_test:1", "lat": 47.405, "lon": 13.175},
        "to": {"name": "Waldkamm Nord", "stopId": "xx_test:2", "lat": 47.4125, "lon": 13.1842},
        "itineraries": [
            _motis_itinerary("2027-06-14T05:30:00Z", "2027-06-14T05:55:00Z",
                             mode="BUS", line="Covoit C1", agency="Vallee Covoiturage"),
            _motis_itinerary("2027-06-14T06:15:00Z", "2027-06-14T06:45:00Z",
                             mode="BUS", line="402", agency="RegioBus"),
        ],
    }

    # Unit check on normalize()
    itins = normalize(payload, TZ)
    assert itins[0].legs[0].mode == "carpool"
    assert itins[1].legs[0].mode == "bus"

    # Full query(kind="transit") check
    service, _, client, store = _fake_transitous_service(tmp_path, payload)
    try:
        service.turn("alice", "查一下 2027-06-14 早上 7 点从 Seehausen 去 Waldkamm 的公交", "t-c", scenario="quick")
        res = asyncio.run(service.query("alice", "transit", dict(
            origin="47.405,13.175", destination="47.4125,13.1842",
            when="2027-06-14T07:00:00+02:00", timezone="Europe/Vienna",
        )))
        conns = res["connections"]
        assert len(conns) == 2
        # Scheduled bus comes FIRST even though carpool departs earlier
        assert conns[0]["legs"][0]["mode"] == "bus" and conns[0]["legs"][0]["line"] == "402"
        assert not conns[0].get("carpool")
        assert conns[1]["legs"][0]["mode"] == "carpool" and conns[1]["carpool"] is True
        # Explicitly states not guaranteed in connection, sentence, summary and note
        assert "不保证有车" in conns[1]["summary"]
        assert "不保证有车" in conns[1]["warning"]
        assert any("不保证有车" in s for s in res["sentences"])
        assert "不保证有车" in res["summary"]
        assert "不保证有车" in (res.get("note") or "")
    finally:
        service.jobs.stop()
        asyncio.run(client.aclose())
        store.close()


# ======================================================================================
# 5b. Transitous next-day departures clearly dated/grouped, never mistaken for same day
# ======================================================================================

def test_item5b_next_day_departures_are_dated_grouped_and_same_day_end_is_explicit(tmp_path):
    # Query: 2027-06-14 07:00+02:00 (CEST = UTC+2)
    # Upstream returns 3 on 2027-06-14 (11:00, 15:45, 17:36) and 2 on 2027-06-15 (07:15, 08:00)
    payload = {
        "from": {"name": "Seehausen Zentrum", "stopId": "xx_test:1", "lat": 47.405, "lon": 13.175},
        "to": {"name": "Waldkamm Nord", "stopId": "xx_test:2", "lat": 47.4125, "lon": 13.1842},
        "itineraries": [
            _motis_itinerary("2027-06-14T09:00:00Z", "2027-06-14T09:40:00Z", line="402"),  # 11:00 CEST
            _motis_itinerary("2027-06-14T13:45:00Z", "2027-06-14T14:25:00Z", line="402"),  # 15:45 CEST
            _motis_itinerary("2027-06-14T15:36:00Z", "2027-06-14T16:16:00Z", line="402"),  # 17:36 CEST
            _motis_itinerary("2027-06-15T05:15:00Z", "2027-06-15T05:55:00Z", line="402"),  # 07:15 CEST next day
            _motis_itinerary("2027-06-15T06:00:00Z", "2027-06-15T06:40:00Z", line="402"),  # 08:00 CEST next day
        ],
    }
    service, _, client, store = _fake_transitous_service(tmp_path, payload)
    try:
        service.turn("alice", "查 2027-06-14 07:00 之后从 Seehausen 到 Waldkamm 的班车", "t-d1", scenario="quick")
        res = asyncio.run(service.query("alice", "transit", dict(
            origin="47.405,13.175", destination="47.4125,13.1842",
            when="2027-06-14T07:00:00+02:00", timezone="Europe/Vienna",
        )))

        # Grouped into same-day (3) and other-day (2)
        assert res["query_date"] == "2027-06-14"
        assert [c["leave"] for c in res["same_day_connections"]] == ["11:00", "15:45", "17:36"]
        assert [(c["depart_date"], c["leave"], c["day_offset"]) for c in res["other_day_connections"]] == [
            ("2027-06-15", "07:15", 1),
            ("2027-06-15", "08:00", 1),
        ]
        # Next-day connection summaries and full summary explicitly mark the next-day date
        for nxt in res["other_day_connections"]:
            assert "2027-06-15" in nxt["summary"] and "次日" in nxt["summary"]
        assert "2027-06-15" in res["summary"]
        # Window text never says misleading "07:00—08:00"; states same-day latest and no more that day
        assert "07:00—08:00" not in res["window"]["text"]
        assert "17:36" in res["window"]["text"] and "当天之后没有更多班次" in res["window"]["text"]
        assert "2027-06-15" in res["window"]["text"]
    finally:
        service.jobs.stop()
        asyncio.run(client.aclose())
        store.close()


def test_item5b_zero_same_day_only_next_day_states_no_more_today(tmp_path):
    # Query: 2027-06-14 18:00+02:00 -> 0 departures left on 06-14, only 2 on 06-15
    payload = {
        "from": {"name": "Seehausen Zentrum", "stopId": "xx_test:1", "lat": 47.405, "lon": 13.175},
        "to": {"name": "Waldkamm Nord", "stopId": "xx_test:2", "lat": 47.4125, "lon": 13.1842},
        "itineraries": [
            _motis_itinerary("2027-06-15T05:15:00Z", "2027-06-15T05:55:00Z", line="402"),
            _motis_itinerary("2027-06-15T06:00:00Z", "2027-06-15T06:40:00Z", line="402"),
        ],
    }
    service, _, client, store = _fake_transitous_service(tmp_path, payload)
    try:
        service.turn("alice", "Check buses after 18:00 on 2027-06-14 from Seehausen to Waldkamm", "t-d2", scenario="quick")
        res = asyncio.run(service.query("alice", "transit", dict(
            origin="47.405,13.175", destination="47.4125,13.1842",
            when="2027-06-14T18:00:00+02:00", timezone="Europe/Vienna",
        )))
        assert res["same_day_connections"] == []
        assert len(res["other_day_connections"]) == 2
        assert "No more departures found on 2027-06-14" in res["window"]["text"]
        assert "2027-06-15" in res["window"]["text"]
        # Sentences lead with next-day date so host cannot misread 07:15 as 2027-06-14
        ride_sentences = [s for s in res["sentences"] if "07:15" in s]
        assert ride_sentences and all("2027-06-15" in s and "next day" in s for s in ride_sentences)
    finally:
        service.jobs.stop()
        asyncio.run(client.aclose())
        store.close()


def test_item5a_carpool_english_and_extensible_terms(tmp_path, monkeypatch):
    from tripwright.providers import transitous as tr

    # Adding a term in one place (CARPOOL_TERMS) immediately extends recognition
    monkeypatch.setattr(tr, "CARPOOL_TERMS", (*tr.CARPOOL_TERMS, "samakning"))
    assert tr.is_carpool_leg({"mode": "BUS", "agencyName": "Samåkning Nord", "displayName": "S1"})

    payload = {
        "from": {"name": "Seehausen Zentrum", "stopId": "xx_test:1", "lat": 47.405, "lon": 13.175},
        "to": {"name": "Waldkamm Nord", "stopId": "xx_test:2", "lat": 47.4125, "lon": 13.1842},
        "itineraries": [
            _motis_itinerary("2027-06-14T05:20:00Z", "2027-06-14T05:50:00Z",
                             mode="BUS", line="C2", agency="Samåkning Nord"),
        ],
    }
    service, _, client, store = _fake_transitous_service(tmp_path, payload)
    try:
        service.turn("alice", "Find buses on 2027-06-14 morning from Seehausen to Waldkamm", "t-en", scenario="quick")
        res = asyncio.run(service.query("alice", "transit", dict(
            origin="47.405,13.175", destination="47.4125,13.1842",
            when="2027-06-14T07:00:00+02:00", timezone="Europe/Vienna",
        )))
        conn = res["connections"][0]
        assert conn["legs"][0]["mode"] == "carpool" and conn["carpool"] is True
        assert "not guaranteed" in conn["summary"].lower()
        assert "not a guaranteed scheduled service" in conn["warning"].lower()
        assert "not guaranteed" in (res.get("note") or "").lower()
    finally:
        service.jobs.stop()
        asyncio.run(client.aclose())
        store.close()


def test_item1_propose_english_missing_coords_reminder_and_redact_hides_stay_links(tmp_path, monkeypatch):
    monkeypatch.setenv("TRIPWRIGHT_NOW", "2027-06-01T10:00:00+02:00")
    monkeypatch.setenv("TRIPWRIGHT_NOW_SET_AT", str(time.time()))
    store = Store(tmp_path / "coords-en.sqlite3")
    service = Tripwright(store)
    try:
        plan = _hiking_plan(with_coords=True)
        plan["places"][3]["links"] = ["https://lindenblick.example.org"]
        t0 = service.turn("alice", "Save the Lake Lindenberg 2-day hike.", "t0", scenario="plan")
        draft = service.propose("alice", ctx_id=t0["ctx_id"], base_version=0, plan=plan, idempotency_key="p-en")
        assert "missing_coords" in draft
        assert "official site or map" in draft["missing_coords"]["note"]
        assert [p["id"] for p in draft["missing_coords"]["places"]] == ["panorama-hut"]

        # On a redacted page, stay links and stay coords never leak
        redacted = share_site(plan, tmp_path / "site-redacted", now=NOW, redact=True)
        day1 = (redacted["out"] / "2027-06-14.html").read_text(encoding="utf-8")
        assert "lindenblick.example.org" not in day1
        assert "47.405" not in day1
        # Public trail links still show on the redacted page
        assert "https://trails.example.org/waldkamm-north" in day1
    finally:
        service.jobs.stop()
        store.close()

