"""Saving quoted prices into the right trip structure and the right trip (2026-12-13).

Two gaps seen in end-to-end sessions with real hosts:
1. Plan structure guessing: state(view="blank") returned empty days[], and propose's validation errors listed unknown
   fields without showing Day/Plan/Track/Block shapes, causing seven failed proposals before finding days[].notes.
2. Multi-trip routing: hosts saw only current_summary with no list of stored trips and only a `new_trip` parameter;
   fares for a Vienna stay attached to an existing Paris trip, and a later Paris-London follow-up created a duplicate
   trip instead of updating the existing Paris trip.

All tests below use invented 2027 London, Paris, Vienna, New York and Lisbon trips only.
"""
from __future__ import annotations

import asyncio
from copy import deepcopy

import pytest

from tripwright import locks, trips
from tripwright.adapters.mcp import create_server
from tripwright.agents import server_instructions
from tripwright.repo.files import check as check_repo
from tripwright.repo.workspace import init as init_repo
from tripwright.service import Tripwright
from tripwright.storage import Store
from tripwright.trip import Trip


def paris_plan() -> dict:
    return dict(
        id="2027-03-paris", title="London-Paris 2027-03-12 to 03-16",
        start="2027-03-12", end="2027-03-16", timezone="Europe/Paris",
        areas=["paris"], people=[dict(id="p1", name="Traveler")],
        days=[
            dict(date="2027-03-12", title="London -> Paris", area="paris", notes="Outbound fares"),
            dict(date="2027-03-13", title="Paris", area="paris"),
            dict(date="2027-03-14", title="Paris", area="paris"),
            dict(date="2027-03-15", title="Paris", area="paris"),
            dict(date="2027-03-16", title="Paris -> London", area="paris", notes="Return fares"),
        ],
    )


def vienna_plan() -> dict:
    return dict(
        id="2027-04-vienna", title="Vienna 2027-04-02 to 04-05",
        start="2027-04-02", end="2027-04-05", timezone="Europe/Vienna",
        areas=["vienna"], people=[dict(id="p1", name="Traveler")],
        days=[dict(date="2027-04-02", title="Arrive in Vienna", area="vienna", notes="Stay quotes")],
    )


@pytest.fixture
def repo_service(tmp_path):
    repo = init_repo(tmp_path / "repo", timezone="UTC")
    store = Store(repo.state_path)
    service = Tripwright(store, repository=repo)
    yield service, repo
    service.committer.flush(push=False)
    service.jobs.stop()
    store.close()


def _seed_trip(service: Tripwright, plan: dict, *, switch: bool = True) -> None:
    turn = service.turn("local", f"Open {plan['id']}", new_trip=plan["id"] if switch else None, scenario="plan")
    draft = service.propose("local", ctx_id=turn["ctx_id"], base_version=turn["base_version"], plan=plan)
    service.commit("local", draft["draft_id"], accept_unverified=True)
    service.committer.flush(push=False)


# --- 1. Plan structure: blank example, MCP schema, and self-teaching propose errors ---------------------------------

def test_blank_view_returns_valid_trip_with_example_day_and_shapes(repo_service):
    service, _ = repo_service
    blank = service.state("local", "blank")
    validated = Trip.model_validate(blank["plan"])
    assert validated.id == "new-trip"
    assert len(validated.days) == 1
    assert len(validated.places) == 1 and isinstance(validated.places[0].price, dict)
    assert len(validated.bookings) == 1 and validated.bookings[0].why_now and validated.bookings[0].where
    assert validated.days[0].notes and validated.days[0].plans[0].tracks[0].blocks[0].start == "09:00"
    assert validated.days[0].plans[0].tracks[0].blocks[0].place == validated.places[0].id
    assert validated.days[0].plans[0].tracks[0].blocks[0].fare == validated.bookings[0].fares[0].id
    assert {"plan", "plan.days.*", "plan.days.*.plans.*", "plan.days.*.plans.*.tracks.*",
            "plan.days.*.plans.*.tracks.*.blocks.*", "plan.places.*", "plan.places.*.price",
            "plan.bookings.*"} <= set(blank["shapes"])
    assert "days[].notes" in blank["note"]


def test_mcp_schema_guides_plan_and_trip_within_instruction_cap(repo_service):
    service, _ = repo_service
    server = create_server(service, local_user="local", manage_jobs=False)
    assert len(server.instructions) <= 2048 and server.instructions == server_instructions()
    tools = {tool.name: tool.model_dump(by_alias=True) for tool in asyncio.run(server.list_tools())}
    assert set(tools) == {"turn", "query", "propose", "commit", "result", "state", "explain"}
    plan_branches = tools["propose"]["inputSchema"]["properties"]["plan"]["anyOf"]
    obj_branch = next(branch for branch in plan_branches if branch.get("type") == "object")
    assert "properties" not in obj_branch and "days[].notes" in obj_branch["description"]
    assert "tracks" in obj_branch["description"]
    places_branch = next(b for b in tools["propose"]["inputSchema"]["properties"]["places"]["anyOf"] if b.get("type") == "array")
    assert "name_local" in places_branch["description"] and "price?" in places_branch["description"] and "notes?" in places_branch["description"]
    bookings_branch = next(b for b in tools["propose"]["inputSchema"]["properties"]["bookings"]["anyOf"] if b.get("type") == "array")
    assert "why_now" in bookings_branch["description"] and "where?" in bookings_branch["description"]
    assert "trip" in tools["turn"]["inputSchema"]["properties"]
    assert "2027-03-paris" in tools["turn"]["inputSchema"]["properties"]["new_trip"]["description"]
    assert "trips" in tools["state"]["inputSchema"]["properties"]["view"]["enum"]


def test_new_trip_turn_points_at_blank_instead_of_day_view(repo_service):
    service, _ = repo_service
    turn = service.turn("local", "把你刚才报的价都存进行程里。", scenario="plan", new_trip="2027-03-paris")
    assert "state(view='blank')" in turn["after_first_part"]
    assert "state(view='day'" not in turn["after_first_part"]


@pytest.mark.parametrize("bad_days,expected_target,expected_hint", [
    # 1. blocks directly on Day + missing area
    ([dict(date="2027-03-12", title="London -> Paris", blocks=[dict(id="f1", kind="note", text="£64")])],
     "Expected shape for plan.days.*", "plan.days.*.plans[].tracks[].blocks[]"),
    # 2. plans sent as object instead of array
    ([dict(date="2027-03-12", title="London -> Paris", area="paris", plans={})],
     "Expected shape for plan.days.*.plans", "tracks"),
    # 3. blocks directly on Plan
    ([dict(date="2027-03-12", title="London -> Paris", area="paris",
           plans=[dict(name="A", blocks=[dict(id="f1", kind="note", text="£64")])])],
     "Expected shape for plan.days.*.plans.*", "tracks[]"),
    # 4. Plan missing name + unknown probe field
    ([dict(date="2027-03-12", title="London -> Paris", area="paris", plans=[dict(probe=1)])],
     "Expected shape for plan.days.*.plans.*", "name"),
    # 5. Plan with unknown items field
    ([dict(date="2027-03-12", title="London -> Paris", area="paris", plans=[dict(name="A", items=[])])],
     "Expected shape for plan.days.*.plans.*", "tracks"),
    # 6. Day missing title and area (only date + notes)
    ([dict(date="2027-03-12", notes="£64 return")],
     "Expected shape for plan.days.*", "area (must be in plan.areas)"),
])
def test_structural_propose_errors_include_fillable_shape_and_one_edit_passes(repo_service, bad_days, expected_target, expected_hint):
    service, _ = repo_service
    turn = service.turn("local", "存进 3 月巴黎行程", scenario="plan", new_trip="2027-03-paris")
    base = dict(id="2027-03-paris", title="London-Paris", start="2027-03-12", end="2027-03-16",
                timezone="Europe/Paris", areas=["paris"], people=[dict(id="p1", name="Traveler")])
    with pytest.raises(ValueError) as refused:
        service.propose("local", ctx_id=turn["ctx_id"], base_version=0, plan=dict(base, days=bad_days))
    message = str(refused.value)
    assert expected_target in message and expected_hint in message, message
    assert message.count(expected_target) == 1  # deduplicated even across multiple errors
    # Following the guidance in one edit succeeds on the very next call.
    fixed_days = [dict(date="2027-03-12", title="London -> Paris", area="paris", plans=[], notes="£64 return")]
    draft = service.propose("local", ctx_id=turn["ctx_id"], base_version=0, plan=dict(base, days=fixed_days))
    assert draft["status"] == "proposed"


def test_partial_days_patch_structural_error_also_includes_expected_shape(repo_service):
    service, _ = repo_service
    _seed_trip(service, paris_plan())
    turn = service.turn("local", "更新 3 月 16 日交通报价", scenario="plan")
    with pytest.raises(ValueError) as refused:
        service.propose("local", ctx_id=turn["ctx_id"], base_version=turn["base_version"],
                        days=[dict(date="2027-03-16", title="Paris -> London", area="paris",
                                   plans=[dict(name="A", blocks=[dict(id="b1", text="Eurostar £49.50")])])])
    assert "Expected shape for plan.days.*.plans.*" in str(refused.value) and "tracks[]" in str(refused.value)


# --- 2. Multi-trip matching unit tests (pure rules, no model) --------------------------------------------------------

def test_signals_ignore_clock_prefix_timestamps_and_cancellation_deadlines():
    s1 = trips.signals("现在是 2027-01-10，伦敦时间。2027 年 3 月 16 日从巴黎去伦敦，坐火车还是大巴划算？")
    assert [d.isoformat() for d in s1["dates"]] == ["2027-03-16"]
    assert set(s1["places"]) == {"city:PAR", "city:LON"}

    s2 = trips.signals("Hotel Example（维也纳）Single Room，2027-04-02 至 04-05 共 3 晚（2027-01-10 04:36 CET 页面读取），3 月 19 日前免费取消")
    assert [d.isoformat() for d in s2["dates"]] == ["2027-04-02", "2027-04-05"]
    assert "city:VIE" in s2["places"]

    s3 = trips.signals("把你刚才报的价都存进行程里。")
    assert s3["dates"] == [] and s3["months"] == [] and s3["places"] == {}


def test_date_conflict_prevents_matching_same_city_in_another_month():
    march_paris = dict(id="2027-03-paris", title="London-Paris", start="2027-03-12", end="2027-03-16",
                       areas=["paris"], days=["2027-03-12"], current=True)
    result = trips.match([march_paris], "2027-03-paris", "2027 年 9 月 10 日去巴黎玩三天，看看酒店多少钱", scenario="quick")
    assert result["status"] == "none"


def test_overlap_catches_duplicate_slug_and_allows_distinct_or_explicit_new():
    stored = [
        dict(id="2027-03-paris", title="伦敦—巴黎 2027-03-12 至 03-16", start="2027-03-12", end="2027-03-16",
             areas=["paris"], days=["2027-03-12", "2027-03-16"], current=False),
        dict(id="2027-04-vienna", title="维也纳 2027-04-02 至 04-05", start="2027-04-02", end="2027-04-05",
             areas=["vienna"], days=["2027-04-02"], current=True),
    ]
    assert [item["id"] for item in trips.overlap(stored, "2027-03-paris-london", "把你刚才报的价都存进行程里。")] == ["2027-03-paris"]
    assert [item["id"] for item in trips.overlap(stored, "paris-london", "把你刚才报的价都存进行程里。")] == ["2027-03-paris"]
    assert trips.overlap(stored, "paris-london", "2027 年 9 月去巴黎的报价") == []
    assert trips.overlap(stored, "2027-05-lisbon", "把你刚才报的价都存进行程里。") == []
    assert trips.overlap(stored, "2027-03-lisbon", "把你刚才报的价都存进行程里。") == []
    assert trips.overlap(stored, "2027-03-paris-work", "帮我另开一趟 3 月巴黎的新行程") == []


# --- 3. Multi-trip integration over a real Git repository -----------------------------------------------------------

def test_mismatched_fare_does_not_pollute_paris_and_adopts_into_new_vienna_trip(repo_service):
    service, repo = repo_service
    _seed_trip(service, paris_plan())

    # Ask about Vienna 2027-04-02..05 while only 2027-03-paris exists.
    q2 = service.turn("local", "2027 年 4 月 2 日到 5 日在维也纳住 3 晚，1 个大人，帮我查一下酒店房价。", scenario="quick")
    assert [t["id"] for t in q2["trips"]] == ["2027-03-paris"]
    assert q2["trip_match"]["status"] == "none"
    assert "2027-03-paris" in q2["after_first_part"]

    # Recording a Vienna hotel fare returns status=sourced + cite, but stays out of 2027-03-paris.
    fare = asyncio.run(service.query("local", "web_evidence", dict(
        type="fare", read_from="page",
        url="https://www.booking.com/hotel/at/example-vienna.html?checkin=2027-04-02&checkout=2027-04-05",
        quote="€243 for 3 nights, taxes included",
        claim="Example Hotel（维也纳）Single Room，2027-04-02 至 04-05 共 3 晚、1 个大人：€243",
    )))
    assert fare["status"] == "sourced" and fare["cite"] and fare["stored_in_trip"] is None
    assert fare["trip_mismatch"]["status"] == "none"
    service.committer.flush(push=False)
    paris_evidence = list((repo.root / "trips/2027-03-paris/evidence").rglob("*.yaml")) if (repo.root / "trips/2027-03-paris/evidence").exists() else []
    assert paris_evidence == []

    # Opening 2027-04-vienna automatically adopts the pending Vienna fare; saved finds it and re-recording reuses it.
    opened = service.turn("local", "把你刚才报的价都存进行程里。", scenario="plan", new_trip="2027-04-vienna")
    assert opened["current_summary"]["trip"] == "2027-04-vienna"
    assert len(opened["adopted_fares"]) == 1
    saved = asyncio.run(service.query("local", "saved", dict(text="Example Hotel Vienna 维也纳")))
    assert len(saved["evidence"]["value"]) == 1
    again = asyncio.run(service.query("local", "web_evidence", dict(
        type="fare", read_from="page",
        url="https://www.booking.com/hotel/at/example-vienna.html?checkin=2027-04-02&checkout=2027-04-05",
        quote="€243 for 3 nights, taxes included",
        claim="Example Hotel（维也纳）Single Room，2027-04-02 至 04-05 共 3 晚、1 个大人：€243",
    )))
    assert again["reused"] is True and again["evidence"]["id"] == fare["evidence"]["id"]
    service.committer.flush(push=False)
    assert check_repo(repo)["ok"]


def test_multi_trip_auto_switch_ambiguity_and_duplicate_guard(repo_service):
    service, repo = repo_service
    _seed_trip(service, paris_plan())
    _seed_trip(service, vienna_plan())
    assert service.current_trip("local") == "2027-04-vienna"

    # state(view="trips") and state(view="current") both expose all stored trips.
    listed = service.state("local", "trips")
    assert listed["current"] == "2027-04-vienna"
    assert [t["id"] for t in listed["trips"]] == ["2027-03-paris", "2027-04-vienna"]
    assert [t["id"] for t in service.state("local", "current")["trips"]] == ["2027-03-paris", "2027-04-vienna"]

    # 1. Clear match to another existing trip auto-switches and keeps the follow-up on that trip.
    q3 = service.turn("local", "2027 年 3 月 16 日从巴黎去伦敦，坐火车还是大巴划算？请查一下票价。", scenario="quick")
    assert q3["current_summary"]["trip"] == "2027-03-paris"
    assert q3["trip_match"]["status"] == "switched" and q3["trip_match"]["from_trip"] == "2027-04-vienna"
    follow = service.turn("local", "把你刚才报的价都存进行程里。", scenario="plan")
    assert follow["current_summary"]["trip"] == "2027-03-paris" and "trip_match" not in follow
    # Explicit switch to the already-active trip is idempotent.
    same = service.turn("local", "继续改 3 月 16 日", scenario="plan", trip="2027-03-paris")
    assert same["current_summary"]["trip"] == "2027-03-paris"

    # 2. Ambiguous save with no recent match on current trip lists all trips and tells host to switch or ask.
    service.turn("local", "看维也纳", scenario="status", trip="2027-04-vienna")
    service._last_trip_match.clear()
    ambig = service.turn("local", "把你刚才报的价都存进行程里。", scenario="plan")
    assert ambig["trip_match"]["status"] == "ambiguous"
    assert "2027-03-paris" in ambig["trip_match"]["say"] and "2027-04-vienna" in ambig["trip_match"]["say"]
    assert "问用户" in ambig["after_first_part"]

    # 3. Trying to create an overlapping duplicate trip without explicit user request is refused.
    with pytest.raises(ValueError) as dup:
        service.turn("local", "把你刚才报的价都存进行程里。", scenario="plan", new_trip="2027-03-paris-london")
    assert "2027-03-paris" in str(dup.value) and "turn(trip='2027-03-paris')" in str(dup.value)
    assert [t["id"] for t in service.state("local", "trips")["trips"]] == ["2027-03-paris", "2027-04-vienna"]

    service.committer.flush(push=False)
    assert check_repo(repo)["ok"]


def test_auto_switch_degrades_gracefully_when_remote_blocks_sync(tmp_path):
    import subprocess

    remote = tmp_path / "remote.git"
    subprocess.run(["git", "init", "--bare", "--initial-branch=main", str(remote)], check=True, capture_output=True)
    repo = init_repo(tmp_path / "repo", timezone="UTC", remote=str(remote))
    store = Store(repo.state_path)
    service = Tripwright(store, repository=repo)
    try:
        _seed_trip(service, paris_plan())
        _seed_trip(service, vienna_plan())
        service.committer.sync()
        # Break remote and leave an unsynced write on 2027-04-vienna.
        (tmp_path / "remote.git").rename(tmp_path / "remote-away.git")
        service.turn("local", "维也纳多留半小时", scenario="status")
        # Now ask about Paris 2027-03-16: sync fails, so turn degrades to advisory trip_match without crashing.
        res = service.turn("local", "2027 年 3 月 16 日从巴黎去伦敦多少钱？", scenario="quick")
        assert res["current_summary"]["trip"] == "2027-04-vienna"
        assert res["trip_match"]["status"] == "other" and res["trip_match"]["target"] == "2027-03-paris"
        assert res["trip_match"]["switch_blocked"]
    finally:
        service.jobs.stop()
        store.close()


# --- 4. Regressions from PR #24 review (K2(d) anti-false-switch, K6 cross-trip fares) and real-host E1/E4 -----------

@pytest.mark.parametrize("text,expect_tm_status", [
    ("这家酒店 2027-03-15 前可免费取消，挺合适", None),
    ("This hotel has free cancellation until 2027-03-15, looks good.", None),
    ("This hotel has free cancellation before 15 March 2027, looks good.", None),
    ("我 2027-03-14 买了音乐会门票，记得提醒我打印", None),
    ("I bought concert tickets on 2027-03-14, remind me to print them.", None),
    ("2027 年 3 月在巴黎那次的酒店挺好，这次找类似的", None),
    ("上次 2027-03-14 在巴黎住的酒店很安静，这次也找类似的", None),
    ("跟 2027-03-paris 那趟比，这次酒店预算可以多一点", None),
    ("3 月在巴黎那次的酒店挺好，这次找类似的", None),
    ("维也纳回程想顺路去布拉迪斯拉发一天", None),
    ("我 2027-03-14 有个线上会议，记得提醒我", "other"),
    ("巴黎→伦敦 03-16 火车", "other"),
])
def test_non_switch_messages_never_silently_auto_switch_trips(repo_service, text, expect_tm_status):
    service, _ = repo_service
    _seed_trip(service, paris_plan())
    _seed_trip(service, vienna_plan())
    assert service.current_trip("local") == "2027-04-vienna"

    res = service.turn("local", text, scenario="plan")
    assert service.current_trip("local") == "2027-04-vienna"
    if expect_tm_status is None:
        assert "trip_match" not in res
    else:
        assert res["trip_match"]["status"] == expect_tm_status
        assert res["trip_match"]["auto_switch"] is False
        assert "2027-03-paris" in res["trip_match"]["say"] and "2027-04-vienna" in res["trip_match"]["say"]


def test_retrospective_comparison_with_record_stays_in_current_trip(repo_service):
    service, repo = repo_service
    _seed_trip(service, paris_plan())
    _seed_trip(service, vienna_plan())

    res = service.turn(
        "local",
        "上次 2027-03-14 在巴黎住的酒店很安静，这次也找类似的",
        scenario="plan",
        record=dict(items=[dict(
            kind="preference", key="hotel_quiet", quote="这次也找类似的",
            text="维也纳酒店要安静", subject=["p1"], strength="prefer",
            source=dict(event="this", basis="user_explicit"),
        )]),
    )
    assert service.current_trip("local") == "2027-04-vienna"
    assert len(res["recorded"]["changed"]) == 1
    service.committer.flush(push=False)
    paris_items = list((repo.root / "trips/2027-03-paris/ledger/items").glob("*.yaml")) if (repo.root / "trips/2027-03-paris/ledger/items").exists() else []
    vienna_items = list((repo.root / "trips/2027-04-vienna/ledger/items").glob("*.yaml")) if (repo.root / "trips/2027-04-vienna/ledger/items").exists() else []
    assert paris_items == [] and len(vienna_items) == 1


def test_cn_compact_date_range_and_clock_prefix_signals_and_slugs(repo_service):
    service, _ = repo_service
    text = (
        "现在是 2026-12-13 16:00（星期日，伦敦时间，UTC+01:00）。\n\n"
        "我在 Booking.com 看到维也纳 2027 年 4 月 2—5 日三晚（一个人）的几家酒店，帮我看看哪家性价比更好。"
    )
    sig = trips.signals(text)
    assert [d.isoformat() for d in sig["dates"]] == ["2027-04-02", "2027-04-05"]
    assert "city:VIE" in sig["places"]
    assert sig["slugs"] == []  # ISO dates are not collected as trip slugs

    _seed_trip(service, vienna_plan())
    _seed_trip(service, paris_plan())
    assert service.current_trip("local") == "2027-03-paris"
    res = service.turn("local", text, scenario="compare")
    assert service.current_trip("local") == "2027-04-vienna"
    assert res["trip_match"]["status"] == "switched"


def test_k6_empty_trip_does_not_absorb_another_trips_fare(repo_service):
    service, repo = repo_service
    _seed_trip(service, paris_plan())
    service.turn("local", "开维也纳", new_trip="2027-04-vienna", scenario="plan")
    assert service.versions.current("local")["plan"] is None

    fare = asyncio.run(service.query("local", "web_evidence", dict(
        type="fare", read_from="page", url="https://example.com/eurostar", quote="EUR 55",
        claim="Eurostar 巴黎→伦敦 2027-03-16 火车：€55",
    )))
    assert fare["status"] == "sourced" and fare["stored_in_trip"] is None
    assert service.store.all("evidence", "local") == []
    service.committer.flush(push=False)
    vienna_ev = list((repo.root / "trips/2027-04-vienna/evidence").rglob("*.yaml")) if (repo.root / "trips/2027-04-vienna/evidence").exists() else []
    assert vienna_ev == []

    # Switching back to 2027-03-paris adopts the held fare cleanly.
    switched = service.turn("local", "看巴黎", trip="2027-03-paris", scenario="status")
    assert switched["adopted_fares"] == [fare["evidence"]["id"]]
    assert len(service.store.all("evidence", "local")) == 1


def test_k6_ambiguous_other_trips_fare_does_not_write_into_current_trip(repo_service):
    service, _ = repo_service
    _seed_trip(service, vienna_plan())
    june_vienna = deepcopy(vienna_plan())
    june_vienna.update(id="2027-06-vienna", title="Vienna Jun", start="2027-06-10", end="2027-06-12",
                       days=[dict(date="2027-06-10", title="Arrive", area="vienna")])
    _seed_trip(service, june_vienna)
    _seed_trip(service, paris_plan())
    assert service.current_trip("local") == "2027-03-paris"

    fare = asyncio.run(service.query("local", "web_evidence", dict(
        type="fare", read_from="page", url="https://example.com/vienna", quote="EUR 199",
        claim="Hotel Example（维也纳）Single Room：€199/晚",
    )))
    assert fare["status"] == "sourced" and fare["stored_in_trip"] is None
    assert fare["trip_mismatch"]["status"] == "ambiguous"
    assert service.store.all("evidence", "local") == []


@pytest.mark.parametrize("claim", [
    "Danube Hotel（维也纳）04-02—05 3 晚：€210",
    "Belvedere Hotel（维也纳）4 月 2 日至 5 日 3 晚：€220",
    "Hotel Example（维也纳）Single Room：€199/晚",
])
def test_k6_single_trip_repo_defers_yearless_foreign_city_fares_and_adopts_on_open(repo_service, claim):
    service, _ = repo_service
    _seed_trip(service, paris_plan())

    fare = asyncio.run(service.query("local", "web_evidence", dict(
        type="fare", read_from="page", url="https://example.com/vienna-stay", quote="EUR 210", claim=claim,
    )))
    assert fare["status"] == "sourced" and fare["stored_in_trip"] is None
    assert service.store.all("evidence", "local") == []

    # Opening 2027-04-vienna adopts the held fare (including month-day only matches).
    opened = service.turn("local", "开维也纳行程", new_trip="2027-04-vienna", scenario="plan")
    assert opened["adopted_fares"] == [fare["evidence"]["id"]]
    assert len(service.store.all("evidence", "local")) == 1


def test_k6_single_trip_local_transit_rer_is_not_falsely_deferred(repo_service):
    service, _ = repo_service
    _seed_trip(service, paris_plan())
    fare = asyncio.run(service.query("local", "web_evidence", dict(
        type="fare", read_from="page", url="https://example.com/rer", quote="EUR 2.50",
        claim="RER C to Versailles single ticket: €2.50",
    )))
    assert fare["status"] == "sourced" and "stored_in_trip" not in fare
    assert len(service.store.all("evidence", "local")) == 1


def test_e1_cross_references_report_places_and_fares_together_with_available_ids(repo_service):
    service, _ = repo_service
    turn = service.turn("local", "存进伦敦巴黎行程", scenario="plan", new_trip="2027-03-london-paris")
    bad = dict(
        id="2027-03-london-paris", title="London-Paris", start="2027-03-12", end="2027-03-16",
        timezone="Europe/Paris", areas=["London", "Paris"], people=[dict(id="p1", name="Traveler")],
        places=[dict(id="st-pancras", name="St Pancras", name_local="St Pancras International", area="London")],
        bookings=[dict(
            id="bk-train", date="2027-03-12", kind="train", what="Eurostar", subject=["p1"],
            status="to_buy", why_now="Fares rise closer to departure", where=["Eurostar website"],
            fares=[dict(id="f-es-out", segment="LON->PAR", ticket="Standard", subject=["p1"], amount_per_person=78, currency="EUR")],
        )],
        days=[dict(
            date="2027-03-12", title="London -> Paris", area="London",
            plans=[dict(name="A", tracks=[dict(subject=["p1"], blocks=[dict(
                id="d1-a", start="09:31", kind="anchor", text="Eurostar",
                origin="London St Pancras", destination="Paris Gare du Nord", fare="€78",
            )])])],
        )],
    )
    with pytest.raises(ValueError) as refused:
        service.propose("local", ctx_id=turn["ctx_id"], base_version=0, plan=bad)
    msg = str(refused.value)
    assert "Unknown place: London St Pancras" in msg and "st-pancras" in msg
    assert "Unknown fare reference: '€78'" in msg and "f-es-out" in msg and "not a price string" in msg

    # Fixing both in one edit succeeds immediately.
    fixed = deepcopy(bad)
    fixed["days"][0]["plans"][0]["tracks"][0]["blocks"][0].update(origin="st-pancras", destination=None, fare="f-es-out")
    draft = service.propose("local", ctx_id=turn["ctx_id"], base_version=0, plan=fixed)
    assert draft["status"] == "proposed"


def test_e1_booking_where_and_why_now_and_place_price_errors_teach_exact_shapes(repo_service):
    service, _ = repo_service
    _seed_trip(service, vienna_plan())
    turn = service.turn("local", "存酒店和车票", scenario="plan")

    # 1. Booking with string where + missing why_now surfaces Booking shape & why_now rule in one error.
    with pytest.raises(ValueError) as bad_bk:
        service.propose("local", ctx_id=turn["ctx_id"], base_version=turn["base_version"], bookings=[dict(
            id="bk-1", date="2027-04-02", kind="train", what="Railjet", subject=["p1"],
            status="to_buy", where="Operator website",
        )])
    msg_bk = str(bad_bk.value)
    assert "where must be an array" in msg_bk and "Expected shape for plan.bookings.*" in msg_bk and "why_now" in msg_bk

    # 2. Booking with array where but missing why_now names the booking id and explains why_now.
    with pytest.raises(ValueError) as bad_why:
        service.propose("local", ctx_id=turn["ctx_id"], base_version=turn["base_version"], bookings=[dict(
            id="bk-1", date="2027-04-02", kind="train", what="Railjet", subject=["p1"],
            status="to_buy", where=["Operator website"],
        )])
    assert "Unfinished booking requires why_now" in str(bad_why.value) and "'bk-1'" in str(bad_why.value)

    # 3. Place with string price names the nested object shape {amount?, currency?, note?, ...}.
    with pytest.raises(ValueError) as bad_price:
        service.propose("local", ctx_id=turn["ctx_id"], base_version=turn["base_version"], places=[dict(
            id="h1", name="Hotel Ring", name_local="Hotel Ring", area="vienna", price="€294 for 3 nights",
        )])
    msg_price = str(bad_price.value)
    assert "price must be an object {amount?, currency?, note?, source?, ...}, got string" in msg_price
    assert "Expected shape for plan.places.*" in msg_price

    # Following the guidance in one edit passes both bookings and places.
    draft = service.propose(
        "local", ctx_id=turn["ctx_id"], base_version=turn["base_version"],
        places=[dict(id="h1", name="Hotel Ring", name_local="Hotel Ring", area="vienna",
                     price=dict(amount=294, currency="EUR", note="3 nights, room only"), notes="Unbooked")],
        bookings=[dict(id="bk-1", date="2027-04-02", kind="train", what="Railjet", subject=["p1"],
                       status="to_buy", why_now="Advance fares sell out", where=["Operator website"])],
    )
    assert draft["status"] == "proposed"


def test_e4_state_day_handles_in_range_uncreated_day_and_refuses_out_of_range(repo_service):
    service, _ = repo_service
    skeleton = deepcopy(paris_plan())
    skeleton["days"] = []
    _seed_trip(service, skeleton)

    # In-range date with no day entry yet returns exists=False with fillable template (no misleading error).
    missing = service.state("local", "day", "2027-03-16")
    assert missing["exists"] is False and missing["json"] is None
    assert missing["template"]["date"] == "2027-03-16" and missing["template"]["area"] == "paris"
    assert "propose(days=[day])" in missing["text"] and "2027-03-12..2027-03-16" in missing["text"]

    # Using the returned template creates the day in one call.
    turn = service.turn("local", "补上 3 月 16 日", scenario="plan")
    day_obj = dict(missing["template"], title="Paris -> London", notes="Eurostar €76")
    draft = service.propose("local", ctx_id=turn["ctx_id"], base_version=turn["base_version"], days=[day_obj])
    service.commit("local", draft["draft_id"], accept_unverified=True)
    assert service.state("local", "day", "2027-03-16")["json"]["title"] == "Paris -> London"

    # Date outside [start, end] still raises Unknown trip date.
    with pytest.raises(ValueError, match="Unknown trip date"):
        service.state("local", "day", "2027-04-01")


def test_e4_solo_speaker_user_refused_with_hint_and_cross_trip_speaker_validation(repo_service):
    service, _ = repo_service
    solo_paris = paris_plan()
    vienna_bob = deepcopy(vienna_plan())
    vienna_bob["people"] = [dict(id="bob", name="Bob"), dict(id="carol", name="Carol")]
    _seed_trip(service, solo_paris)
    _seed_trip(service, vienna_bob)
    assert service.current_trip("local") == "2027-04-vienna"

    # Multi-person trip rejects generic speaker='user' and lists all people.
    with pytest.raises(ValueError, match=r"speaker: unknown person 'user'.*bob \(Bob\).*carol \(Carol\)"):
        service.turn("local", "看看维也纳日程", scenario="status", speaker="user")

    # Switching from 2-person Vienna to solo Paris with speaker='user' validates against target Paris, rejects
    # generic 'user' with an actionable hint naming p1, and rolls back cleanly without switching.
    with pytest.raises(ValueError, match=r"speaker: unknown person 'user'.*p1 \(Traveler\).*pass speaker='p1'"):
        service.turn("local", "2027 年 3 月 16 日巴黎去伦敦火车多少钱？", scenario="quick", speaker="user")
    assert service.current_trip("local") == "2027-04-vienna"

    # Following the hint (speaker='p1') succeeds in one retry and records exact speaker='p1'.
    switched = service.turn("local", "2027 年 3 月 16 日巴黎去伦敦火车多少钱？", scenario="quick", speaker="p1")
    assert service.current_trip("local") == "2027-03-paris"
    ev_paris = service.store.get("events", "local", switched["receipt"]["event_id"])
    assert ev_paris["received"]["speaker"] == "p1"

    # Solo trip strictly rejects generic 'user'/'用户' and non-user roles ('agent', 'stranger').
    for bad_speaker in ("user", "用户", "agent", "stranger"):
        with pytest.raises(ValueError, match=r"speaker: unknown person.*p1 \(Traveler\).*pass speaker='p1'"):
            service.turn("local", "改一下计划", scenario="plan", speaker=bad_speaker)

    # Explicit switch back to Vienna with speaker='Bob' validates against target Vienna (not old Paris).
    back = service.turn("local", "看看维也纳", trip="2027-04-vienna", speaker="Bob", scenario="status")
    assert service.current_trip("local") == "2027-04-vienna"
    ev_vienna = service.store.get("events", "local", back["receipt"]["event_id"])
    assert ev_vienna["received"]["speaker"] == "bob"

    # Explicit switch with unknown speaker on target rolls back cleanly without switching.
    with pytest.raises(ValueError, match="speaker: unknown person 'Stranger'"):
        service.turn("local", "切巴黎", trip="2027-03-paris", speaker="Stranger", scenario="status")
    assert service.current_trip("local") == "2027-04-vienna"


# --- 5. Regressions from PR #24 round-2 review (COMPARE_PHRASE/K6, EXPLICIT_SWITCH, R2-3 variants, D-49 speaker) ----

@pytest.mark.parametrize("two_trips", [True, False])
@pytest.mark.parametrize("claim", [
    "参考价：Danube Hotel（维也纳）2027-04-02—05 3 晚：€210",
    "Danube Hotel（维也纳）04-02—05 参考价 €210",
    "对比 Booking：Belvedere Hotel（维也纳）2027-04-02—05 3 晚：€220",
    "Compared to direct: Danube Hotel (Vienna) 2027-04-02 to 04-05 €210",
    "Similar to Hotel A: Danube Hotel (Vienna) 2027-04-02..05 €210",
    "Hotel in Ljubljana €120",
    "Hotel in Bratislava €95",
])
def test_r2_1_compare_and_reference_fares_still_deferred_under_k6(repo_service, two_trips, claim):
    service, _ = repo_service
    if two_trips:
        _seed_trip(service, vienna_plan())
    _seed_trip(service, paris_plan())
    assert service.current_trip("local") == "2027-03-paris"

    fare = asyncio.run(service.query("local", "web_evidence", dict(
        type="fare", read_from="page", url="https://example.com/vienna-ref", quote="EUR 210", claim=claim,
    )))
    assert fare["status"] == "sourced" and fare["stored_in_trip"] is None
    assert service.store.all("evidence", "local") == []


def test_r2_1_local_fare_with_per_night_and_zone_1_2_is_not_falsely_deferred(repo_service):
    service, _ = repo_service
    _seed_trip(service, paris_plan())
    fare = asyncio.run(service.query("local", "web_evidence", dict(
        type="fare", read_from="page", url="https://example.com/local", quote="EUR 120",
        claim="Boutique Hotel near Montmartre €120 per night, Day ticket Zone 1-2 €8.00",
    )))
    assert fare["status"] == "sourced" and "stored_in_trip" not in fare
    assert len(service.store.all("evidence", "local")) == 1


@pytest.mark.parametrize("text", [
    "帮我对比维也纳 2027-04-02 到 04-05 这三家酒店的性价比",
    "维也纳 2027-04-02—05 的酒店，对比一下这两家哪个好",
    "帮我对比一下 2027-04-vienna 的三家酒店",
    "参考一下维也纳 2027-04-02—05 的酒店价格",
    "这次维也纳 2027-04-02—05 的酒店，帮我对比一下三家",
    "维也纳 2027-04-02 酒店价格，和 Booking 比一下",
    "Compare these three Vienna hotels for 2027-04-02 to 04-05",
])
def test_r2_1_compare_turns_auto_switch_and_followup_save_stays_on_target(repo_service, text):
    service, _ = repo_service
    _seed_trip(service, vienna_plan())
    _seed_trip(service, paris_plan())
    assert service.current_trip("local") == "2027-03-paris"

    t1 = service.turn("local", text, scenario="compare")
    assert service.current_trip("local") == "2027-04-vienna"
    assert t1["trip_match"]["status"] == "switched" and t1["trip_match"]["auto_switch"] is True

    # Follow-up save stays on Vienna without asking or flipping back to Paris.
    t2 = service.turn("local", "把你刚才报的价都存进行程里。", scenario="plan")
    assert service.current_trip("local") == "2027-04-vienna" and "trip_match" not in t2


@pytest.mark.parametrize("text", [
    "维也纳酒店参考价大概多少？",
    "参考一下这趟酒店的大概预算",
    "参考上次巴黎 2027-03-14 那家酒店的标准，这次也找含早的",
])
def test_r2_1_current_trip_reference_queries_stay_in_current_trip(repo_service, text):
    service, _ = repo_service
    _seed_trip(service, paris_plan())
    _seed_trip(service, vienna_plan())
    assert service.current_trip("local") == "2027-04-vienna"

    res = service.turn("local", text, scenario="plan")
    assert service.current_trip("local") == "2027-04-vienna"
    assert "trip_match" not in res


@pytest.mark.parametrize("text", [
    "切回巴黎那趟",
    "切到巴黎行程",
    "切换到巴黎",
    "回到巴黎行程",
    "把这条存进巴黎那趟",
    "Switch to the Paris trip",
    "Go back to Paris",
    "切回巴黎 3 月 16 日那趟",
    "存进 03-16 巴黎那趟",
    "切到 2027-03-14 那趟",
    "从维也纳切回巴黎",
    "从维也纳切到 2027-03-paris",
    "Switch from Vienna back to Paris",
    "From Vienna, switch to Paris",
    "把巴黎那趟切回来",
])
def test_r2_2_explicit_switch_auto_switches_including_city_only_and_from_to(repo_service, text):
    service, _ = repo_service
    _seed_trip(service, paris_plan())
    _seed_trip(service, vienna_plan())
    assert service.current_trip("local") == "2027-04-vienna"

    res = service.turn("local", text, scenario="plan")
    assert service.current_trip("local") == "2027-03-paris"
    assert res["trip_match"]["status"] == "switched" and res["trip_match"]["auto_switch"] is True


def test_r2_2_explicit_switch_with_record_writes_into_target_trip(repo_service):
    service, repo = repo_service
    _seed_trip(service, paris_plan())
    _seed_trip(service, vienna_plan())
    assert service.current_trip("local") == "2027-04-vienna"

    res = service.turn(
        "local",
        "把这条存进巴黎那趟",
        scenario="plan",
        record=dict(items=[dict(
            kind="preference", key="train_window", quote="把这条存进巴黎那趟",
            text="巴黎火车靠窗座", subject=["p1"], strength="prefer",
            source=dict(event="this", basis="user_explicit"),
        )]),
    )
    assert service.current_trip("local") == "2027-03-paris"
    assert len(res["recorded"]["changed"]) == 1
    service.committer.flush(push=False)
    paris_items = list((repo.root / "trips/2027-03-paris/ledger/items").glob("*.yaml"))
    vienna_items = list((repo.root / "trips/2027-04-vienna/ledger/items").glob("*.yaml")) if (repo.root / "trips/2027-04-vienna/ledger/items").exists() else []
    assert len(paris_items) == 1 and vienna_items == []


def test_r2_2_explicit_switch_tie_no_target_unknown_and_negated(repo_service):
    service, _ = repo_service
    _seed_trip(service, paris_plan())
    sep_paris = deepcopy(paris_plan())
    sep_paris.update(
        id="2027-09-paris", title="Paris Sep", start="2027-09-10", end="2027-09-14",
        days=[dict(date="2027-09-10", title="Arrive", area="paris")],
    )
    _seed_trip(service, sep_paris)
    _seed_trip(service, vienna_plan())
    assert service.current_trip("local") == "2027-04-vienna"

    # Two Paris trips tie -> ambiguous listing both, never silently swallowed.
    tie = service.turn("local", "从维也纳切回巴黎", scenario="plan")
    assert service.current_trip("local") == "2027-04-vienna"
    assert tie["trip_match"]["status"] == "ambiguous"
    assert set(tie["trip_match"]["matched"]) == {"2027-03-paris", "2027-09-paris"}

    # Tie including current trip with recent_matched_current=True is NOT silently swallowed on explicit switch.
    service.turn("local", "切三月巴黎", trip="2027-03-paris", scenario="status")
    tie_cur = service.turn("local", "切到巴黎行程", scenario="plan")
    assert tie_cur["trip_match"]["status"] == "ambiguous"

    # Explicit switch with no target in multi-trip repo lists all trips instead of staying silent.
    no_target = service.turn("local", "切回另一趟", scenario="status")
    assert no_target["trip_match"]["status"] == "ambiguous"

    # Explicit switch naming a city with no stored trip returns status='none'.
    missing = service.turn("local", "从维也纳切到里斯本", scenario="plan")
    assert missing["trip_match"]["status"] == "none"

    # Negated switch verb stays in current trip.
    negated = service.turn("local", "不要切回维也纳那趟，留在巴黎", scenario="plan")
    assert service.current_trip("local") == "2027-03-paris"


@pytest.mark.parametrize("text", [
    "2027 年 3 月在巴黎住的那家酒店挺安静的，我们也找类似风格的",
    "巴黎 2027-03-14 住的那家酒店早餐很好，希望酒店也含早",
    "My Paris hotel on 2027-03-14 was great, I'd love a similar vibe.",
    "Like the hotel in Paris in March 2027, I want something quiet.",
    "Remember the 2027-03-paris hotel? Find a quiet one with breakfast.",
    "Compared to our March 2027 Paris hotel, I'd like something closer to the station.",
    "像 2027 年 3 月在巴黎住的那家一样，帮我找一家安静的酒店",
    "2027-03-14 在巴黎机场买的欧铁通票，现在还能用吗",
    "Today is 2027-03-14 in Paris. Check Schönbrunn Palace hours.",
])
def test_r2_3_non_author_retrospective_and_framing_variants_stay_in_current(repo_service, text):
    service, _ = repo_service
    _seed_trip(service, paris_plan())
    _seed_trip(service, vienna_plan())
    assert service.current_trip("local") == "2027-04-vienna"

    res = service.turn("local", text, scenario="plan")
    assert service.current_trip("local") == "2027-04-vienna"
    assert "trip_match" not in res


def test_r2_4_d49_solo_speaker_user_cannot_impersonate_locks_settings_or_rewrite_raw_log(repo_service):
    service, repo = repo_service
    solo = dict(
        id="2027-03-paris", title="Paris", start="2027-03-12", end="2027-03-16", timezone="Europe/Paris",
        areas=["paris"], people=[dict(id="alice", name="Alice")],
        bookings=[dict(id="bk-1", date="2027-03-12", kind="ticket", what="Louvre", subject=["alice"], status="on_site")],
        days=[dict(date="2027-03-12", title="Day 1", area="paris",
                   plans=[dict(name="A", tracks=[dict(subject=["alice"], blocks=[dict(
                       id="d1-b1", start="09:00", end="11:00", kind="visit", text="Louvre", booking="bk-1")])])])],
    )
    _seed_trip(service, solo)
    t_lock = service.turn("local", "09:00 卢浮宫门票定了：现场买。", nature="user_verbatim", native_ref="m:1", speaker="alice", scenario="plan")
    d_lock = service.propose("local", ctx_id=t_lock["ctx_id"], base_version=t_lock["base_version"], changes=dict(
        decisions=[dict(question="卢浮宫门票", options=["09:00"], choice="09:00", decided_by="user", must=True, subject=["alice"],
                        source=dict(event=t_lock["receipt"]["event_id"], basis="user_explicit"),
                        locked_paths={"/blocks/d1-b1": locks.pointer(service.state("local")["plan"], "/blocks/d1-b1")})]))
    service.commit("local", d_lock["draft_id"], accept_unverified=True)
    events_before = len(service.store.all("events", "local"))

    # 1. Committed solo trip: 'user' and '用户' cannot replace lock, withdraw lock, submit booking reports, or change save_mode.
    for bad_speaker in ("user", "用户"):
        with pytest.raises(ValueError, match=r"speaker: unknown person.*alice \(Alice\).*pass speaker='alice'"):
            service.turn("local", "09:00 卢浮宫门票改成已经买好，定了。", speaker=bad_speaker, scenario="plan")
        with pytest.raises(ValueError, match=r"speaker: unknown person.*alice \(Alice\).*pass speaker='alice'"):
            service.turn("local", "取消 09:00 卢浮宫的安排。", speaker=bad_speaker, scenario="plan")
        with pytest.raises(ValueError, match=r"speaker: unknown person.*alice \(Alice\).*pass speaker='alice'"):
            service.turn("local", "改成谨慎模式", speaker=bad_speaker, scenario="plan", record=dict(items=[dict(
                kind="setting", key="save_mode", value="cautious", quote="改成谨慎模式", text="谨慎模式",
                subject=["*"], strength="must", source=dict(event="this", basis="user_explicit"),
            )]))
    assert len(service.store.all("events", "local")) == events_before
    assert service.state("local")["plan"]["bookings"][0]["status"] == "on_site"
    active_decs = [d for d in service.store.all("decisions", "local") if d.get("status") == "active"]
    assert len(active_decs) == 1

    # 2. Omitting speaker allows non-locking reads, while Ledger still blocks lock replacement & withdrawal.
    t_anon = service.turn("local", "09:00 卢浮宫门票改成已经买好，定了。", scenario="plan")
    cand = deepcopy(service.state("local")["plan"])
    cand["bookings"][0]["status"] = "bought"
    with pytest.raises(ValueError, match=r"not admitted \(speaker\)"):
        service.propose("local", ctx_id=t_anon["ctx_id"], base_version=t_anon["base_version"], plan=cand, changes=dict(
            decisions=[dict(question="卢浮宫门票", options=["09:00"], choice="09:00", decided_by="user", must=True, subject=["alice"],
                            source=dict(event=t_anon["receipt"]["event_id"], basis="user_explicit"),
                            locked_paths={"/blocks/d1-b1": locks.pointer(cand, "/blocks/d1-b1")})]))
    t_anon_wd = service.turn("local", "取消 09:00 卢浮宫的安排。", scenario="plan")
    with pytest.raises(ValueError, match="only the user's own message"):
        service.propose("local", ctx_id=t_anon_wd["ctx_id"], base_version=t_anon_wd["base_version"], changes=dict(
            withdraw=[dict(id=active_decs[0]["id"], reason="cancelled")]))

    # 3. Uncommitted brand-new trip (plan is None): speaker='user' is logged verbatim in raw/*.md (never rewritten to
    #    'alice'), save_mode stays not_in_effect, and Ledger.admit refuses lock admission on the first plan proposal.
    t_new = service.turn("local", "09:00 卢浮宫定了，改成谨慎模式。", new_trip="2027-05-lisbon", speaker="user", scenario="plan", record=dict(items=[dict(
        kind="setting", key="save_mode", value="cautious", quote="改成谨慎模式", text="谨慎模式",
        subject=["*"], strength="must", source=dict(event="this", basis="user_explicit"),
    )]))
    ev_new = service.store.get("events", "local", t_new["receipt"]["event_id"])
    assert ev_new["received"]["speaker"] == "user"
    assert t_new["recorded"].get("not_in_effect")
    service.committer.flush(push=False)
    raw_text = "\n".join(p.read_text(encoding="utf-8") for p in (repo.root / "trips/2027-05-lisbon/raw").rglob("*.md"))
    assert "user" in raw_text and "alice" not in raw_text

    lisbon = deepcopy(solo)
    lisbon.update(id="2027-05-lisbon", title="Lisbon", areas=["lisbon"])
    lisbon["days"][0]["area"] = "lisbon"
    with pytest.raises(ValueError, match=r"not admitted \(speaker\)"):
        service.propose("local", ctx_id=t_new["ctx_id"], base_version=0, plan=lisbon, changes=dict(
            decisions=[dict(question="卢浮宫门票", options=["09:00"], choice="09:00", decided_by="user", must=True, subject=["alice"],
                            source=dict(event=t_new["receipt"]["event_id"], basis="user_explicit"),
                            locked_paths={"/blocks/d1-b1": locks.pointer(lisbon, "/blocks/d1-b1")})]))


def test_k6_unplanned_trip_adopts_month_day_only_fare(repo_service):
    service, _ = repo_service
    _seed_trip(service, paris_plan())
    fare = asyncio.run(service.query("local", "web_evidence", dict(
        type="fare", read_from="page", url="https://example.com/april-stay", quote="EUR 210",
        claim="Danube Hotel 04-02—05 3 晚：€210",
    )))
    assert fare["status"] == "sourced" and fare["stored_in_trip"] is None
    opened = service.turn("local", "开四月维也纳行程", new_trip="2027-04-vienna", scenario="plan")
    assert opened["adopted_fares"] == [fare["evidence"]["id"]]
    assert len(service.store.all("evidence", "local")) == 1
