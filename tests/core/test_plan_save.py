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

from tripwright import trips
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
    assert validated.days[0].notes and validated.days[0].plans[0].tracks[0].blocks[0].start == "09:00"
    assert {"plan", "plan.days.*", "plan.days.*.plans.*", "plan.days.*.plans.*.tracks.*",
            "plan.days.*.plans.*.tracks.*.blocks.*"} <= set(blank["shapes"])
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
