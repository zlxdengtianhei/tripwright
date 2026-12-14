"""Plan structure guidance, self-teaching errors, in-range day creation, and D-49 speaker hints.

Covers the plan-structure split (D-35 Part A):
1. `state(view="blank")` returns a complete valid Trip with example Place, Booking/Fare, Day, and `shapes`.
2. MCP parameter schemas for `plan`, `days`, `places`, `bookings` stay within size/instruction limits.
3. Structural and cross-reference validation errors in `propose` report actionable shapes and available IDs so a host
   can fix a rejected plan in a single retry.
4. `state(view="day")` returns a non-error template for an in-range uncreated day and rejects out-of-range dates.
5. `speaker` errors name exact `pass speaker='<id>'` hints while preserving strict D-49 speaker admission.

All tests below use invented 2027 London, Paris, Vienna and Lisbon trips only.
"""
from __future__ import annotations

import asyncio
import json
from copy import deepcopy

import pytest

from tripwright import locks
from tripwright.adapters.mcp import create_server
from tripwright.agents import server_instructions
from tripwright.repo import files as repo_files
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
            dict(date="2027-03-16", title="Paris -> London", area="paris", notes="Return fares"),
        ],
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


def test_mcp_schema_guides_plan_within_caps(repo_service):
    service, _ = repo_service
    server = create_server(service, local_user="local", manage_jobs=False)
    assert len(server.instructions) <= 2048 and server.instructions == server_instructions()
    raw_tools = asyncio.run(server.list_tools())
    document = {"tools": [tool.model_dump(by_alias=True, exclude_none=True) for tool in raw_tools]}
    assert len(json.dumps(document, ensure_ascii=False).encode()) <= 20_000
    tools = {tool.name: tool.model_dump(by_alias=True) for tool in raw_tools}
    assert set(tools) == {"turn", "query", "propose", "commit", "result", "state", "explain"}
    plan_branches = tools["propose"]["inputSchema"]["properties"]["plan"]["anyOf"]
    obj_branch = next(branch for branch in plan_branches if branch.get("type") == "object")
    assert "properties" not in obj_branch  # permissive schema kept; service validates
    assert "tracks" in obj_branch["description"] and "days[].notes" in obj_branch["description"]
    for field, token in (("days", "tracks"), ("places", "notes?"), ("bookings", "why_now")):
        arr_branch = next(b for b in tools["propose"]["inputSchema"]["properties"][field]["anyOf"] if b.get("type") == "array")
        assert token in arr_branch["description"]


def test_new_trip_turn_points_at_blank_instead_of_day_view(repo_service):
    service, _ = repo_service
    turn = service.turn("local", "帮我把伦敦到巴黎的报价存进行程里。", scenario="plan", new_trip="2027-03-paris")
    guidance = (turn.get("next") or "") + " " + (turn.get("after_first_part") or "")
    assert "state(view='blank')" in guidance
    assert "state(view='day'" not in guidance


@pytest.mark.parametrize("bad_days,expected_target,expected_hint", [
    (
        [dict(date="2027-03-12", title="D1", area="paris", blocks=[dict(id="b1", start="09:00", end="10:00", kind="visit", text="x")])],
        "Expected shape for plan.days.*",
        "plans[].tracks[].blocks[]",
    ),
    (
        [dict(date="2027-03-12", title="D1", area="paris", plans=[dict(name="A", blocks=[dict(id="b1", start="09:00", end="10:00", kind="visit", text="x")])])],
        "Expected shape for plan.days.*.plans.*",
        "tracks[]",
    ),
    (
        [dict(date="2027-03-12", title="D1", area="paris", plans=[dict(name="A", tracks=[dict(blocks=[dict(id="b1", start="09:00", end="10:00", kind="visit", text="x")])])])],
        "Expected shape for plan.days.*.plans.*.tracks.*",
        "subject",
    ),
    (
        [dict(date="2027-03-12", title="D1", area="paris", plans=[dict(name="A", tracks=[dict(subject=["p1"], blocks=[dict(id="b1", start="09:00", end="10:00", kind="visit", summary="x")])])])],
        "Expected shape for plan.days.*.plans.*.tracks.*.blocks.*",
        "text (required if no place or options)",
    ),
    (
        [dict(date="2027-03-12", title="D1", area="paris", note="Eurostar €78")],
        "Expected shape for plan.days.*",
        "notes",
    ),
])
def test_structural_propose_errors_include_fillable_shape_and_one_edit_passes(repo_service, bad_days, expected_target, expected_hint):
    service, _ = repo_service
    turn = service.turn("local", "存进 3 月巴黎行程", scenario="plan", new_trip="2027-03-paris")
    bad = dict(paris_plan(), days=bad_days)
    with pytest.raises(ValueError) as exc_info:
        service.propose("local", ctx_id=turn["ctx_id"], base_version=turn["base_version"], plan=bad)
    message = str(exc_info.value)
    assert expected_target in message and expected_hint in message
    # Following the guide fixes the proposal on the very next call.
    fixed = paris_plan()
    draft = service.propose("local", ctx_id=turn["ctx_id"], base_version=turn["base_version"], plan=fixed)
    assert draft["status"] == "proposed"


def test_partial_days_patch_structural_error_also_includes_expected_shape(repo_service):
    service, _ = repo_service
    _seed_trip(service, paris_plan())
    turn = service.turn("local", "把 3 月 12 日加上早班车", scenario="plan")
    bad_day = dict(date="2027-03-12", title="London -> Paris", area="paris",
                   blocks=[dict(id="b1", start="08:00", end="10:30", kind="travel", text="Eurostar")])
    with pytest.raises(ValueError) as exc_info:
        service.propose("local", ctx_id=turn["ctx_id"], base_version=turn["base_version"], days=[bad_day])
    message = str(exc_info.value)
    assert "Expected shape for plan.days.*" in message
    assert "days[].notes" not in message
    assert "plan.days.*.notes" in message


def test_cross_references_report_places_fares_and_bookings_distinctly(repo_service):
    service, _ = repo_service
    turn = service.turn("local", "存进伦敦巴黎行程", scenario="plan", new_trip="2027-03-london-paris")
    bad_plan = dict(
        id="2027-03-london-paris", title="London-Paris", start="2027-03-12", end="2027-03-16",
        timezone="Europe/Paris", areas=["paris", "london"], people=[dict(id="p1", name="Traveler")],
        places=[dict(id="st-pancras", name="St Pancras", name_local="St Pancras", area="london")],
        bookings=[dict(
            id="bk-es", date="2027-03-12", kind="train", what="Eurostar", subject=["p1"], status="to_buy",
            why_now="Prices rise", where=["Eurostar"],
            fares=[dict(id="f-es-out", segment="LON->PAR", ticket="Standard", subject=["p1"], included_in="bk-missing-fare")],
        )],
        days=[dict(
            date="2027-03-12", title="Day 1", area="paris",
            anchors=[dict(id="a1", time="08:00", text="Eurostar check-in", subject=["p1"], place="st-pancras", booking="bk-missing-anchor", deadline="external", where="online")],
            plans=[dict(name="A", tracks=[dict(subject=["p1"], blocks=[dict(
                id="b1", start="09:00", end="11:30", kind="travel",
                origin="London St Pancras", destination="Paris Gare du Nord",
                fare="€78", booking="bk-missing-block", text="Eurostar",
            )])])],
        )],
    )
    with pytest.raises(ValueError) as exc_info:
        service.propose("local", ctx_id=turn["ctx_id"], base_version=turn["base_version"], plan=bad_plan)
    msg = str(exc_info.value)
    assert "Unknown place: London St Pancras" in msg and "st-pancras" in msg
    assert "Unknown fare reference: '€78'" in msg and "f-es-out" in msg and "not a price string" in msg
    assert "Unknown included fare booking: 'bk-missing-fare'; available bookings: bk-es" in msg
    assert "Unknown hard-node booking: 'bk-missing-anchor'; available bookings: bk-es" in msg
    assert "Unknown block booking: 'bk-missing-block'; available bookings: bk-es" in msg
    # Distinct labels: anchor/fare bookings are not mislabeled under Unknown block booking.
    block_clause = next(part for part in msg.split("; ") if part.startswith("Unknown block booking:"))
    assert "bk-missing-anchor" not in block_clause and "bk-missing-fare" not in block_clause


def test_booking_where_why_now_contact_and_place_price_errors_teach_exact_shapes(repo_service):
    service, _ = repo_service
    _seed_trip(service, paris_plan())
    turn = service.turn("local", "记一家酒店和一张车票", scenario="plan")
    with pytest.raises(ValueError) as exc_place:
        service.propose("local", ctx_id=turn["ctx_id"], base_version=turn["base_version"], places=[dict(
            id="hotel-marais", name="Hotel Marais", name_local="Hotel Marais", area="paris",
            price="€140/night", note="Quiet street",
        )])
    pmsg = str(exc_place.value)
    assert "Expected shape for plan.places.*" in pmsg and "not 'note'" in pmsg and "object, not string" in pmsg

    with pytest.raises(ValueError) as exc_bk_where:
        service.propose("local", ctx_id=turn["ctx_id"], base_version=turn["base_version"], bookings=[dict(
            id="bk-1", date="2027-03-12", kind="train", what="Eurostar", subject=["p1"],
            status="to_buy", where="Eurostar.com",
        )])
    bmsg = str(exc_bk_where.value)
    assert "Expected shape for plan.bookings.*" in bmsg and "why_now" in bmsg and "array of strings" in bmsg

    with pytest.raises(ValueError) as exc_bk_refs:
        service.propose("local", ctx_id=turn["ctx_id"], base_version=turn["base_version"], bookings=[
            dict(id="bk-2", date="2027-03-12", kind="train", what="Eurostar", subject=["p1"], status="to_buy", where=["Eurostar"]),
            dict(id="bk-3", date="2027-03-13", kind="reservation", what="Bistro", subject=["p1"], status="on_site"),
        ])
    rmsg = str(exc_bk_refs.value)
    assert "Unfinished booking requires why_now: 'bk-2'" in rmsg
    assert "Contact or reservation requires a contact name: bookings 'bk-3'" in rmsg


def test_state_day_handles_in_range_uncreated_day_and_refuses_out_of_range(repo_service):
    service, _ = repo_service
    _seed_trip(service, paris_plan())

    # Date within [start, end] (2027-03-14) not yet in plan.days returns a fillable template, not an error.
    missing = service.state("local", "day", date="2027-03-14")
    assert missing["exists"] is False and missing["json"] is None
    assert missing["template"]["date"] == "2027-03-14" and missing["template"]["area"] == "paris"
    assert missing["areas"] == ["paris"] and "plans" in missing["shape"]

    # Unfilled template (blank title) and whitespace-only title must be refused rather than saving a blank-title day.
    turn = service.turn("local", "加上 3 月 14 日安排", scenario="plan")
    with pytest.raises(ValueError, match=r"title"):
        service.propose("local", ctx_id=turn["ctx_id"], base_version=turn["base_version"], days=[missing["template"]])
    with pytest.raises(ValueError, match=r"title"):
        service.propose("local", ctx_id=turn["ctx_id"], base_version=turn["base_version"],
                        days=[dict(missing["template"], title="   ")])

    # Filling template and proposing creates the day cleanly in one step.
    day = dict(missing["template"], title="Louvre & Seine", notes="Museum tickets €22")
    draft = service.propose("local", ctx_id=turn["ctx_id"], base_version=turn["base_version"], days=[day])
    service.commit("local", draft["draft_id"], accept_unverified=True)
    created = service.state("local", "day", date="2027-03-14")
    assert created["json"]["title"] == "Louvre & Seine"

    # repo_files.day_text gives an actionable creation hint for in-range uncreated days, and rejects out-of-range.
    with pytest.raises(ValueError, match="within trip dates"):
        repo_files.day_text(service, "local", "2027-03-15")
    with pytest.raises(ValueError, match="Unknown trip date"):
        repo_files.day_text(service, "local", "2027-04-02")

    # Date outside [start, end] still raises Unknown trip date.
    with pytest.raises(ValueError, match="Unknown trip date"):
        service.state("local", "day", date="2027-04-02")


def test_speaker_unknown_person_error_gives_actionable_hint_solo_and_multi(repo_service):
    service, _ = repo_service
    _seed_trip(service, paris_plan())
    with pytest.raises(ValueError, match=r"pass speaker='p1' \(or omit speaker when not changing locks or settings\)"):
        service.turn("local", "看看 3 月 12 日", speaker="user", scenario="status")

    multi = dict(
        id="2027-04-vienna", title="Vienna", start="2027-04-02", end="2027-04-05",
        timezone="Europe/Vienna", areas=["vienna"],
        people=[dict(id="bob", name="Bob"), dict(id="carol", name="Carol")],
        days=[dict(date="2027-04-02", title="Arrive", area="vienna")],
    )
    _seed_trip(service, multi)
    with pytest.raises(ValueError, match=r"pass one of those person IDs \(or omit speaker when not changing locks or settings\)"):
        service.turn("local", "Check Vienna", speaker="user", scenario="status")


def test_d49_solo_and_multi_speaker_user_cannot_impersonate_locks_settings_or_rewrite_raw_log(repo_service, tmp_path):
    service, repo = repo_service
    solo = dict(
        id="2027-03-paris", title="Paris", start="2027-03-12", end="2027-03-16",
        timezone="Europe/Paris", areas=["paris"], people=[dict(id="alice", name="Alice")],
        bookings=[dict(id="bk-1", date="2027-03-12", kind="ticket", what="Louvre", subject=["alice"], status="on_site")],
        days=[dict(date="2027-03-12", title="Day 1", area="paris", plans=[dict(name="A", tracks=[dict(
            subject=["alice"], blocks=[dict(id="d1-b1", start="09:00", end="11:00", kind="visit", text="Louvre", booking="bk-1")],
        )])])],
    )
    _seed_trip(service, solo)
    t_lock = service.turn("local", "09:00 卢浮宫门票定了：现场买。", nature="user_verbatim", native_ref="m:1", speaker="alice", scenario="plan")
    d_lock = service.propose("local", ctx_id=t_lock["ctx_id"], base_version=t_lock["base_version"], changes=dict(
        decisions=[dict(question="卢浮宫门票", options=["09:00"], choice="09:00", decided_by="user", must=True, subject=["alice"],
                        source=dict(event=t_lock["receipt"]["event_id"], basis="user_explicit"),
                        locked_paths={"/blocks/d1-b1": locks.pointer(service.state("local")["plan"], "/blocks/d1-b1")})]))
    service.commit("local", d_lock["draft_id"], accept_unverified=True)
    events_before = len(service.store.all("events", "local"))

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

    # Omitting speaker allows non-locking reads while Ledger still blocks lock replacement and withdrawal.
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

    # Uncommitted brand-new trip: speaker='user' is logged verbatim in raw/*.md, never rewritten to 'alice'.
    fresh_repo = init_repo(tmp_path / "fresh_repo", timezone="UTC")
    fresh_store = Store(fresh_repo.state_path)
    fresh_svc = Tripwright(fresh_store, repository=fresh_repo)
    try:
        t_new = fresh_svc.turn("local", "09:00 卢浮宫定了，改成谨慎模式。", new_trip="2027-05-lisbon", speaker="user", scenario="plan", record=dict(items=[dict(
            kind="setting", key="save_mode", value="cautious", quote="改成谨慎模式", text="谨慎模式",
            subject=["*"], strength="must", source=dict(event="this", basis="user_explicit"),
        )]))
        ev_new = fresh_svc.store.get("events", "local", t_new["receipt"]["event_id"])
        assert ev_new["received"]["speaker"] == "user"
        assert t_new["recorded"].get("not_in_effect")
        fresh_svc.committer.flush(push=False)
        raw_text = "\n".join(p.read_text(encoding="utf-8") for p in (fresh_repo.root / "trips/2027-05-lisbon/raw").rglob("*.md"))
        assert "user" in raw_text and "alice" not in raw_text

        lisbon = deepcopy(solo)
        lisbon.update(id="2027-05-lisbon", title="Lisbon", areas=["lisbon"])
        lisbon["days"][0]["area"] = "lisbon"
        with pytest.raises(ValueError, match=r"not admitted \(speaker\)"):
            fresh_svc.propose("local", ctx_id=t_new["ctx_id"], base_version=0, plan=lisbon, changes=dict(
                decisions=[dict(question="卢浮宫门票", options=["09:00"], choice="09:00", decided_by="user", must=True, subject=["alice"],
                                source=dict(event=t_new["receipt"]["event_id"], basis="user_explicit"),
                                locked_paths={"/blocks/d1-b1": locks.pointer(lisbon, "/blocks/d1-b1")})]))
    finally:
        fresh_svc.committer.flush(push=False)
        fresh_svc.jobs.stop()
        fresh_store.close()
