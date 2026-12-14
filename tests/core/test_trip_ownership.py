"""Host-owned multi-trip switching and deterministic structured-date guards (D-35 Part B).

Verifies the four contracts:
1. Explicit `turn(trip=X)` / `turn(new_trip=X)` switches/opens X and stores into X; when >1 trips exist, every `turn`
   lists all trips (id, title, start, end, areas, current) near the top of the response (and `fit` preserves `trips`).
2. Without `trip=`, writes carrying structured full dates (`propose` `plan.start`/`plan.end` / `days[].date` /
   `bookings[].date`, or `fare` claims with an explicit 4-digit year) outside the current trip and inside another stored
   trip Y are refused (plans) or staged in memory (fares) naming Y and `turn(trip="<Y>")`; switching to Y adopts staged
   fares automatically. Yearless or undated claims are never guessed and are stored in the current trip.
3. Free-form message text NEVER switches the active trip: every non-switch and switch probe sentence from all three
   PR #24 review rounds leaves `current_trip` unchanged and writes any `record` into the current trip.
4. Server instructions (<= 2048 chars) and MCP tools JSON (<= 20,000 bytes) remain within caps, with zero model calls.

All tests below use invented 2027 London, Paris, Vienna, Munich and Lisbon trips only.
"""
from __future__ import annotations

import ast
import asyncio
import json
import time
from copy import deepcopy
from datetime import date as Date
from pathlib import Path

import pytest

from tripwright import fit, trips
from tripwright.adapters.mcp import create_server
from tripwright.agents import server_instructions
from tripwright.repo.files import check as check_repo
from tripwright.repo.workspace import init as init_repo
from tripwright.service import Tripwright
from tripwright.storage import Store


def paris_plan() -> dict:
    return dict(
        id="2027-03-paris", title="London-Paris 2027-03-12 to 03-16",
        start="2027-03-12", end="2027-03-16", timezone="Europe/Paris",
        areas=["paris"], people=[dict(id="p1", name="Traveler")],
        days=[
            dict(date="2027-03-12", title="London -> Paris", area="paris", notes="Outbound fares"),
            dict(date="2027-03-16", title="Paris -> London", area="paris", notes="Return fares"),
        ],
    )


def vienna_plan(tid: str = "2027-04-vienna", title: str = "Vienna 2027-04-02 to 04-05",
                people: list[dict] | None = None) -> dict:
    return dict(
        id=tid, title=title,
        start="2027-04-02", end="2027-04-05", timezone="Europe/Vienna",
        areas=["vienna"], people=people or [dict(id="p1", name="Traveler")],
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


# --- Contract 1: Multi-trip listing & explicit trip= / new_trip= obedience ------------------------------------------

def test_turn_lists_all_trips_only_when_more_than_one_exists_and_fit_keeps_it(repo_service):
    service, _ = repo_service
    _seed_trip(service, paris_plan())

    # Single-trip repository: turn does not bloat output with `trips`, while state(view="trips") lists it.
    single_turn = service.turn("local", "看看 3 月 12 日的行程", scenario="status")
    assert "trips" not in single_turn
    assert [t["id"] for t in service.state("local", "trips")["trips"]] == ["2027-03-paris"]

    # Add a second trip: every turn now lists all trips with id, title, start, end, areas, current.
    _seed_trip(service, vienna_plan())
    multi_turn = service.turn("local", "看看行程", scenario="status")
    assert "trips" in multi_turn
    by_id = {t["id"]: t for t in multi_turn["trips"]}
    assert set(by_id) == {"2027-03-paris", "2027-04-vienna"}
    assert by_id["2027-03-paris"]["current"] is False
    assert by_id["2027-03-paris"]["start"] == "2027-03-12" and by_id["2027-03-paris"]["end"] == "2027-03-16"
    assert by_id["2027-03-paris"]["areas"] == ["paris"] and by_id["2027-03-paris"]["title"]
    assert by_id["2027-04-vienna"]["current"] is True
    assert by_id["2027-04-vienna"]["start"] == "2027-04-02" and by_id["2027-04-vienna"]["end"] == "2027-04-05"
    assert by_id["2027-04-vienna"]["areas"] == ["vienna"]
    # `trips` sits near the top of the response and `fit` preserves it under tight budgets.
    assert list(multi_turn).index("trips") <= 6
    bloated = dict(multi_turn, noise=[f"item-{i}-" + "x" * 120 for i in range(400)])
    trimmed = fit.fit("turn", bloated, budget=4_000)
    assert len(trimmed["trips"]) == 2


def test_explicit_trip_param_switches_and_stores_into_target_and_validates_target_people(repo_service):
    service, repo = repo_service
    _seed_trip(service, paris_plan())
    _seed_trip(service, vienna_plan(people=[dict(id="bob", name="Bob"), dict(id="carol", name="Carol")]))
    assert service.current_trip("local") == "2027-04-vienna"

    # Explicit trip=X switches to Paris and stores record + plan patch into Paris (0 in Vienna).
    t_paris = service.turn(
        "local", "把巴黎酒店要求记下来", trip="2027-03-paris", speaker="p1", scenario="plan",
        record=dict(items=[dict(
            kind="preference", key="paris_quiet", quote="巴黎酒店要求", text="Prefer quiet street",
            subject=["p1"], strength="prefer", source=dict(event="this", basis="user_explicit"),
        )]),
    )
    assert service.current_trip("local") == "2027-03-paris"
    assert any(t["id"] == "2027-03-paris" and t["current"] for t in t_paris["trips"])
    d = service.propose("local", ctx_id=t_paris["ctx_id"], base_version=t_paris["base_version"], days=[dict(
        date="2027-03-14", title="Louvre day", area="paris", plans=[], notes="Museum €22",
    )])
    service.commit("local", d["draft_id"], accept_unverified=True)
    service.committer.flush(push=False)
    assert (repo.root / "trips/2027-03-paris/plan/days/2027-03-14.yaml").is_file()
    assert not (repo.root / "trips/2027-04-vienna/plan/days/2027-03-14.yaml").exists()
    assert check_repo(repo)["ok"] is True

    # Switching back to Vienna validates speaker against Vienna's people (Bob passes; user/p1 rolls back cleanly).
    with pytest.raises(ValueError, match=r"speaker: unknown person 'user'.*bob \(Bob\)"):
        service.turn("local", "Check Vienna", trip="2027-04-vienna", speaker="user", scenario="status")
    assert service.current_trip("local") == "2027-03-paris"  # transaction rolled back

    t_vienna = service.turn("local", "Check Vienna", trip="2027-04-vienna", speaker="Bob", subject=["Bob"], scenario="status")
    assert service.current_trip("local") == "2027-04-vienna"
    assert service.store.get("events", "local", t_vienna["receipt"]["event_id"])["received"]["speaker"] == "bob"

    # Passing current trip ID again is a clean no-op; passing conflicting trip & new_trip raises.
    service.turn("local", "Stay on Vienna", trip="2027-04-vienna", scenario="status")
    assert service.current_trip("local") == "2027-04-vienna"
    with pytest.raises(ValueError, match="not two different trip IDs"):
        service.turn("local", "Conflict", trip="2027-03-paris", new_trip="2027-04-vienna")


def test_explicit_new_trip_is_obeyed_without_overlap_guessing(repo_service):
    service, _ = repo_service
    _seed_trip(service, paris_plan())
    # Host explicitly requests a separate overlapping trip: server obeys without regex/city overlap refusal.
    t = service.turn("local", "Open side trip", new_trip="2027-03-side", scenario="plan")
    assert service.current_trip("local") == "2027-03-side"
    side = dict(
        id="2027-03-side", title="Side trip", start="2027-03-12", end="2027-03-16",
        timezone="Europe/Paris", areas=["paris"], people=[dict(id="p1", name="Traveler")],
        days=[dict(date="2027-03-14", title="Side day", area="paris")],
    )
    d = service.propose("local", ctx_id=t["ctx_id"], base_version=t["base_version"], plan=side)
    service.commit("local", d["draft_id"], accept_unverified=True)
    assert len(service.state("local", "trips")["trips"]) == 2


# --- Contract 2: Structured-date guard for plans and full-date fares (and no guessing on yearless/undated) ----------

def test_propose_days_plan_and_bookings_refused_when_date_falls_in_another_trip(repo_service):
    service, _ = repo_service
    _seed_trip(service, vienna_plan())
    _seed_trip(service, paris_plan())
    assert service.current_trip("local") == "2027-03-paris"

    # 1. Partial days patch with a Vienna date while active trip is Paris (zh & en).
    t_zh = service.turn("local", "保存维也纳日程", scenario="plan")
    with pytest.raises(ValueError) as exc_days:
        service.propose("local", ctx_id=t_zh["ctx_id"], base_version=t_zh["base_version"], days=[dict(
            date="2027-04-02", title="Vienna Day 1", area="vienna", plans=[], notes="Hotel €210",
        )])
    assert "2027-04-vienna" in str(exc_days.value) and 'turn(trip="2027-04-vienna")' in str(exc_days.value)

    t_en = service.turn("local", "Save Vienna day", scenario="plan")
    with pytest.raises(ValueError) as exc_en:
        service.propose("local", ctx_id=t_en["ctx_id"], base_version=t_en["base_version"], days=[dict(
            date="2027-04-03", title="Vienna Day 2", area="vienna", plans=[],
        )])
    assert "2027-04-vienna" in str(exc_en.value) and 'turn(trip="2027-04-vienna")' in str(exc_en.value)

    # 2. Full plan overwrite carrying Vienna dates even if plan.id matches current Paris.
    overwrite = dict(
        id="2027-03-paris", title="Vienna", start="2027-04-02", end="2027-04-05",
        timezone="Europe/Vienna", areas=["vienna"], people=[dict(id="p1", name="Traveler")],
        days=[dict(date="2027-04-02", title="Vienna", area="vienna")],
    )
    with pytest.raises(ValueError) as exc_plan:
        service.propose("local", ctx_id=t_zh["ctx_id"], base_version=t_zh["base_version"], plan=overwrite)
    assert "2027-04-vienna" in str(exc_plan.value) and 'turn(trip="2027-04-vienna")' in str(exc_plan.value)

    # 3. Booking patch carrying a Vienna date.
    with pytest.raises(ValueError) as exc_bk:
        service.propose("local", ctx_id=t_zh["ctx_id"], base_version=t_zh["base_version"], bookings=[dict(
            id="bk-v", date="2027-04-02", kind="hotel", what="Danube Hotel", subject=["p1"], status="on_site",
        )])
    assert "2027-04-vienna" in str(exc_bk.value) and 'turn(trip="2027-04-vienna")' in str(exc_bk.value)

    # 4. Extending current Paris trip to 2027-03-17 (falls in NO other trip) is allowed.
    extended = deepcopy(paris_plan())
    extended["end"] = "2027-03-17"
    extended["days"].append(dict(date="2027-03-17", title="Extra day", area="paris"))
    draft = service.propose("local", ctx_id=t_zh["ctx_id"], base_version=t_zh["base_version"], plan=extended)
    assert draft["status"] == "proposed"

    # 5. Uncommitted new trip with explicit YYYY-MM (2027-05-lisbon) refuses a Paris date in propose(plan=...).
    t_lis = service.turn("local", "Open Lisbon", new_trip="2027-05-lisbon", scenario="plan")
    wrong_lis = dict(
        id="2027-05-lisbon", title="Lisbon", start="2027-03-12", end="2027-03-16",
        timezone="Europe/Lisbon", areas=["lisbon"], people=[dict(id="p1", name="Traveler")],
        days=[dict(date="2027-03-14", title="Wrong date", area="lisbon")],
    )
    with pytest.raises(ValueError) as exc_lis:
        service.propose("local", ctx_id=t_lis["ctx_id"], base_version=0, plan=wrong_lis)
    assert "2027-03-paris" in str(exc_lis.value) and 'turn(trip="2027-03-paris")' in str(exc_lis.value)


def test_propose_checks_plan_start_end_and_ignores_due_and_fare_dates(repo_service):
    service, _ = repo_service
    _seed_trip(service, vienna_plan())
    _seed_trip(service, paris_plan())
    assert service.current_trip("local") == "2027-03-paris"

    t_paris = service.turn("local", "更新行程与票价", scenario="plan")

    # 1. Full plan with days=[] whose start/end falls in Vienna is refused.
    empty_days_wrong_span = dict(
        id="2027-03-paris", title="Vienna", start="2027-04-02", end="2027-04-05",
        timezone="Europe/Paris", areas=["paris"], people=[dict(id="p1", name="Traveler")],
        days=[],
    )
    with pytest.raises(ValueError) as exc_span:
        service.propose("local", ctx_id=t_paris["ctx_id"], base_version=t_paris["base_version"], plan=empty_days_wrong_span)
    assert "2027-04-vienna" in str(exc_span.value) and 'turn(trip="2027-04-vienna")' in str(exc_span.value)

    # 2. Booking payment deadline (`due`) falling in another trip is NOT a travel date and remains allowed.
    t_vienna = service.turn("local", "切到维也纳", trip="2027-04-vienna", scenario="plan")
    vienna_booking_with_paris_due = dict(
        id="bk-v-due", date="2027-04-02", due="2027-03-15", kind="hotel", what="Danube Hotel",
        subject=["p1"], status="to_book", why_now="Free cancellation closes 2027-03-15",
    )
    ok_due = service.propose("local", ctx_id=t_vienna["ctx_id"], base_version=t_vienna["base_version"],
                             bookings=[vienna_booking_with_paris_due])
    assert ok_due["status"] == "proposed"

    # 3. bookings[].fares[].date is NOT extracted by structured_dates()/plan_dates(): a purchase date falling in
    #    another trip must bypass the date guard and reach fare-holder validation instead of suggesting a trip switch.
    vienna_booking_with_paris_fare_date = dict(
        id="bk-v-concert", date="2027-04-03", kind="tickets", what="Concert", subject=["p1"], status="booked",
        fares=[dict(
            id="fare-v1", segment="Concert", ticket="Standard", subject=["p1"],
            amount_per_person=65.0, currency="EUR", date="2027-03-14",
        )],
    )
    assert trips.structured_dates([vienna_booking_with_paris_fare_date]) == [Date(2027, 4, 3)]
    assert trips.plan_dates(bookings=[vienna_booking_with_paris_fare_date]) == [Date(2027, 4, 3)]

    ok_fare_patch = service.propose("local", ctx_id=t_vienna["ctx_id"], base_version=t_vienna["base_version"],
                                    bookings=[vienna_booking_with_paris_fare_date])
    assert ok_fare_patch["status"] == "proposed"

    plan_with_paris_fare_date = deepcopy(vienna_plan())
    plan_with_paris_fare_date["days"].append(dict(
        date="2027-04-03", title="Concert day", area="vienna",
        plans=[dict(
            id="cand-1", name="Main",
            tracks=[dict(
                subject=["p1"],
                blocks=[dict(
                    id="blk-concert", kind="visit", text="Evening concert",
                    start="19:30", end="21:30", certainty="fixed",
                    booking="bk-v-concert", fare="fare-v1",
                )],
            )],
        )],
    ))
    plan_with_paris_fare_date["bookings"] = [vienna_booking_with_paris_fare_date]
    rej_plan = service.propose("local", ctx_id=t_vienna["ctx_id"], base_version=t_vienna["base_version"],
                               plan=plan_with_paris_fare_date)
    assert rej_plan["status"] == "rejected"
    assert any(c["id"] == "fare-holder:blk-concert" for c in rej_plan["checks"]["conflicts"])

    # 4. Uncommitted new trip (2027-05-lisbon) with days=[] whose start/end falls in Vienna is refused,
    #    while start/end in 2027-05 passes.
    t_lis = service.turn("local", "Open Lisbon", new_trip="2027-05-lisbon", scenario="plan")
    lis_wrong_span = dict(
        id="2027-05-lisbon", title="Lisbon", start="2027-04-02", end="2027-04-05",
        timezone="Europe/Lisbon", areas=["lisbon"], people=[dict(id="p1", name="Traveler")],
        days=[],
    )
    with pytest.raises(ValueError) as exc_lis_span:
        service.propose("local", ctx_id=t_lis["ctx_id"], base_version=0, plan=lis_wrong_span)
    assert "2027-04-vienna" in str(exc_lis_span.value) and 'turn(trip="2027-04-vienna")' in str(exc_lis_span.value)

    lis_ok_span = dict(lis_wrong_span, start="2027-05-01", end="2027-05-04")
    ok_lis = service.propose("local", ctx_id=t_lis["ctx_id"], base_version=0, plan=lis_ok_span)
    assert ok_lis["status"] == "proposed"


def test_propose_lists_all_matching_other_trips_when_multiple_cover_date(repo_service):
    service, _ = repo_service
    _seed_trip(service, vienna_plan("2027-04-vienna-a", "Vienna A"))
    _seed_trip(service, vienna_plan("2027-04-vienna-b", "Vienna B"))
    _seed_trip(service, paris_plan())
    t = service.turn("local", "Save Vienna", scenario="plan")
    with pytest.raises(ValueError) as exc:
        service.propose("local", ctx_id=t["ctx_id"], base_version=t["base_version"], days=[dict(
            date="2027-04-03", title="Day 2", area="vienna", plans=[],
        )])
    msg = str(exc.value)
    assert "2027-04-vienna-a" in msg and "2027-04-vienna-b" in msg and 'turn(trip="<ID>")' in msg


@pytest.mark.parametrize("claim", [
    "Danube Hotel（维也纳）2027-04-02—05 3 晚：€210",
    "参考价：Danube Hotel（维也纳）2027-04-02—05 3 晚：€210",
    "对比 Booking：Belvedere Hotel（维也纳）2027-04-02 至 04-05 €220",
    "Ringstrasse Hotel 2027年4月2日至5日 3晚：€240",
    "Hotel Sacher 2 Apr 2027 to 5 Apr 2027 EUR 320",
    "Danube Hotel Apr 2, 2027 €210 (free cancellation until 2027-03-15)",
    "Railjet 2027-04-02 09:30 €49",
    "Danube Hotel 2027/04/03 €195",
])
def test_full_date_fare_falling_in_another_trip_is_staged_and_adopted_on_switch(repo_service, claim):
    service, repo = repo_service
    _seed_trip(service, vienna_plan())
    _seed_trip(service, paris_plan())
    assert service.current_trip("local") == "2027-03-paris"

    res = asyncio.run(service.query("local", "web_evidence", dict(
        type="fare", read_from="page", url="https://example.com/vienna-hotel", quote="EUR 210", claim=claim,
    )))
    assert res["stored_in_trip"] is None
    assert res["trip_mismatch"]["status"] == "other"
    assert res["trip_mismatch"]["target"] == "2027-04-vienna"
    assert 'turn(trip="2027-04-vienna")' in res["notice"]
    assert len(service.store.all("evidence", "local")) == 0
    service.committer.flush(push=False)
    assert not list((repo.root / "trips/2027-03-paris/evidence").rglob("*.yaml")) if (repo.root / "trips/2027-03-paris/evidence").exists() else True

    # Switching explicitly via turn(trip="2027-04-vienna") adopts the staged fare automatically.
    switched = service.turn("local", "切到维也纳", trip="2027-04-vienna", scenario="plan")
    assert switched["adopted_fares"] == [res["evidence"]["id"]]
    assert len(service.store.all("evidence", "local")) == 1
    service.committer.flush(push=False)
    vienna_ev = list((repo.root / "trips/2027-04-vienna/evidence").rglob("*.yaml"))
    assert len(vienna_ev) == 1
    assert check_repo(repo)["ok"] is True


def test_empty_trip_stages_other_trips_full_date_fare_and_restart_or_expiry_drops_pending(repo_service):
    service, repo = repo_service
    _seed_trip(service, paris_plan())
    service.turn("local", "Open Vienna", new_trip="2027-04-vienna", scenario="plan")
    assert service.current_trip("local") == "2027-04-vienna"

    # Empty Vienna trip receives a full-date Paris fare -> staged (0 in Vienna), adopted on switch to Paris.
    r1 = asyncio.run(service.query("local", "web_evidence", dict(
        type="fare", read_from="page", url="https://example.com/es1", quote="EUR 55",
        claim="Eurostar 巴黎→伦敦 2027-03-16 09:31 火车：€55",
    )))
    assert r1["stored_in_trip"] is None and r1["trip_mismatch"]["target"] == "2027-03-paris"
    assert len(service.store.all("evidence", "local")) == 0

    # Backdate pending fare past 12 hours -> expires and is not adopted.
    service.query_router.pending_fares["local"] = [
        (time.time() - 12 * 3600 - 10, rec) for _, rec in service.query_router.pending_fares["local"]
    ]
    sw = service.turn("local", "Switch to Paris", trip="2027-03-paris", scenario="plan")
    assert "adopted_fares" not in sw
    assert len(service.store.all("evidence", "local")) == 0


def test_pending_fares_survive_turn_transaction_rollback_and_adopt_on_retry(repo_service, monkeypatch):
    service, repo = repo_service
    lisbon = dict(
        id="2027-05-lisbon", title="Lisbon 2027-05-10 to 05-12",
        start="2027-05-10", end="2027-05-12", timezone="Europe/Lisbon",
        areas=["lisbon"], people=[dict(id="p1", name="Traveler")],
        days=[dict(date="2027-05-10", title="Arrive Lisbon", area="lisbon")],
    )
    _seed_trip(service, vienna_plan())
    _seed_trip(service, lisbon)
    _seed_trip(service, paris_plan())
    assert service.current_trip("local") == "2027-03-paris"

    # Stage one Vienna fare and one unrelated Lisbon fare while active trip is Paris.
    r_vienna = asyncio.run(service.query("local", "web_evidence", dict(
        type="fare", read_from="page", url="https://example.com/vienna-stay", quote="EUR 210",
        claim="Danube Hotel 2027-04-02 €210",
    )))
    r_lisbon = asyncio.run(service.query("local", "web_evidence", dict(
        type="fare", read_from="page", url="https://example.com/lisbon-stay", quote="EUR 160",
        claim="Alfama Hotel 2027-05-10 €160",
    )))
    assert r_vienna["stored_in_trip"] is None and r_lisbon["stored_in_trip"] is None
    before_pending = list(service.query_router.pending_fares["local"])
    assert [rec["id"] for _, rec in before_pending] == [r_vienna["evidence"]["id"], r_lisbon["evidence"]["id"]]

    # 1. Fail immediately after _take_matching_fares (inside events.receive): rollback must keep pending fares intact.
    def boom_receive(*args, **kwargs):
        raise RuntimeError("simulated events.receive failure")

    with monkeypatch.context() as mp:
        mp.setattr(service.events, "receive", boom_receive)
        with pytest.raises(RuntimeError, match="simulated events.receive failure"):
            service.turn("local", "切到维也纳", trip="2027-04-vienna", scenario="plan")

    assert service.current_trip("local") == "2027-03-paris"
    assert len(service.store.all("evidence", "local")) == 0
    assert service.query_router.pending_fares["local"] == before_pending

    # 2. Fail later in the transaction (inside present_pack after events.receive + outbox.add): still intact.
    def boom_pack(*args, **kwargs):
        raise RuntimeError("simulated present_pack failure")

    with monkeypatch.context() as mp:
        mp.setattr(service, "present_pack", boom_pack)
        with pytest.raises(RuntimeError, match="simulated present_pack failure"):
            service.turn("local", "切到维也纳", trip="2027-04-vienna", scenario="plan")

    assert service.current_trip("local") == "2027-03-paris"
    assert len(service.store.all("evidence", "local")) == 0
    assert service.query_router.pending_fares["local"] == before_pending

    # 3. Retry without fault: Vienna fare is adopted and dropped, while unrelated Lisbon fare stays pending.
    switched = service.turn("local", "切到维也纳", trip="2027-04-vienna", scenario="plan")
    assert service.current_trip("local") == "2027-04-vienna"
    assert switched["adopted_fares"] == [r_vienna["evidence"]["id"]]
    assert [rec["id"] for rec in service.store.all("evidence", "local")] == [r_vienna["evidence"]["id"]]
    assert [rec["id"] for _, rec in service.query_router.pending_fares["local"]] == [r_lisbon["evidence"]["id"]]
    service.committer.flush(push=False)
    assert len(list((repo.root / "trips/2027-04-vienna/evidence").rglob("*.yaml"))) == 1
    assert check_repo(repo)["ok"] is True


@pytest.mark.parametrize("claim", [
    "Danube Hotel（维也纳）04-02—05 3 晚：€210",
    "Belvedere Hotel（维也纳）4 月 2 日至 5 日 3 晚：€220",
    "Hotel Example（维也纳）Single Room：€199/晚",
    "Boutique Hotel near Montmartre €120 per night, Day ticket Zone 1-2 €8.00",
    "RER C to Versailles €4.20",
    "Lisbon Hotel 2027-05-10 €120",  # full date falls in NO other stored trip
    "Hotel Marais 2027-03-14 €150",  # full date inside current Paris trip
    "Flight Paris 2027-03-16 -> Vienna 2027-04-02 €99",  # touches current Paris trip
])
def test_yearless_undated_or_non_other_trip_fares_are_stored_without_guessing(repo_service, claim):
    service, _ = repo_service
    _seed_trip(service, vienna_plan())
    _seed_trip(service, paris_plan())
    assert service.current_trip("local") == "2027-03-paris"

    res = asyncio.run(service.query("local", "web_evidence", dict(
        type="fare", read_from="page", url="https://example.com/q", quote="EUR 120", claim=claim,
    )))
    assert "stored_in_trip" not in res
    assert "trip_mismatch" not in res
    assert len(service.store.all("evidence", "local")) == 1


def test_extract_full_dates_only_returns_explicit_four_digit_year_dates():
    assert trips.extract_full_dates("2027-04-02—05") == [Date(2027, 4, 2), Date(2027, 4, 5)]
    assert trips.extract_full_dates("2027年3月14日—16日") == [Date(2027, 3, 14), Date(2027, 3, 16)]
    assert trips.extract_full_dates("Eurostar 2027-03-16 09:30 €78") == [Date(2027, 3, 16)]
    assert trips.extract_full_dates("Fetched 2027-03-14T10:00:00Z; stay 2027-04-02") == [Date(2027, 4, 2)]
    assert trips.extract_full_dates("Hotel 2027-04-02, free cancellation until 2027-03-15") == [Date(2027, 4, 2)]
    assert trips.extract_full_dates("04-02—05 4月2日 Apr 2 2027-04") == []


# --- Contract 2b: Structured `date` and `place` on web_evidence(type="fare") (D-43) ---------------------------------

@pytest.mark.parametrize("claim", [
    "Vienna Tram 2027.04.02 - 3.15 EUR",
    "Vienna Tram 2027.04.02 — 3.15 €",
    "Vienna Tram 2027.04.02 - 12.25 CHF",
    "Vienna Tram 2027.04.02 - 8.20 元",
])
def test_structured_fare_date_fixes_dot_date_decimal_price_probe_and_omitted_matches_main(repo_service, claim):
    service, repo = repo_service
    _seed_trip(service, vienna_plan())
    _seed_trip(service, paris_plan())
    assert service.current_trip("local") == "2027-03-paris"

    # Without `date`: main fallback behavior (dot-separated date not parsed -> stored in current Paris trip).
    plain = asyncio.run(service.query("local", "web_evidence", dict(
        type="fare", read_from="page", url="https://example.com/tram-plain", quote="3.15 EUR", claim=claim,
    )))
    assert "trip_mismatch" not in plain and "stored_in_trip" not in plain
    assert len(service.store.all("evidence", "local")) == 1

    # With structured `date`: checks ONLY `date` (ignores `3.15` and claim text), stages off Paris, adopts into Vienna.
    structured = asyncio.run(service.query("local", "web_evidence", dict(
        type="fare", read_from="page", url="https://example.com/tram-dated", quote="3.15 EUR", claim=claim,
        date="2027-04-02",
    )))
    assert structured["stored_in_trip"] is None
    assert structured["trip_mismatch"]["status"] == "other"
    assert structured["trip_mismatch"]["target"] == "2027-04-vienna"
    assert structured["evidence"]["date"] == "2027-04-02"
    assert len(service.store.all("evidence", "local")) == 1  # Paris untouched

    switched = service.turn("local", "切到维也纳", trip="2027-04-vienna", scenario="plan")
    assert switched["adopted_fares"] == [structured["evidence"]["id"]]
    assert [r["id"] for r in service.store.all("evidence", "local")] == [structured["evidence"]["id"]]
    service.committer.flush(push=False)
    assert (repo.root / f"trips/2027-04-vienna/evidence/2027-04-02/{structured['evidence']['id']}.yaml").is_file()
    assert check_repo(repo)["ok"] is True


def test_structured_fare_date_fixes_chinese_fetch_prefix_and_lisbon_decimal_probes(repo_service):
    service, repo = repo_service
    _seed_trip(service, vienna_plan())
    _seed_trip(service, paris_plan())
    service.turn("local", "Open Lisbon", new_trip="2027-05-lisbon", scenario="plan")
    assert service.current_trip("local") == "2027-05-lisbon"

    # Probe 1b (Lisbon decimal price): both without and with structured `date="2027-05-10"` store cleanly in Lisbon.
    for idx, extra in enumerate(({}, dict(date="2027-05-10"))):
        res = asyncio.run(service.query("local", "web_evidence", dict(
            type="fare", read_from="page", url=f"https://example.com/lis-tram-{idx}", quote="4.02 EUR",
            claim="Lisbon Tram 2027.05.10 - 4.02 EUR", **extra,
        )))
        assert "trip_mismatch" not in res and "stored_in_trip" not in res

    # Probe 2a (Chinese "查价：2027-03-14，Alfama Hotel 5月10日 €160"):
    # Without `date`: main fallback sees 2027-03-14 and stages it for Paris.
    plain_cn = asyncio.run(service.query("local", "web_evidence", dict(
        type="fare", read_from="page", url="https://example.com/alfama-plain", quote="EUR 160",
        claim="查价：2027-03-14，Alfama Hotel 5月10日 €160",
    )))
    assert plain_cn["stored_in_trip"] is None and plain_cn["trip_mismatch"]["target"] == "2027-03-paris"

    # With structured `date="2027-05-10"` + `place="Lisbon"`: claim's "查价：2027-03-14" is completely ignored -> stored in Lisbon.
    fixed_cn = asyncio.run(service.query("local", "web_evidence", dict(
        type="fare", read_from="page", url="https://example.com/alfama-dated", quote="EUR 160",
        claim="查价：2027-03-14，Alfama Hotel 5月10日 €160", date="2027-05-10", place="Lisbon",
    )))
    assert "trip_mismatch" not in fixed_cn and "stored_in_trip" not in fixed_cn
    assert fixed_cn["evidence"]["date"] == "2027-05-10" and fixed_cn["evidence"]["place"] == "Lisbon"

    # Probe 2a variant with timezone ("查价：2027-03-14 10:00 CET Alfama Hotel 5月10日 €160"):
    # Without `date` stores in Lisbon (main); with `date="2027-05-10"` stores in Lisbon.
    for idx, extra in enumerate(({}, dict(date="2027-05-10", place="LIS"))):
        res = asyncio.run(service.query("local", "web_evidence", dict(
            type="fare", read_from="page", url=f"https://example.com/alfama-cet-{idx}", quote="EUR 160",
            claim="查价：2027-03-14 10:00 CET Alfama Hotel 5月10日 €160", **extra,
        )))
        assert "trip_mismatch" not in res and "stored_in_trip" not in res

    # Probe 2b ("2027-04-02 10:00 查理大桥门票 €20") while on Paris: both without `date` (main) and with `date="2027-04-02"`
    # stage for Vienna; and a Vienna fare whose claim carries Paris fetch date 2027-03-14 is staged for & adopted ONLY into Vienna.
    service.turn("local", "Back to Paris", trip="2027-03-paris", scenario="plan")
    service.query_router.pending_fares["local"] = []
    for idx, (claim, extra) in enumerate((
        ("2027-04-02 10:00 查理大桥门票 €20", {}),
        ("2027-04-02 10:00 查理大桥门票 €20", dict(date="2027-04-02")),
        ("查价：2027-03-14，Danube Hotel €210", dict(date="2027-04-02", place="Vienna")),
    )):
        staged = asyncio.run(service.query("local", "web_evidence", dict(
            type="fare", read_from="page", url=f"https://example.com/vienna-p2-{idx}", quote=f"EUR {20 + idx}",
            claim=claim, **extra,
        )))
        assert staged["stored_in_trip"] is None and staged["trip_mismatch"]["target"] == "2027-04-vienna"

    # Switching back to Paris (same trip) must NOT adopt the Vienna-dated fare even though its claim mentions 2027-03-14.
    stay_paris = service.turn("local", "Stay Paris", trip="2027-03-paris", scenario="plan")
    assert "adopted_fares" not in stay_paris
    sw_vienna = service.turn("local", "Switch Vienna", trip="2027-04-vienna", scenario="plan")
    assert len(sw_vienna["adopted_fares"]) == 3
    service.committer.flush(push=False)
    assert check_repo(repo)["ok"] is True


def test_structured_fare_date_completely_overrides_claim_dates_in_both_directions(repo_service):
    service, _ = repo_service
    _seed_trip(service, vienna_plan())
    _seed_trip(service, paris_plan())
    assert service.current_trip("local") == "2027-03-paris"

    # Claim mentions Vienna's 2027-04-02, but structured `date` is inside Paris -> stored in Paris (claim ignored).
    in_paris = asyncio.run(service.query("local", "web_evidence", dict(
        type="fare", read_from="page", url="https://example.com/p-hotel", quote="EUR 150",
        claim="Paris Hotel (checked 2027-04-02) €150", date="2027-03-14", place="PAR",
    )))
    assert "trip_mismatch" not in in_paris and "stored_in_trip" not in in_paris
    assert in_paris["evidence"]["date"] == "2027-03-14" and in_paris["evidence"]["place"] == "PAR"

    # Claim mentions Paris's 2027-03-14, but structured `date` is inside Vienna -> staged for Vienna (claim ignored).
    in_vienna = asyncio.run(service.query("local", "web_evidence", dict(
        type="fare", read_from="page", url="https://example.com/v-hotel", quote="EUR 210",
        claim="Hotel quote fetched 2027-03-14, €210", date="2027-04-03", place="VIE",
    )))
    assert in_vienna["stored_in_trip"] is None and in_vienna["trip_mismatch"]["target"] == "2027-04-vienna"

    # Non-fare web_evidence with valid `date` does not trigger the fare date gate.
    non_fare = asyncio.run(service.query("local", "web_evidence", dict(
        type="event", read_from="page", url="https://example.com/concert", quote="Concert on 2027-04-03",
        claim="Vienna spring concert", date="2027-04-03", check_quote=False,
    )))
    assert "trip_mismatch" not in non_fare and "stored_in_trip" not in non_fare


def test_web_evidence_rejects_invalid_date_and_unknown_or_ambiguous_place_with_guidance(repo_service):
    service, _ = repo_service
    base = dict(type="fare", read_from="page", url="https://example.com/fare", quote="EUR 120", claim="Hotel €120")

    for bad_date in ("", "2027.04.02", "2027-4-2", "2027-02-30", "20270402", "2027-04", "2027-04-02T10:00"):
        with pytest.raises(ValueError, match=r"arguments\.date must be YYYY-MM-DD"):
            asyncio.run(service.query("local", "web_evidence", dict(base, date=bad_date)))
    with pytest.raises(ValueError, match=r"arguments\.date must be a string"):
        asyncio.run(service.query("local", "web_evidence", dict(base, date=20270402)))

    # Bad / unknown / ambiguous / multi-code / non-string `place`
    for bad_place, expected in (
        ("", r"arguments\.place needs a city name"),
        ("   ", r"arguments\.place needs a city name"),
        ("Atlantis", r"arguments\.place needs a city name.*no city or airport"),
        ("Lodnon", r"London, GB \(LON\)"),
        ("ZZZ", r"arguments\.place needs a city name.*no city or airport"),
        ("LOND", r"arguments\.place needs a city name.*no city or airport"),
        ("Birmingham", r"Birmingham, GB \(BHX\); Birmingham, US \(BHM\)"),
        ("New York EWR JFK", r"more than one code"),
    ):
        with pytest.raises(ValueError, match=expected):
            asyncio.run(service.query("local", "web_evidence", dict(base, place=bad_place)))

    for bad_type_place in (123, ["Munich"], {"name": "Munich", "lat": 48.1, "lon": 11.5}):
        with pytest.raises(ValueError, match=r"arguments\.place must be a city name or 3-letter IATA city code string"):
            asyncio.run(service.query("local", "web_evidence", dict(base, place=bad_type_place)))

    # `place` on non-fare web_evidence is refused with clear guidance.
    with pytest.raises(ValueError, match=r"arguments\.place on web_evidence is only for type='fare'"):
        asyncio.run(service.query("local", "web_evidence", dict(
            type="rule", read_from="page", url="https://example.com/rule", quote="Rule text",
            claim="Some rule", place="Munich", check_quote=False,
        )))
    # Invalid `date` on non-fare web_evidence is also rejected.
    with pytest.raises(ValueError, match=r"arguments\.date must be YYYY-MM-DD"):
        asyncio.run(service.query("local", "web_evidence", dict(
            type="rule", read_from="page", url="https://example.com/rule", quote="Rule text",
            claim="Some rule", date="../bad", check_quote=False,
        )))


def test_web_evidence_fare_place_probe1_out_of_table_towns_show_both_paths(repo_service):
    """pr33-review Probe 1: out-of-table small towns refuse with both paths — omit place to record anyway, or pass a
    city name or 3-letter IATA city code from the service's table."""
    service, _ = repo_service
    for town in ("Mittenwald", "Hallstatt", "Colmar", "Bellagio"):
        with pytest.raises(ValueError) as exc_info:
            asyncio.run(service.query("local", "web_evidence", dict(
                type="fare", read_from="connector", url=f"https://www.trivago.com/{town}",
                quote="130 EUR", claim=f"Gasthof {town} 2027-04-09", date="2027-04-09", place=town,
            )))
        msg = str(exc_info.value)
        assert "no city or airport of that name" in msg
        assert "omit place" in msg
        assert "3-letter IATA city code" in msg
    # Following the first path (omitting `place`) succeeds cleanly.
    recorded = asyncio.run(service.query("local", "web_evidence", dict(
        type="fare", read_from="connector", url="https://www.trivago.com/Mittenwald",
        quote="130 EUR", claim="Gasthof Mittenwald 2027-04-09", date="2027-04-09",
    )))
    assert recorded["status"] == "sourced" and "place" not in recorded["evidence"]


def test_web_evidence_fare_place_all_caps_multicode_and_iso3_edges(repo_service):
    """pr33-review multi-code & ISO-3 edges, plus country-qualified ground-only Basel refusal:
    all-caps multi-code reports multi-code; comma-appended ISO-3 country codes or unknown all-caps towns are not
    misread as airport codes; country-qualified 'Basel, US'/'Basel, CH' are refused with both paths rather than
    silently accepted as Swiss Basel."""
    from tripwright.render import links

    service, _ = repo_service
    base = dict(type="fare", read_from="page", url="https://example.com/fare", quote="EUR 120", claim="Hotel €120")

    for multi in ("MUC / FCO", "CDG, ORY", "JFK EWR", "PAR LON", "PARIS CDG ORY"):
        with pytest.raises(ValueError, match=r"it holds more than one code"):
            asyncio.run(service.query("local", "web_evidence", dict(base, place=multi)))

    # Ambiguous city with ISO-3 country code must stay ambiguous, while a matching city/airport code still resolves.
    with pytest.raises(ValueError, match=r"Birmingham, GB \(BHX\); Birmingham, US \(BHM\)"):
        asyncio.run(service.query("local", "web_evidence", dict(base, place="Birmingham, USA")))
    assert links.fare_place("Birmingham (BHM)") == "BHM"
    assert links.fare_place("Birmingham (BHX)") == "BHX"
    assert links.fare_place("Paris, FRA") == "PAR"
    assert links.fare_place("New York, USA") == "NYC"
    assert links.fare_place("London (LHR)") == "LHR"
    assert links.fare_place("LONDON (LHR)") == "LHR"

    # Unknown town with comma ISO-3 country code or unknown all-caps name must refuse (not misread as USA/FRA/SAN).
    for unknown in ("Atlantis, USA", "Colmar, FRA", "SAN GIMIGNANO"):
        with pytest.raises(ValueError, match=r"no city or airport.*omit place"):
            asyncio.run(service.query("local", "web_evidence", dict(base, place=unknown)))

    # Ground-only Basel with any country qualifier must NOT be silently resolved to Swiss Basel (refuse with both paths).
    for qualified_basel in ("Basel, US", "Basel, JP", "Basel (US)", "Basel, CH", "Basel (CH)", "Bâle, CH", "basel, ch"):
        with pytest.raises(ValueError, match=r"no city or airport.*omit place"):
            asyncio.run(service.query("local", "web_evidence", dict(
                base, url=f"https://example.com/{qualified_basel.replace(' ', '_')}", place=qualified_basel,
            )))
    # Plain ground-only Basel (and its aliases) still resolves cleanly.
    for plain_basel in ("Basel", "BASEL", "Bâle", "巴塞尔"):
        assert links.fare_place(plain_basel) == "Basel"


def test_web_evidence_fare_from_to_refusals_show_both_paths_and_keep_pending_adoption(repo_service):
    """Invalid, unknown, ambiguous, multi-code, half-specified, non-string, or conflicting `from`/`to` on
    `web_evidence` refuse with actionable two-path guidance; omitting `from`/`to` records cleanly; staged fares
    preserve `from`/`to`/`date` across trip adoption."""
    service, _ = repo_service
    _seed_trip(service, vienna_plan())
    _seed_trip(service, paris_plan())
    base = dict(type="fare", read_from="connector", url="https://www.kiwi.com/u/fromto", quote="89 EUR",
                claim="BER-HEL 2027-03-15", date="2027-03-15")

    # Out-of-table small towns, typos, unknown codes, empty, country-qualified Basel, unknown ISO-3 / all-caps:
    for bad in ("", "   ", "Mittenwald", "Hallstatt", "Colmar", "Bellagio", "Lodnon", "ZZZ", "LOND",
                "Basel, US", "Basel, CH", "Atlantis, USA", "SAN GIMIGNANO", "Basel SBB"):
        for kwargs, field in (
            ({"from": bad, "to": "HEL"}, "from"),
            ({"from": "BER", "to": bad}, "to"),
        ):
            with pytest.raises(ValueError) as exc_info:
                asyncio.run(service.query("local", "web_evidence", dict(base, **kwargs)))
            msg = str(exc_info.value)
            assert f"arguments.{field}" in msg, (bad, field, msg)
            assert "omit from/to" in msg and "3-letter IATA" in msg, (bad, field, msg)
            if bad == "Lodnon":
                assert "London, GB (LON)" in msg

    # Ambiguous city names and multi-code route strings (e.g. putting "VIE-MUC" into `from`)
    for ambig, expected in (("Birmingham", r"Birmingham, GB \(BHX\)"), ("Florence", r"Florence, IT \(FLR\)")):
        with pytest.raises(ValueError, match=expected) as exc_info:
            asyncio.run(service.query("local", "web_evidence", dict(base, **{"from": ambig, "to": "HEL"})))
        assert "arguments.from" in str(exc_info.value) and "omit from/to" in str(exc_info.value)

    for multi in ("VIE-MUC", "BER→HEL", "MUC / FCO", "New York EWR JFK"):
        with pytest.raises(ValueError, match=r"it holds more than one code") as exc_info:
            asyncio.run(service.query("local", "web_evidence", dict(base, **{"from": multi, "to": "HEL"})))
        assert "arguments.from" in str(exc_info.value) and "omit from/to" in str(exc_info.value)

    # Non-string `from`/`to`
    for bad_type in (123, ["BER"], {"name": "Berlin"}):
        with pytest.raises(ValueError) as exc_info:
            asyncio.run(service.query("local", "web_evidence", dict(base, **{"from": bad_type, "to": "HEL"})))
        msg = str(exc_info.value)
        assert "arguments.from" in msg and "omit from/to" in msg

    # Only one of `from` or `to` supplied
    for partial, missing in (({"from": "BER"}, "to"), ({"to": "HEL"}, "from")):
        with pytest.raises(ValueError) as exc_info:
            asyncio.run(service.query("local", "web_evidence", dict(base, **partial)))
        msg = str(exc_info.value)
        assert f"missing arguments.{missing}" in msg and "omit from/to" in msg

    # `place` combined with `from`/`to`
    with pytest.raises(ValueError, match=r"do not go together"):
        asyncio.run(service.query("local", "web_evidence", dict(base, **{"from": "BER", "to": "HEL", "place": "Berlin"})))

    # Non-fare `web_evidence` with `from`/`to`
    with pytest.raises(ValueError, match=r"only for type='fare'"):
        asyncio.run(service.query("local", "web_evidence", dict(
            type="rule", read_from="page", url="https://example.com/rule", quote="Rule text",
            claim="Some rule", check_quote=False, **{"from": "BER", "to": "HEL"},
        )))

    # Invalid `read_from` (e.g. `read_from="user"` for user-stated fares, with or without URL):
    # `type='fare'` refusal tells the host to use `page`/`connector` with a URL, or `propose` (since `turn` keeps
    # user words) for URL-less user-stated prices; non-fare keeps the standard enum refusal.
    with pytest.raises(ValueError) as exc_info:
        asyncio.run(service.query("local", "web_evidence", {
            "type": "fare", "read_from": "user", "quote": "Eurostar €78",
            "claim": "Eurostar London to Paris 2027-03-12 €78 (user-reported)",
            "date": "2027-03-12", "from": "London", "to": "Paris",
        }))
    msg_no_url = str(exc_info.value)
    assert "arguments.url is required" in msg_no_url
    assert "arguments.read_from must be 'page', 'search_snippet' or 'connector', got 'user'" in msg_no_url
    assert "turn" in msg_no_url and "propose" in msg_no_url and "read_from='page'" in msg_no_url

    with pytest.raises(ValueError) as exc_info:
        asyncio.run(service.query("local", "web_evidence", dict(
            base, read_from="user", **{"from": "BER", "to": "HEL"},
        )))
    msg_with_url = str(exc_info.value)
    assert "arguments.url is required" not in msg_with_url
    assert "arguments.read_from must be 'page', 'search_snippet' or 'connector', got 'user'" in msg_with_url
    assert "read_from='page'" in msg_with_url and "read_from='connector'" in msg_with_url and "propose" in msg_with_url

    with pytest.raises(ValueError, match=r"arguments\.read_from must be 'page', 'search_snippet' or 'connector', got string"):
        asyncio.run(service.query("local", "web_evidence", dict(
            type="rule", read_from="user", url="https://example.com/rule", quote="Rule text",
            claim="Some rule", check_quote=False,
        )))

    # Following the first path (omitting `from`/`to`) succeeds cleanly with neither key stored.
    omitted = asyncio.run(service.query("local", "web_evidence", base))
    assert omitted["status"] == "sourced"
    assert "from" not in omitted["evidence"] and "to" not in omitted["evidence"]

    # Same-place `from` and `to` (same code, city+code, case variant, ground alias, secondary city+code, airport+code)
    # must be refused with actionable paths; same-city airport transfers (CDG->ORY) remain valid.
    for same_from, same_to, expected_code in (
        ("BER", "BER", "BER"),
        ("Berlin", "BER", "BER"),
        ("ber", "BER", "BER"),
        ("Basel", "Bâle", "Basel"),
        ("Florence, US", "FLO", "FLO"),
        ("London Heathrow", "LHR", "LHR"),
    ):
        with pytest.raises(ValueError) as exc_info:
            asyncio.run(service.query("local", "web_evidence", dict(
                base, url=f"https://www.kiwi.com/u/same-{same_from}-{same_to}",
                claim=f"{same_from}-{same_to} 2027-03-15", **{"from": same_from, "to": same_to},
            )))
        msg = str(exc_info.value)
        assert f"same place ({expected_code})" in msg, (same_from, same_to, msg)
        assert "omit from/to" in msg and "3-letter IATA" in msg and "arguments.place" in msg, (same_from, same_to, msg)

    transfer = asyncio.run(service.query("local", "web_evidence", dict(
        base, url="https://www.kiwi.com/u/cdg-ory", claim="CDG-ORY shuttle 2027-03-15",
        **{"from": "CDG", "to": "ORY"},
    )))
    assert transfer["status"] == "sourced"
    assert transfer["evidence"]["from"] == "CDG" and transfer["evidence"]["to"] == "ORY"

    # Valid `from`/`to`/`date` falling in Vienna while on Paris stages and preserves fields on adoption.
    staged = asyncio.run(service.query("local", "web_evidence", dict(
        base, url="https://www.kiwi.com/u/vienna-leg", claim="VIE-MUC 2027-04-02",
        **{"date": "2027-04-02", "from": "VIE", "to": "MUC"},
    )))
    assert staged["stored_in_trip"] is None and staged["trip_mismatch"]["target"] == "2027-04-vienna"
    assert staged["evidence"]["from"] == "VIE" and staged["evidence"]["to"] == "MUC"
    service.turn("local", "Switch to Vienna", trip="2027-04-vienna", scenario="status")
    adopted = [e for e in service.store.all("evidence", "local") if e.get("url") == "https://www.kiwi.com/u/vienna-leg"]
    assert len(adopted) == 1 and adopted[0]["from"] == "VIE" and adopted[0]["to"] == "MUC" and adopted[0]["date"] == "2027-04-02"


def test_web_evidence_fare_arrive_refusals_dedup_and_pending_adoption(repo_service):
    """`arrive` on `web_evidence(type='fare')` refuses invalid, before-date, missing-date, non-string, non-fare, or
    place-conflicting inputs with two actionable paths; distinguishes night vs daytime fares in deduplication; and
    preserves `arrive` across staged pending-fare adoption."""
    service, _ = repo_service
    _seed_trip(service, vienna_plan())
    _seed_trip(service, paris_plan())
    assert service.current_trip("local") == "2027-03-paris"

    base = dict(type="fare", read_from="connector", url="https://www.omio.com/u/night-leg",
                quote="89 EUR", claim="Vienna to Paris 2027-03-14")

    for bad_extra, expected in (
        ({"date": "2027-03-14", "from": "VIE", "to": "PAR", "arrive": "2027-03-13"}, "omit arrive"),
        ({"date": "2027-03-14", "from": "VIE", "to": "PAR", "arrive": "2027-03-32"}, "omit arrive"),
        ({"date": "2027-03-14", "from": "VIE", "to": "PAR", "arrive": "2027-03"}, "omit arrive"),
        ({"date": "2027-03-14", "from": "VIE", "to": "PAR", "arrive": ""}, "omit arrive"),
        ({"date": "2027-03-14", "from": "VIE", "to": "PAR", "arrive": " 2027-03-15 "}, "omit arrive"),
        ({"date": "2027-03-14", "from": "VIE", "to": "PAR", "arrive": 20270315}, "omit arrive"),
        ({"from": "VIE", "to": "PAR", "arrive": "2027-03-15"}, "omit arrive"),
        ({"date": "2027-03-14", "place": "PAR", "arrive": "2027-03-15"}, "do not go together"),
        ({"type": "rule", "read_from": "page", "check_quote": False, "date": "2027-03-14", "arrive": "2027-03-15"}, "only for type='fare'"),
    ):
        with pytest.raises(ValueError, match=expected):
            asyncio.run(service.query("local", "web_evidence", dict(base, **bad_extra)))

    # Same URL and quote: night arrive, same-day arrive, and no arrive are distinct; equivalent night fare reuses.
    night = asyncio.run(service.query("local", "web_evidence", dict(base, **{"date": "2027-03-14", "from": "Vienna", "to": "Paris", "arrive": "2027-03-15"})))
    assert "reused" not in night and night["evidence"]["arrive"] == "2027-03-15"
    night_dup = asyncio.run(service.query("local", "web_evidence", dict(base, **{"date": "2027-03-14", "from": "VIE", "to": "PAR", "arrive": "2027-03-15"})))
    assert night_dup["reused"] is True and night_dup["evidence"]["id"] == night["evidence"]["id"]
    same_day = asyncio.run(service.query("local", "web_evidence", dict(base, **{"date": "2027-03-14", "from": "VIE", "to": "PAR", "arrive": "2027-03-14"})))
    assert "reused" not in same_day and same_day["evidence"]["id"] != night["evidence"]["id"]
    day_plain = asyncio.run(service.query("local", "web_evidence", dict(base, **{"date": "2027-03-14", "from": "VIE", "to": "PAR"})))
    assert "reused" not in day_plain and day_plain["evidence"]["id"] not in (night["evidence"]["id"], same_day["evidence"]["id"])

    # Staged fare falling in Vienna preserves `arrive` on adoption.
    staged = asyncio.run(service.query("local", "web_evidence", dict(
        base, url="https://www.omio.com/u/vienna-night", claim="Munich to Vienna 2027-04-02",
        **{"date": "2027-04-02", "from": "MUC", "to": "VIE", "arrive": "2027-04-03"},
    )))
    assert staged["stored_in_trip"] is None and staged["evidence"]["arrive"] == "2027-04-03"
    service.turn("local", "Switch to Vienna", trip="2027-04-vienna", scenario="status")
    adopted = [e for e in service.store.all("evidence", "local") if e.get("url") == "https://www.omio.com/u/vienna-night"]
    assert len(adopted) == 1 and adopted[0]["arrive"] == "2027-04-03"




# --- Contract 3: Text alone NEVER switches trips (all 3 review rounds' probes) --------------------------------------

ALL_JUDGE_PROBES_FROM_VIENNA = [
    # Round 1 K2(d) non-switch probes (9)
    ("plan", "这家酒店 2027-03-15 前可免费取消，挺合适"),
    ("plan", "This hotel has free cancellation until 2027-03-15, looks good."),
    ("plan", "This hotel has free cancellation before 15 March 2027."),
    ("plan", "我 2027-03-14 买了音乐会门票，记得提醒我打印"),
    ("plan", "2027 年 3 月在巴黎那次的酒店挺好，这次找类似的"),
    ("plan", "上次 2027-03-14 在巴黎住的酒店很安静，这次也找类似的"),
    ("plan", "跟 2027-03-paris 那趟比，这次酒店预算可以多一点"),
    ("plan", "维也纳回程想顺路去布拉迪斯拉发一天"),
    ("plan", "3 月在巴黎那次的酒店挺好，这次找类似的"),
    # Round 1 K2(c) switch probes (3) -> under D-35, text alone must NOT switch
    ("plan", "巴黎→伦敦 03-16 火车"),
    ("plan", "3月16日 巴黎→伦敦 火车"),
    ("plan", "2027-03-16 巴黎→伦敦 火车"),
    # Round 2 R2-2 positive & explicit switch probes (21) -> under D-35, text alone must NOT switch
    ("plan", "2027 年 3 月 16 日巴黎去伦敦火车多少钱？"),
    ("plan", "2027 年 3 月巴黎的行程帮我看一下"),
    ("status", "看看 2027-03-paris 的日程"),
    ("plan", "切到 2027-03-paris"),
    ("plan", "切回巴黎那趟"),
    ("plan", "切到巴黎行程"),
    ("plan", "切换到巴黎"),
    ("plan", "回到巴黎行程"),
    ("plan", "把这条存进巴黎那趟"),
    ("plan", "Switch to the Paris trip"),
    ("plan", "Go back to Paris"),
    ("plan", "切回巴黎 3 月 16 日那趟"),
    ("plan", "存进 03-16 巴黎那趟"),
    ("plan", "切到 2027-03-14 那趟"),
    ("plan", "从维也纳切回巴黎"),
    ("plan", "从维也纳切到 2027-03-paris"),
    ("plan", "Switch from Vienna back to Paris"),
    ("plan", "From Vienna, switch to Paris"),
    ("plan", "把巴黎那趟切回来"),
    ("plan", "切回另一趟"),
    ("plan", "从维也纳切到里斯本"),
    # Round 2 R2-3 retrospective & framing variants (7)
    ("plan", "2027 年 3 月在巴黎住的那家酒店挺安静的，我们也找类似风格的"),
    ("plan", "巴黎 2027-03-14 住的那家酒店早餐很好，希望酒店也含早"),
    ("plan", "My Paris hotel on 2027-03-14 was great, I'd love a similar vibe."),
    ("plan", "Like the hotel in Paris in March 2027, I want something quiet."),
    ("plan", "Remember the 2027-03-paris hotel? Find a quiet one with breakfast."),
    ("plan", "2027-03-14 在巴黎机场买的欧铁通票，现在还能用吗"),
    ("quick", "Today is 2027-03-14 in Paris. Check Schönbrunn Palace hours."),
    # Round 3 R3-1 daily travel verbs & negations (12)
    ("plan", "这趟维也纳酒店想换到安静一点的，上次在巴黎住的很不错"),
    ("plan", "2027-03-14 巴黎那次住得很好，这次想把酒店换到市中心"),
    ("plan", "晚上早点回到酒店休息。对了，巴黎那次住的酒店挺好，这次找类似的"),
    ("plan", "维也纳第一天想放进美泉宫，上次巴黎那趟节奏就太赶了"),
    ("plan", "维也纳结束那天回到巴黎坐夜班机"),
    ("plan", "After Vienna I'll go back to Paris to catch my flight home"),
    ("plan", "I want to switch to a quieter hotel; last time in Paris it was too noisy"),
    ("plan", "不想切回巴黎那趟，继续看维也纳"),
    ("plan", "不用先切到巴黎那趟，继续看维也纳"),
    ("plan", "不打算回到巴黎那趟，这次只看维也纳"),
    ("plan", "I don't want to switch to Paris yet, keep working on Vienna"),
    ("plan", "先把这次维也纳的酒店定下来，回头再切回巴黎那趟"),
    # Round 3 R3-2 quick hotel/transit phrases (3) + R3 extra (1)
    ("quick", "把酒店换到离地铁近一点的地方"),
    ("quick", "从西站转到市中心坐地铁多久"),
    ("quick", "Switch to a quieter hotel near the metro"),
    ("quick", "2027-03-14 去巴黎圣母院要预约吗"),
]

ALL_JUDGE_PROBES_FROM_PARIS = [
    # Round 2 R2-1 compare probes (6) + Round 3 word-order variants (2) + save probe (1)
    ("compare", "帮我对比维也纳 2027-04-02 到 04-05 这三家酒店的性价比"),
    ("compare", "维也纳 2027-04-02—05 的酒店，对比一下这两家哪个好"),
    ("compare", "帮我对比一下 2027-04-vienna 的三家酒店"),
    ("compare", "参考一下维也纳 2027-04-02—05 的酒店价格"),
    ("compare", "这次维也纳 2027-04-02—05 的酒店，帮我对比一下三家"),
    ("compare", "维也纳 2027-04-02 酒店价格，和 Booking 比一下"),
    ("compare", "参考一下维也纳 2027-04-02 那家酒店的价格"),
    ("compare", "2027-04-02 维也纳那趟，这次帮我比一下酒店"),
    ("plan", "维也纳 2027-04-02—05 酒店帮我存一下"),
]


def test_text_alone_never_switches_trips_across_all_three_review_rounds_probes(repo_service):
    service, repo = repo_service
    _seed_trip(service, paris_plan())
    _seed_trip(service, vienna_plan())
    assert service.current_trip("local") == "2027-04-vienna"

    for idx, (scenario, text) in enumerate(ALL_JUDGE_PROBES_FROM_VIENNA):
        res = service.turn("local", text, scenario=scenario)
        assert service.current_trip("local") == "2027-04-vienna", f"Probe #{idx} switched: {text!r}"
        assert "trip_match" not in res
        assert len(res["trips"]) == 2

    # Record attached to R1-5 and R3-1 probes always writes to the current trip (Vienna), 0 to Paris.
    for key, text, quote in (
        ("r1_5", "上次 2027-03-14 在巴黎住的酒店很安静，这次也找类似的", "酒店很安静"),
        ("r3_1_hotel", "这趟维也纳酒店想换到安静一点的，上次在巴黎住的很不错", "换到安静一点的"),
        ("r3_1_negate", "不想切回巴黎那趟，继续看维也纳", "继续看维也纳"),
        ("r2_2_save", "把这条存进巴黎那趟", "把这条存进巴黎那趟"),
    ):
        service.turn("local", text, scenario="plan", record=dict(items=[dict(
            kind="preference", key=key, quote=quote, text="Stay note",
            subject=["p1"], strength="prefer", source=dict(event="this", basis="user_explicit"),
        )]))
    service.committer.flush(push=False)
    paris_items = list((repo.root / "trips/2027-03-paris/ledger/items").glob("*.yaml")) if (repo.root / "trips/2027-03-paris/ledger/items").exists() else []
    vienna_items = list((repo.root / "trips/2027-04-vienna/ledger/items").glob("*.yaml"))
    assert len(paris_items) == 0 and len(vienna_items) == 4

    # Switch explicitly to Paris, then verify all Paris->Vienna probes also stay on Paris.
    service.turn("local", "Switch to Paris", trip="2027-03-paris", scenario="status")
    assert service.current_trip("local") == "2027-03-paris"
    for idx, (scenario, text) in enumerate(ALL_JUDGE_PROBES_FROM_PARIS):
        res = service.turn("local", text, scenario=scenario)
        assert service.current_trip("local") == "2027-03-paris", f"Paris probe #{idx} switched: {text!r}"
        assert "trip_match" not in res
        assert len(res["trips"]) == 2


# --- Contract 4: MCP caps & zero model/heuristic dependencies in trips.py -------------------------------------------

def test_mcp_instructions_and_tools_within_caps_and_trips_module_is_pure_deterministic(repo_service):
    service, _ = repo_service
    server = create_server(service, local_user="local", manage_jobs=False)
    assert len(server.instructions) <= 2048 and server.instructions == server_instructions()
    raw_tools = asyncio.run(server.list_tools())
    doc = json.dumps({"tools": [t.model_dump(by_alias=True, exclude_none=True) for t in raw_tools]}, ensure_ascii=False).encode()
    assert len(doc) <= 20_000
    tools = {t.name: t.model_dump(by_alias=True, exclude_none=True) for t in raw_tools}
    for name, tool in tools.items():
        cap = 1200 if name in ("turn", "query", "propose") else 400
        assert len(tool["description"]) <= cap
    assert "trip" in tools["turn"]["inputSchema"]["properties"]
    assert "trips" in tools["state"]["inputSchema"]["properties"]["view"]["enum"]
    query_args = tools["query"]["inputSchema"]["properties"]["arguments"]
    assert query_args["type"] == "object" and query_args.get("additionalProperties") is True
    assert "required" not in query_args
    assert {"legs", "from", "to", "date", "arrive"} <= set(query_args["properties"])
    leg_props = query_args["properties"]["legs"]["items"]["properties"]
    assert {"from", "to", "date", "by", "arrive"} <= set(leg_props)
    assert "date" in query_args["description"] and "place" in query_args["description"] and "YYYY-MM-DD" in query_args["description"]
    assert "from" in query_args["description"] and "to" in query_args["description"] and "arrive" in query_args["description"]
    assert "read_from" in query_args["description"] and "propose" in query_args["description"]
    assert "date?,place?,from?,to?,arrive?" in tools["query"]["description"]
    assert "legs:[{from,to,date,by?,arrive?}]" in tools["query"]["description"]

    # AST check on trips.py: no model calls, no network, no recall/links city/intent heuristics.
    source = Path(trips.__file__).read_text(encoding="utf-8")
    tree = ast.parse(source)
    imported = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            imported.update(alias.name for alias in node.names)
        elif isinstance(node, ast.ImportFrom) and node.module:
            imported.add(node.module)
    assert imported <= {"__future__", "re", "datetime", "pathlib", "typing", "tripwright.repo"}


def test_turn_does_not_call_drop_pending_fares_when_no_pending_fares_match(repo_service, monkeypatch):
    """Switching or naming a trip with no matching pending fares must not invoke drop_pending_fares with an empty set."""
    service, _ = repo_service
    _seed_trip(service, vienna_plan())
    _seed_trip(service, paris_plan())
    assert service.current_trip("local") == "2027-03-paris"

    calls: list[set[str]] = []
    real_drop = service.query_router.drop_pending_fares

    def spy_drop(owner: str, record_ids: set[str]) -> None:
        calls.append(set(record_ids))
        return real_drop(owner, record_ids)

    monkeypatch.setattr(service.query_router, "drop_pending_fares", spy_drop)

    # Empty queue: switching to Vienna should not trigger drop_pending_fares.
    res_empty = service.turn("local", "看看维也纳行程", trip="2027-04-vienna", scenario="status")
    assert res_empty.get("adopted_fares") is None
    assert calls == []

    # Queue holds only a Paris fare; naming Vienna again matches nothing -> still 0 drop calls.
    staged = asyncio.run(service.query("local", "web_evidence", dict(
        type="fare", read_from="page", url="https://example.com/paris-hotel",
        quote="EUR 140/night", claim="Paris Hotel Marais 2027-03-14 EUR 140",
    )))
    assert staged["stored_in_trip"] is None
    res_unmatched = service.turn("local", "继续看维也纳", trip="2027-04-vienna", scenario="status")
    assert res_unmatched.get("adopted_fares") is None
    assert calls == []

    # Switching to Paris matches the staged Paris fare -> exactly 1 drop call with that fare's ID.
    res_matched = service.turn("local", "切回巴黎接管", trip="2027-03-paris", scenario="status")
    assert len(res_matched["adopted_fares"]) == 1
    assert calls == [set(res_matched["adopted_fares"])]
