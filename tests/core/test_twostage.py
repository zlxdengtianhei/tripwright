"""Two-stage tiers, urgency/cost-of-delay asks, settle gate, non-user turns, generated-artifact parity,
turn size diet, and bare `d.m.` single-day dates (2026-12-17). All trips are fictional 2027 data; clocks are
fixed through test_a10_frame.fixed."""
from __future__ import annotations

from copy import deepcopy
from datetime import datetime

import httpx
import pytest

from core_helpers import decide
from test_a10_frame import Evening, airport_plan, fixed
from test_a8_transit_facts import NIGHT, VIENNA
from test_a12_first_part import ASKED, EVENING as BLOCKS, FOOD, NORTH, SECOND, SOUTH
from tripwright.agents import server_instructions
from tripwright.agents.assemble import ROOT, build, load_sources
from tripwright.decide import KIND, question_topics
from tripwright.ledger import PendingCheck
from tripwright.providers.pages import _extract_date_spans, hours_text_covers_date, valid_hours_segments
from tripwright.providers.transitous import TransitousProvider
from tripwright.query import QueryRouter
from tripwright.service import Tripwright
from tripwright.site import build_site
from tripwright.storage import Store

BUSES = ("00:15", "00:45", "01:15", "01:45", "02:15", "02:45", "03:15", "03:45")
OWNER = "alice"


def at(day: str, clock: str) -> datetime:
    """A Vienna-local test moment; unlike a8's local() it never shifts the day."""
    return datetime.fromisoformat(f"{day}T{clock}").replace(tzinfo=VIENNA)


def check_record(question: str, **fields) -> dict:
    return dict(dict(question=question, due_at="2027-10-20T08:00:00+02:00", responsible="host", subject=["p1"],
                     source=dict(event="this"), consequence="No fjord day out", alternative="Stay in town"), **fields)


def add_check(service, request: str, question: str, **fields) -> str:
    """One pending check recorded through a user turn's record, as a host sends it. A `now` or immediate
    cost-of-delay check is asked in this same turn, so tests wanting an unasked row in the store use `put_check`."""
    service.turn(OWNER, "记一件待定的事。", request,
                 record=dict(pending_checks=[check_record(question, **fields)]))
    return next(check["id"] for check in service.store.all("pending_checks", OWNER) if check["question"] == question)


def put_check(service, question: str, *, check_id: str | None = None, **fields) -> str:
    """A pending check already in the store, unasked."""
    idx = len(service.store.all("pending_checks", OWNER))
    event = service.events.receive(OWNER, f"记：{question}", f"fix-{idx:02d}-{check_id or 'auto'}",
                                   nature="user_verbatim", native_ref="fixture:check")
    row = dict(id=check_id or f"P-fix-{idx:02d}",
               question=question, due_at="2027-10-20T08:00:00+02:00", responsible="host", subject=["p1"], scope={},
               source=dict(event=event["event_id"], basis="user_explicit"), status="open", result=None, evidence_ids=[],
               consequence="No fjord day out", alternative="Stay in town", names=[], asks=[], asked_count=0, **fields)
    service.store.put("pending_checks", OWNER, row, insert=True)
    return row["id"]


@pytest.fixture
def planned(tmp_path, monkeypatch):
    """A committed fictional 2027-11 Vienna evening plan (the a12 fixture), clock fixed at 21:01."""
    made = []

    def make(at_clock="21:01"):
        moment = datetime.fromisoformat(f"2026-11-04T{at_clock}").replace(tzinfo=VIENNA)
        fixed(monkeypatch, moment)
        store = Store(tmp_path / f"w2-{len(made)}.sqlite3")
        transit = TransitousProvider(client=httpx.AsyncClient(transport=httpx.MockTransport(Evening(trains=NIGHT[:5], buses=BUSES).handle)),
                                     min_interval=0, clock=lambda: moment)
        service = Tripwright(store, query_router=QueryRouter(store, transit=transit))
        made.append((service, store))
        plan = airport_plan([], [])
        area = plan["places"][0]["area"]
        plan["places"] += [dict(deepcopy(place), area=area) for place in (NORTH, SOUTH, *FOOD)]
        plan["days"][0]["plans"] = [dict(name="Recommended", tracks=[dict(subject=["p1", "p2", "p3"], blocks=deepcopy(list(BLOCKS)))])]
        turn = service.turn("local", "创建行程。", "seed")
        draft = service.propose("local", ctx_id=turn["ctx_id"], base_version=0, plan=plan, idempotency_key="seed")
        service.commit("local", draft["draft_id"], "seed", accept_unverified=True)
        return service

    yield make
    for service, store in made:
        service.jobs.stop()
        store.close()


def asks(turn: dict) -> list[dict]:
    return turn.get("ask") or []


# --- a. generated artifacts match their sources and carry the new rules -------------------------------------

def test_a_generated_files_match_sources_and_carry_the_new_rules():
    from tripwright import policy

    outputs = build(load_sources(ROOT))
    stale = [path for path, text in outputs.items() if (ROOT / path).read_text(encoding="utf-8") != text]
    assert stale == []
    main = outputs["skills/tripwright-main/SKILL.md"]
    twostage_ref = outputs["skills/tripwright-main/references/twostage.md"]
    researcher = outputs["skills/tripwright-researcher/SKILL.md"]
    instructions = outputs["src/tripwright/agents/generated/server/instructions.md"]
    agents_md = outputs["src/tripwright/agents/generated/repo/AGENTS.init.md"]
    claude_researcher = outputs["src/tripwright/agents/generated/claude/tripwright-researcher.md"]

    # Size pins: SKILL.md stays within 14,299 B via references/twostage.md; server instructions stay <= 2,048 chars
    assert len(main.encode()) <= 14299
    assert len(server_instructions()) <= 2048

    # Three tiers, non-user turns, fixed order across all host entries
    for text in (main, instructions, agents_md):
        assert "tier 0" in text.lower() and "tier 2" in text.lower()
        assert "from_user: false" in text
    assert "`now`" in main and "`scheduled`" in main and "`passive`" in main
    assert "references/twostage.md" in main and "background `tripwright-researcher`" in agents_md

    # Researcher: background: true, foreground command rule, budgets from policy, old "short beats late" removed
    assert "background: true" in claude_researcher
    assert "run_in_background" in researcher
    assert policy.TIER1_BG_RANGE_EN in researcher and f"{policy.TIER2_BG_HARD_STOP_SECONDS} s" in researcher
    assert "short sourced answer beats a complete late one" not in researcher
    for field in ("place_or_line", "official_subpage_url", "date_hours_quote", "price_quote", "unreadable_reason"):
        assert field in researcher, field

    # Supplement #1: all seven must-verify classes in researcher role (and level/purpose before recommending card)
    for marker in ("Bulky items", "Ticket-channel conditions", "official zone table", "usage restrictions",
                   "level and purpose", "price ladder", "reading's own time", "operator's rules"):
        assert marker in researcher, marker

    # Continuation #1 (non-pressuring phrasing + cost-of-delay rule + fictional example)
    assert "cost_of_delay" in main and "不用回" in main and "请尽快" in main
    assert "不改不用回" in twostage_ref and "cost_of_delay" in twostage_ref

    # Supplement #2: unchecked is a to-do, not a stopping point — in SKILL.md only (not bloating core.yaml)
    assert "没核是你的待办，不是终点" in main
    assert "前一天核" in main and "按序核" in main and "节假日单核" in main
    assert "没核是你的待办" not in instructions


# --- b. urgency lifecycle & cost-of-delay fact-change re-asking ----------------------------------------------

def test_b_scheduled_silent_then_asked_once_then_passive(service, monkeypatch):
    fixed(monkeypatch, at("2027-10-01", "09:00"))
    check_id = add_check(service, "add-scheduled", "去不去峡湾一日游？", urgency="scheduled",
                         ask_after="2027-10-18T08:00:00+02:00", default_choice="不去",
                         topic="decision:D-fjord")
    turn = service.turn(OWNER, "今天想去湖边走走。", "t-silent")
    assert all(entry["id"] != check_id for entry in asks(turn))
    # inside the window: the next user turn asks it once, with its default and the resolve path
    fixed(monkeypatch, at("2027-10-19", "09:00"))
    turn = service.turn(OWNER, "今天想去湖边走走。", "t-window")
    entry = next(entry for entry in asks(turn) if entry["id"] == check_id)
    assert entry["urgency"] == "scheduled" and entry["default"] == "不去" and entry["say"] == "去不去峡湾一日游？"
    assert entry["record"]["resolve_pending"][0]["id"] == check_id
    stored = service.store.get("pending_checks", OWNER, check_id)
    assert stored["asked_count"] == 1 and stored["asked_at"]
    # the user answered about something else: asked once unanswered, it goes passive and is never asked again
    fixed(monkeypatch, at("2027-10-19", "10:00"))
    turn = service.turn(OWNER, "晚饭去哪儿吃？", "t-after")
    assert all(entry["id"] != check_id for entry in asks(turn))
    assert service.store.get("pending_checks", OWNER, check_id)["urgency"] == "passive"
    turn = service.turn(OWNER, "明天呢？", "t-later")
    assert all(entry["id"] != check_id for entry in asks(turn))


def test_b_passive_is_never_asked_and_now_is_asked_capped_at_two(service, monkeypatch):
    fixed(monkeypatch, at("2027-10-01", "09:00"))
    passive_id = put_check(service, "带哪双鞋？", urgency="passive", default_choice="徒步鞋")
    turn = service.turn(OWNER, "记三件急事。", "add-now",
                        record=dict(pending_checks=[check_record(f"急事 {index}？", urgency="now", default_choice="照默认",
                                                               due_at=f"2027-10-20T{8 + 2 * index:02d}:00:00+02:00")
                                                    for index in range(3)]))
    now_ids = [check["id"] for check in sorted(service.store.all("pending_checks", OWNER), key=lambda c: c["due_at"])
               if check["question"].startswith("急事")]
    emitted = [entry["id"] for entry in asks(turn) if str(entry["id"]).startswith("P-")]
    assert emitted == now_ids[:2] and all(entry["urgency"] == "now" for entry in asks(turn)
                                        if str(entry["id"]).startswith("P-"))
    assert passive_id not in [entry["id"] for entry in asks(turn)]
    counts = {check["id"]: check["asked_count"] for check in service.store.all("pending_checks", OWNER)}
    assert counts == {now_ids[0]: 1, now_ids[1]: 1, now_ids[2]: 0, passive_id: 0}
    # the unasked `now` check is asked on the next user turn; the asked ones keep their one reminder and stay quiet
    turn = service.turn(OWNER, "说说别的。", "t-unanswered")
    assert [entry["id"] for entry in asks(turn) if str(entry["id"]).startswith("P-")] == [now_ids[2]]
    asked_id = now_ids[0]
    assert service.store.get("pending_checks", OWNER, asked_id)["urgency"] == "now"
    fixed(monkeypatch, at("2027-10-20", "09:00"))  # inside 24 h of due_at
    turn = service.turn(OWNER, "再问问。", "t-lastcall")
    assert any(entry["id"] == asked_id for entry in asks(turn))
    fixed(monkeypatch, at("2027-10-20", "10:00"))
    service.turn(OWNER, "路过。", "t-past")
    assert service.store.get("pending_checks", OWNER, asked_id)["urgency"] == "passive"


def test_b_scheduled_default_window_is_48h_before_due(service, monkeypatch):
    fixed(monkeypatch, at("2027-10-17", "09:00"))
    check_id = add_check(service, "add-default-window", "下周去不去可选湖畔小镇？", urgency="scheduled",
                         default_choice="不去")
    turn = service.turn(OWNER, "今天去哪？", "t-before")  # >48 h before due_at: still silent
    assert all(entry["id"] != check_id for entry in asks(turn))
    fixed(monkeypatch, at("2027-10-19", "09:00"))
    turn = service.turn(OWNER, "今天去哪？", "t-inside")
    assert any(entry["id"] == check_id for entry in asks(turn))


def test_b_cost_of_delay_asks_immediately_then_reasks_only_on_fact_change_or_deadline(service, monkeypatch):
    """Continuation #1 (D-94): tickets/stays/free-cancel items are NOT deferred to due_at-48h/-72h; they ask once on
    the next user turn, stay quiet when facts are unchanged (even if read_at refreshes), re-ask once when price
    changes via propose/commit, and re-ask once when entering <48 h before free-cancellation deadline."""
    fixed(monkeypatch, at("2027-10-01", "09:00"))
    # Seed a trip and record a cost-of-delay check through propose + commit (the normal research/save flow)
    seed_turn = service.turn(OWNER, "先建个十月峡湾框架。", "seed-cod")
    draft0 = service.propose(
        OWNER, ctx_id=seed_turn["ctx_id"], base_version=0, plan=airport_plan([], []), idempotency_key="seed-cod",
        changes=dict(pending_checks=[check_record(
            "10-18 回程夜班车票现在买不买？",
            urgency="scheduled",
            cost_of_delay=True,
            due_at="2027-10-18T23:59:00+02:00",
            default_choice="暂留夜班车，先不出票",
            topic="booking:ret-bus",
            facts=dict(price="499 NOK", read_at="2027-10-01T09:00:00+02:00",
                       availability="8 seats", free_cancel_until="2027-10-16T23:59:00+02:00"),
        )]),
    )
    service.commit(OWNER, draft0["draft_id"], "seed-cod", accept_unverified=True)
    check_id = service.store.all("pending_checks", OWNER)[0]["id"]
    stored0 = service.store.get("pending_checks", OWNER, check_id)
    # ask_after defaulted to creation time (no deferral despite due_at being 17 days away)
    assert stored0["ask_after"] is not None and stored0["ask_after"] <= "2027-10-01T09:01:00+02:00"

    # Next user turn (still 17 days before due_at): enters ask ONCE
    fixed(monkeypatch, at("2027-10-01", "10:00"))
    t1 = service.turn(OWNER, "今天下午先逛哪条街？", "cod-t1")
    entry1 = next(e for e in asks(t1) if e["id"] == check_id)
    assert entry1["cost_of_delay"] is True and entry1["facts"]["price"] == "499 NOK"
    assert service.store.get("pending_checks", OWNER, check_id)["asked_count"] == 1

    # Second turn with unchanged facts: NOT in ask
    fixed(monkeypatch, at("2027-10-02", "10:00"))
    t2 = service.turn(OWNER, "晚饭推荐哪家？", "cod-t2")
    assert all(e["id"] != check_id for e in asks(t2))

    # Updating only read_at (price still 499 NOK) via propose + commit does NOT reset asked_count
    d_same = service.propose(OWNER, ctx_id=t2["ctx_id"], base_version=t2["base_version"], idempotency_key="same-price",
                             changes=dict(update_pending=[dict(id=check_id, facts=dict(read_at="2027-10-02T10:05:00+02:00"))]))
    service.commit(OWNER, d_same["draft_id"], "same-price", accept_unverified=True)
    assert service.store.get("pending_checks", OWNER, check_id)["asked_count"] == 1
    fixed(monkeypatch, at("2027-10-02", "11:00"))
    t2b = service.turn(OWNER, "明天天气怎样？", "cod-t2b")
    assert all(e["id"] != check_id for e in asks(t2b))

    # Price rises (499 NOK -> 629 NOK) via propose + commit: asked_count resets to 0
    d_rise = service.propose(OWNER, ctx_id=t2b["ctx_id"], base_version=t2b["base_version"], idempotency_key="price-rise",
                             changes=dict(update_pending=[dict(id=check_id,
                                                               facts=dict(price="629 NOK", read_at="2027-10-05T09:00:00+02:00"))]))
    service.commit(OWNER, d_rise["draft_id"], "price-rise", accept_unverified=True)
    assert service.store.get("pending_checks", OWNER, check_id)["asked_count"] == 0

    # Next user turn after price change: enters ask ONCE with the new price
    fixed(monkeypatch, at("2027-10-05", "10:00"))
    t3 = service.turn(OWNER, "明天徒步几公里？", "cod-t3")
    entry3 = next(e for e in asks(t3) if e["id"] == check_id)
    assert entry3["facts"]["price"] == "629 NOK"
    assert service.store.get("pending_checks", OWNER, check_id)["asked_count"] == 1

    # Turn right after: quiet again
    fixed(monkeypatch, at("2027-10-06", "10:00"))
    t4 = service.turn(OWNER, "需要带现金吗？", "cod-t4")
    assert all(e["id"] != check_id for e in asks(t4))

    # Entering <48 h before free_cancel_until (2027-10-16 23:59): re-asks ONCE, then quiet
    fixed(monkeypatch, at("2027-10-15", "10:00"))
    t5 = service.turn(OWNER, "后天去哪吃早饭？", "cod-t5")
    assert any(e["id"] == check_id for e in asks(t5))
    assert service.store.get("pending_checks", OWNER, check_id)["deadline_reminded"] is True
    fixed(monkeypatch, at("2027-10-15", "14:00"))
    t6 = service.turn(OWNER, "下午呢？", "cod-t6")
    assert all(e["id"] != check_id for e in asks(t6))


def test_b_booking_fare_change_resets_asked_count_and_bought_resolves(service, monkeypatch):
    """Updating a linked booking's fare via propose/commit resets asked_count on its cost-of-delay check;
    marking the booking bought settles the check to resolved."""
    fixed(monkeypatch, at("2027-10-01", "09:00"))
    plan = airport_plan([], [])
    plan["start"], plan["end"] = "2027-10-12", "2027-10-20"
    for offset, day in enumerate(plan["days"]):
        day["date"] = f"2027-10-{14 + offset:02d}"
        for anchor in day.get("anchors", []):
            anchor["date"] = day["date"]
    plan["bookings"] = [dict(
        id="b-ret", date="2027-10-18", kind="train", what="Bergen to Oslo return train",
        subject=["p1"], status="to_buy", why_now="Prices rise near departure",
        fares=[dict(id="f-ret", segment="Bergen-Oslo", ticket="Standard", subject=["p1"],
                    amount_per_person=499, currency="NOK", date="2027-10-18")],
    )]
    t0 = service.turn(OWNER, "建个十月行程并记回程票。", "seed-bk")
    d0 = service.propose(
        OWNER, ctx_id=t0["ctx_id"], base_version=0, plan=plan, idempotency_key="seed-bk",
        changes=dict(pending_checks=[check_record(
            "回程火车票要买吗？", urgency="scheduled", cost_of_delay=True,
            due_at="2027-10-18T08:00:00+02:00", default_choice="暂留标准票",
            topic="booking:b-ret", facts=dict(price="499 NOK", read_at="2027-10-01T09:00:00+02:00"),
        )]),
    )
    service.commit(OWNER, d0["draft_id"], "seed-bk", accept_unverified=True)
    cid = service.store.all("pending_checks", OWNER)[0]["id"]

    fixed(monkeypatch, at("2027-10-01", "10:00"))
    t1 = service.turn(OWNER, "今天去哪？", "bk-t1")
    assert any(e["id"] == cid for e in asks(t1))
    assert service.store.get("pending_checks", OWNER, cid)["asked_count"] == 1

    # Raise the booking's fare in plan via propose + commit: asked_count resets to 0
    plan2 = deepcopy(plan)
    plan2["bookings"][0]["fares"][0]["amount_per_person"] = 649
    d1 = service.propose(OWNER, ctx_id=t1["ctx_id"], base_version=t1["base_version"], plan=plan2, idempotency_key="bk-rise")
    service.commit(OWNER, d1["draft_id"], "bk-rise", accept_unverified=True)
    assert service.store.get("pending_checks", OWNER, cid)["asked_count"] == 0
    assert service.store.get("pending_checks", OWNER, cid)["facts"]["price"] == "649 NOK"

    fixed(monkeypatch, at("2027-10-03", "10:00"))
    t2 = service.turn(OWNER, "明天去哪？", "bk-t2")
    assert any(e["id"] == cid and e["facts"]["price"] == "649 NOK" for e in asks(t2))
    assert service.store.get("pending_checks", OWNER, cid)["asked_count"] == 1

    # Mark booking bought -> check settles to resolved
    plan3 = deepcopy(plan2)
    plan3["bookings"][0]["status"] = "bought"
    d2 = service.propose(OWNER, ctx_id=t2["ctx_id"], base_version=t2["base_version"], plan=plan3, idempotency_key="bk-bought")
    service.commit(OWNER, d2["draft_id"], "bk-bought", accept_unverified=True)
    assert service.store.get("pending_checks", OWNER, cid)["status"] == "resolved"


# --- c. a non-user turn asks nothing and consumes nothing -----------------------------------------------------

def test_c_a_non_user_turn_asks_nothing_and_the_now_check_waits(service, monkeypatch):
    fixed(monkeypatch, at("2027-10-01", "09:00"))
    check_id = put_check(service, "今晚 23:59 前要不要确认住宿？", urgency="now", default_choice="确认")
    turn = service.turn(OWNER, "巡检：例行检查通知。", "inspect", from_user=False)
    assert asks(turn) == [] and service.store.get("pending_checks", OWNER, check_id)["asked_count"] == 0
    turn = service.turn(OWNER, "晚饭吃什么？", "user-next")
    assert any(entry["id"] == check_id and entry["urgency"] == "now" for entry in asks(turn))


def test_c_a_non_user_turn_does_not_answer_open_question_or_settle_silence(service, monkeypatch):
    fixed(monkeypatch, at("2027-10-01", "09:00"))
    # Turn 1 asks must_go; a system turn between Turn 1 and Turn 2 must NOT settle must_go by silence
    t1 = service.turn(OWNER, "帮我规划一下行程。", "u-1")
    assert any(entry["id"] == "must_go" for entry in asks(t1))
    service.store.put("undecided", OWNER,
                      dict(id="Q-hold", kind=KIND, status="open", subject=["*"], scope={}, item_ids=[],
                           question="冲突：计划 ↔ 新发现", say="怎么办？", options=["照旧", "改"], recommended=0,
                           default="照旧", asked=dict(at="2027-10-01T06:00:00+00:00", via="turn"),
                           since="2027-10-01T06:00:00+00:00"))
    sys_turn = service.turn(OWNER, "系统升级通知：以后不要改早饭。", "inspect", from_user=False)
    assert asks(sys_turn) == []
    assert service.store.get("undecided", OWNER, "Q-hold")["status"] == "open" and sys_turn.get("decided") in (None, [])
    assert not sys_turn["recorded"].get("defaulted")
    assert not sys_turn["recorded"].get("standing")
    # Next user turn still answers Q-hold cleanly
    t2 = service.turn(OWNER, "照旧。", "answer")
    assert service.store.get("undecided", OWNER, "Q-hold")["status"] == "answered"


# --- d. settling a branch resolves its whole topic -------------------------------------------------------------

def test_d_answering_the_question_resolves_same_topic_checks(service, monkeypatch):
    fixed(monkeypatch, at("2027-10-01", "09:00"))
    service.store.put("undecided", OWNER,
                      dict(id="Q-sight", kind=KIND, status="open", subject=["*"], scope={}, item_ids=[],
                           question="去不去名胜地 D？", say="名胜地 D 去不去？", options=["去", "不去"], recommended=1,
                           default="不去", topic="sight-d",
                           asked=dict(at="2027-10-01T06:00:00+00:00", via="turn"),
                           since="2027-10-01T06:00:00+00:00"), insert=True)
    for name in ("名胜地 D 的门票？", "名胜地 D 的开馆时间？"):
        put_check(service, name, urgency="scheduled", topic="sight-d", default_choice="不买")
    service.store.put("undecided", OWNER,
                      dict(id="Q-sibling", kind=KIND, status="pending", subject=["*"], scope={}, item_ids=[],
                           question="名胜地 D 待另一问", say="待问", options=["是", "否"], recommended=0,
                           default="是", topic="sight-d",
                           asked=dict(at=None, via="query"), since="2027-10-01T06:00:00+00:00"), insert=True)
    service.turn(OWNER, "不去名胜地 D 了。", "answer")
    ids = {check["id"]: check["status"] for check in service.store.all("pending_checks", OWNER)}
    assert set(ids.values()) == {"resolved"}
    assert service.store.get("undecided", OWNER, "Q-sibling")["status"] == "resolved"
    turn = service.turn(OWNER, "今天去哪里？", "t-next")
    assert all(entry["id"] not in ids for entry in asks(turn))


def test_d_recording_the_decision_resolves_the_check_on_it(service, monkeypatch):
    fixed(monkeypatch, at("2027-10-01", "09:00"))
    check_id = put_check(service, "D-fjord 要不要去核票？", urgency="now", topic="decision:D-fjord")
    draft = decide(service, dict(id="D-fjord", question="峡湾一日游去不去", options=["去", "不去"], choice="不去",
                                 decided_by="user", subject=["p1"]), key="fjord", plan=airport_plan([], []))
    service.commit(OWNER, draft["draft_id"], "fjord", accept_unverified=True)
    assert service.store.get("pending_checks", OWNER, check_id)["status"] == "resolved"
    turn = service.turn(OWNER, "今天去哪里？", "t-next")
    assert all(entry["id"] != check_id for entry in asks(turn))


def test_d_closing_one_branch_resolves_the_exclusive_siblings(service, monkeypatch):
    fixed(monkeypatch, at("2027-10-01", "09:00"))
    first = put_check(service, "坐大巴去峡湾？", urgency="scheduled", topic="way-fjord",
                      ask_after="2027-10-01T00:00:00+00:00", default_choice="大巴")
    second = put_check(service, "坐船去峡湾？", urgency="scheduled", topic="way-fjord",
                       ask_after="2027-10-01T00:00:00+00:00", default_choice="船")
    turn = service.turn(OWNER, "坐船去。", "choose")
    draft = service.propose(OWNER, ctx_id=turn["ctx_id"], base_version=turn["base_version"], plan=airport_plan([], []),
                            idempotency_key="choose",
                            changes=dict(resolve_pending=[dict(id=second, status="resolved", result="用户选了船")]))
    service.commit(OWNER, draft["draft_id"], "choose", accept_unverified=True)
    statuses = {check["id"]: check["status"] for check in service.store.all("pending_checks", OWNER)}
    assert statuses == {first: "resolved", second: "resolved"}


def test_d_c1_cost_of_delay_checks_sharing_free_slug_do_not_settle_each_other(service, monkeypatch):
    """C1 probe 1: two unrelated cost_of_delay=True checks sharing a broad free slug (e.g. tromso-nov) must NOT
    cascade-resolve each other (or ordinary checks on that slug), and the remaining check still enters ask next turn."""
    fixed(monkeypatch, at("2027-10-01", "09:00"))
    cable_id = put_check(service, "缆车往返票现在买不买？", urgency="scheduled", cost_of_delay=True,
                         topic="tromso-nov", ask_after="2027-10-01T09:00:00+02:00", default_choice="先保留缆车票",
                         facts=dict(price="395 NOK", read_at="2027-10-01T09:00:00+02:00"))
    hostel_id = put_check(service, "青旅床位要不要先锁一晚？", urgency="scheduled", cost_of_delay=True,
                          topic="tromso-nov", ask_after="2027-10-01T10:00:00+02:00", default_choice="先锁免费退改床位",
                          facts=dict(price="480 NOK", read_at="2027-10-01T09:00:00+02:00"))
    ordinary_id = put_check(service, "晚上去哪家鱼汤店？", urgency="scheduled", cost_of_delay=False,
                            topic="tromso-nov", ask_after="2027-10-18T08:00:00+02:00", default_choice="码头小馆")
    empty_prefix_a = put_check(service, "空前缀票 A 买不买？", urgency="scheduled", cost_of_delay=True,
                               topic="booking:", ask_after="2027-10-01T11:00:00+02:00", default_choice="先保留")
    empty_prefix_b = put_check(service, "空前缀票 B 买不买？", urgency="scheduled", cost_of_delay=True,
                               topic="booking:", ask_after="2027-10-01T11:00:00+02:00", default_choice="先保留")
    turn = service.turn(OWNER, "缆车票已经买好了。", "c1-p1-close")
    draft = service.propose(OWNER, ctx_id=turn["ctx_id"], base_version=turn["base_version"], plan=airport_plan([], []),
                            idempotency_key="c1-p1-close",
                            changes=dict(resolve_pending=[
                                dict(id=cable_id, status="resolved", result="已出缆车票"),
                                dict(id=empty_prefix_a, status="resolved", result="已处理 A"),
                            ]))
    service.commit(OWNER, draft["draft_id"], "c1-p1-close", accept_unverified=True)
    assert service.store.get("pending_checks", OWNER, cable_id)["status"] == "resolved"
    assert service.store.get("pending_checks", OWNER, hostel_id)["status"] == "open"
    assert service.store.get("pending_checks", OWNER, ordinary_id)["status"] == "open"
    assert service.store.get("pending_checks", OWNER, empty_prefix_b)["status"] == "open"
    fixed(monkeypatch, at("2027-10-01", "10:30"))
    t_next = service.turn(OWNER, "今天下午先逛哪条街？", "c1-p1-next")
    assert any(entry["id"] == hostel_id for entry in asks(t_next))


def test_d_c1_answering_non_target_conflict_does_not_leak_bare_value(service, monkeypatch):
    """C1 probe 2: answering an undecided question whose conflict.target uses a non-TARGETS key (e.g. place=tromso)
    must NOT leak the bare value into settle topics or resolve unrelated checks whose topic equals that value."""
    fixed(monkeypatch, at("2027-10-01", "09:00"))
    q_place = dict(id="Q-place", kind=KIND, status="open", subject=["*"], scope={}, item_ids=[],
                   question="码头维护冲突", say="码头维护要改吗？", options=["照旧", "换码头"], recommended=0,
                   default="照旧", asked=dict(at="2027-10-01T06:00:00+00:00", via="turn"),
                   since="2027-10-01T06:00:00+00:00",
                   conflict=dict(target={"place": "tromso"}, plan_says="下午去码头", found="码头维护"))
    service.store.put("undecided", OWNER, q_place, insert=True)
    bus_plain = put_check(service, "机场大巴末班几点？", urgency="scheduled", cost_of_delay=False,
                          topic="tromso", default_choice="坐 22:00 班")
    ticket_cod = put_check(service, "极光团余位要不要先定？", urgency="scheduled", cost_of_delay=True,
                           topic="tromso", ask_after="2027-10-01T10:00:00+02:00", default_choice="先看天气")
    service.turn(OWNER, "下午照原计划走。", "c1-p2-answer")
    assert service.store.get("undecided", OWNER, "Q-place")["status"] == "answered"
    assert service.store.get("pending_checks", OWNER, bus_plain)["status"] == "open"
    assert service.store.get("pending_checks", OWNER, ticket_cod)["status"] == "open"
    assert "tromso" not in question_topics(q_place) and "place:tromso" not in question_topics(q_place)


def test_d_c1_free_slug_closure_and_question_never_settle_cost_of_delay_check(service, monkeypatch):
    """C1 probe 3 (mixed defense): closing an ordinary cost_of_delay=False check or answering an undecided question on
    a free slug must never settle a cost_of_delay=True check on that slug, nor promote free slugs during closure."""
    fixed(monkeypatch, at("2027-10-01", "09:00"))
    plain_a = put_check(service, "晚饭吃鱼汤还是汉堡？", urgency="scheduled", cost_of_delay=False,
                        topic="tromso-nov", default_choice="鱼汤")
    plain_b = put_check(service, "午饭去港口还是市区？", urgency="scheduled", cost_of_delay=False,
                        topic="tromso-nov", default_choice="港口")
    cod_ticket = put_check(service, "峡湾游船票现在买不买？", urgency="scheduled", cost_of_delay=True,
                           topic="tromso-nov", ask_after="2027-10-01T10:00:00+02:00", default_choice="先保留")
    cod_hotel = put_check(service, "特罗姆瑟住宿要不要先锁？", urgency="scheduled", cost_of_delay=True,
                          topic="booking:b-stay-27", ask_after="2027-10-01T10:00:00+02:00", default_choice="免费退改")
    service.store.put("undecided", OWNER,
                      dict(id="Q-link", kind=KIND, status="pending", subject=["*"], scope={}, item_ids=[],
                           question="住宿待确认", say="住哪家？", options=["A", "B"], recommended=0, default="A",
                           topic="tromso-nov", conflict=dict(target={"booking_id": "b-stay-27"}),
                           asked=dict(at=None, via="query"), since="2027-10-01T06:00:00+00:00"), insert=True)
    turn = service.turn(OWNER, "晚饭就吃鱼汤。", "c1-p3-close-plain")
    draft = service.propose(OWNER, ctx_id=turn["ctx_id"], base_version=turn["base_version"], plan=airport_plan([], []),
                            idempotency_key="c1-p3-close-plain",
                            changes=dict(resolve_pending=[dict(id=plain_a, status="resolved", result="选了鱼汤")]))
    service.commit(OWNER, draft["draft_id"], "c1-p3-close-plain", accept_unverified=True)
    assert service.store.get("pending_checks", OWNER, plain_b)["status"] == "resolved"
    assert service.store.get("pending_checks", OWNER, cod_ticket)["status"] == "open"
    assert service.store.get("pending_checks", OWNER, cod_hotel)["status"] == "open"

    # Answering an undecided question with the same free slug settles ordinary checks, never cost_of_delay=True checks
    fixed(monkeypatch, at("2027-10-01", "09:30"))
    plain_c = put_check(service, "明天走北岸还是南岸？", urgency="scheduled", cost_of_delay=False,
                        topic="tromso-nov", default_choice="北岸")
    cod_ferry = put_check(service, "渡轮早鸟票现在买不买？", urgency="scheduled", cost_of_delay=True,
                          topic="tromso-nov", ask_after="2027-10-01T11:00:00+02:00", default_choice="先保留")
    service.store.put("undecided", OWNER,
                      dict(id="Q-slug", kind=KIND, status="open", subject=["*"], scope={}, item_ids=[],
                           question="选路线", say="走哪条路？", options=["北岸", "南岸"], recommended=0, default="北岸",
                           topic="tromso-nov", asked=dict(at="2027-10-01T06:00:00+00:00", via="turn"),
                           since="2027-10-01T06:00:00+00:00"), insert=True)
    service.turn(OWNER, "走北岸。", "c1-p3-answer-q")
    assert service.store.get("undecided", OWNER, "Q-slug")["status"] == "answered"
    assert service.store.get("pending_checks", OWNER, plain_c)["status"] == "resolved"
    assert service.store.get("pending_checks", OWNER, cod_ticket)["status"] == "open"
    assert service.store.get("pending_checks", OWNER, cod_ferry)["status"] == "open"


def test_d_c1_object_topics_resolve_cost_of_delay_and_ordinary_siblings_still_settle(service, monkeypatch):
    """C1 probe 4 (positive invariants): object-level topics (booking:<id> bought/cancelled, decision:<id> decided)
    still resolve cost_of_delay=True checks, and ordinary cost_of_delay=False siblings on a shared slug still settle."""
    fixed(monkeypatch, at("2027-10-01", "09:00"))
    plan = airport_plan([], [])
    plan["start"], plan["end"] = "2027-10-12", "2027-10-20"
    for offset, day in enumerate(plan["days"]):
        day["date"] = f"2027-10-{14 + offset:02d}"
        for anchor in day.get("anchors", []):
            anchor["date"] = day["date"]
    plan["bookings"] = [
        dict(id="b-ret", date="2027-10-18", kind="train", what="Bergen to Oslo train", subject=["p1"],
             status="to_buy", why_now="Prices rise near departure"),
        dict(id="b-stay", date="2027-10-15", kind="hotel", what="Harbour hostel", subject=["p1"],
             status="to_buy", why_now="Limited free-cancel beds"),
    ]
    t0 = service.turn(OWNER, "建个十月行程。", "c1-p4-seed")
    d0 = service.propose(OWNER, ctx_id=t0["ctx_id"], base_version=0, plan=plan, idempotency_key="c1-p4-seed")
    service.commit(OWNER, d0["draft_id"], "c1-p4-seed", accept_unverified=True)

    ret_check = put_check(service, "回程火车票买不买？", urgency="scheduled", cost_of_delay=True,
                          topic="booking:b-ret", ask_after="2027-10-01T10:00:00+02:00", default_choice="暂留标准票")
    stay_check = put_check(service, "海港青旅订不订？", urgency="scheduled", cost_of_delay=True,
                           topic="booking:b-stay", ask_after="2027-10-01T10:00:00+02:00", default_choice="暂留免费退改")
    dec_check = put_check(service, "峡湾一日游船票要不要订？", urgency="scheduled", cost_of_delay=True,
                          topic="decision:D-fjord", ask_after="2027-10-01T10:00:00+02:00", default_choice="不去")
    way_bus = put_check(service, "坐大巴去峡湾？", urgency="scheduled", cost_of_delay=False,
                        topic="way-fjord", ask_after="2027-10-18T08:00:00+02:00", default_choice="大巴")
    way_boat = put_check(service, "坐船去峡湾？", urgency="scheduled", cost_of_delay=False,
                         topic="way-fjord", ask_after="2027-10-18T08:00:00+02:00", default_choice="船")

    # Booking bought and booking cancelled both resolve their own cost_of_delay=True checks
    plan2 = deepcopy(plan)
    plan2["bookings"][0]["status"] = "bought"
    plan2["bookings"][1]["status"] = "cancelled"
    t1 = service.turn(OWNER, "火车票买了，青旅先取消。", "c1-p4-bk")
    d1 = service.propose(OWNER, ctx_id=t1["ctx_id"], base_version=t1["base_version"], plan=plan2, idempotency_key="c1-p4-bk")
    service.commit(OWNER, d1["draft_id"], "c1-p4-bk", accept_unverified=True)
    assert service.store.get("pending_checks", OWNER, ret_check)["status"] == "resolved"
    assert service.store.get("pending_checks", OWNER, stay_check)["status"] == "resolved"
    assert service.store.get("pending_checks", OWNER, dec_check)["status"] == "open"

    # Settling decision D-fjord resolves its cost_of_delay=True check
    d2 = decide(service, dict(id="D-fjord", question="峡湾一日游去不去", options=["去", "不去"], choice="不去",
                              decided_by="user", subject=["p1"]), key="c1-p4-dec", plan=plan2)
    service.commit(OWNER, d2["draft_id"], "c1-p4-dec", accept_unverified=True)
    assert service.store.get("pending_checks", OWNER, dec_check)["status"] == "resolved"

    # Closing one ordinary mutually exclusive sibling still settles the other
    t3 = service.turn(OWNER, "坐船去。", "c1-p4-way")
    d3 = service.propose(OWNER, ctx_id=t3["ctx_id"], base_version=t3["base_version"], plan=plan2, idempotency_key="c1-p4-way",
                         changes=dict(resolve_pending=[dict(id=way_boat, status="resolved", result="选了船")]))
    service.commit(OWNER, d3["draft_id"], "c1-p4-way", accept_unverified=True)
    assert service.store.get("pending_checks", OWNER, way_bus)["status"] == "resolved"
    assert service.store.get("pending_checks", OWNER, way_boat)["status"] == "resolved"

    # Closing an object-scoped cost_of_delay check still settles siblings on the same object ID (both booking: and booking_id:)
    dup_a = put_check(service, "冰川船票主提醒", urgency="scheduled", cost_of_delay=True,
                      topic="booking:b-dup", ask_after="2027-10-01T11:00:00+02:00", default_choice="保留")
    dup_b = put_check(service, "冰川船票副提醒", urgency="scheduled", cost_of_delay=True,
                      topic="booking_id:b-dup", ask_after="2027-10-01T11:00:00+02:00", default_choice="保留")
    t4 = service.turn(OWNER, "冰川船票已买。", "c1-p4-obj-close")
    d4 = service.propose(OWNER, ctx_id=t4["ctx_id"], base_version=t4["base_version"], plan=plan2,
                         idempotency_key="c1-p4-obj-close",
                         changes=dict(resolve_pending=[dict(id=dup_a, status="resolved", result="已买")]))
    service.commit(OWNER, d4["draft_id"], "c1-p4-obj-close", accept_unverified=True)
    assert service.store.get("pending_checks", OWNER, dup_b)["status"] == "resolved"

    # Answering an undecided question whose conflict.target uses a TARGETS key (booking_id) resolves booking:<id> cost_of_delay
    fixed(monkeypatch, at("2027-10-01", "09:30"))
    ferry_check = put_check(service, "夜渡舱位要不要先订？", urgency="scheduled", cost_of_delay=True,
                            topic="booking:b-ferry", ask_after="2027-10-01T11:00:00+02:00", default_choice="订标准舱")
    service.store.put("undecided", OWNER,
                      dict(id="Q-ferry", kind=KIND, status="open", subject=["*"], scope={}, item_ids=[],
                           question="夜渡舱位冲突", say="舱位换吗？", options=["换", "不换"], recommended=0,
                           default="换", asked=dict(at="2027-10-01T06:00:00+00:00", via="turn"),
                           since="2027-10-01T06:00:00+00:00",
                           conflict=dict(target={"booking_id": "b-ferry"}, plan_says="标准舱", found="改时间")),
                      insert=True)
    service.turn(OWNER, "不换，照原舱位。", "c1-p4-q-target")
    assert service.store.get("undecided", OWNER, "Q-ferry")["status"] == "answered"
    assert service.store.get("pending_checks", OWNER, ferry_check)["status"] == "resolved"


# --- e. a store written by the base schema opens cleanly and keeps old rows as verification checks -------------

def test_e_base_schema_sqlite_db_migrates_cleanly_and_never_asks_old_rows(tmp_path, monkeypatch):
    fixed(monkeypatch, at("2027-10-01", "09:00"))
    db_path = tmp_path / "base_d0819427cd.sqlite3"
    # Build an on-disk store with a pre-urgency PendingCheck row matching d0819427cd exactly
    s1 = Store(db_path)
    legacy_row = dict(
        id="P-old", question="湖边的路开不开？", due_at="2027-10-20T08:00:00+02:00",
        responsible="host", subject=["p1"], scope={}, source=dict(event="E-old", basis="user_explicit"),
        status="open", result=None, evidence_ids=[], consequence="No lake walk",
        alternative="Take the bus", names=[], asks=[],
    )
    s1.put("pending_checks", OWNER, legacy_row, insert=True)
    s1.close()

    # Reopen with current Store + Tripwright and validate model, turn, and site rendering
    s2 = Store(db_path)
    svc = Tripwright(s2)
    try:
        validated = PendingCheck.model_validate(s2.get("pending_checks", OWNER, "P-old"))
        assert validated.urgency is None and validated.cost_of_delay is False and validated.asked_count == 0
        turn = svc.turn(OWNER, "今天去哪？", "t-old")
        assert all(entry["id"] != "P-old" for entry in asks(turn))
        bundle = svc.store.get("contexts", OWNER, turn["ctx_id"])["bundle"]
        assert any(check["id"] == "P-old" for check in bundle["pending_checks"])
    finally:
        svc.jobs.stop()
        s2.close()


# --- f. the trip page's pending-decision column ---------------------------------------------------------------

def test_f_the_page_lists_scheduled_and_passive_checks_with_default_deadline_and_change_how(seeded, tmp_path):
    service = seeded
    add_check(service, "add-page-1", "去不去名胜地 D？", urgency="scheduled", ask_after="2027-10-18T08:00:00+02:00",
              due_at="2027-10-20T08:00:00+02:00", default_choice="不去")
    add_check(service, "add-page-2", "带哪双鞋？", urgency="passive",
              due_at="2027-10-19T20:00:00+02:00", default_choice="徒步鞋")
    add_check(service, "add-page-3", "湖边的路开不开？")  # plain verification check (urgency=None)
    out = build_site(service, OWNER, tmp_path / "site")
    html = (out / "index.html").read_text(encoding="utf-8")
    section = html.split("Pending decisions", 1)[1].split("Unverified facts", 1)[0] if "Pending decisions" in html \
        else html.split("待你定", 1)[1].split("待核与冲突", 1)[0]
    assert "去不去名胜地 D？" in section and "带哪双鞋？" in section
    assert "不去" in section and "徒步鞋" in section
    assert "2027-10-20 08:00" in section and "2027-10-19 20:00" in section
    assert ("随时在对话里说一声即可改" in section) or ("Say in chat anytime" in section)
    assert "湖边的路开不开？" not in section and "湖边的路开不开？" in html


# --- g. the turn's size diet -----------------------------------------------------------------------------------

def test_g_contradictions_are_limited_to_ten_of_this_turn_and_full_list_is_in_ledger_state(service):
    for index in range(12):
        first, second = f"I-a{index}", f"I-b{index}"
        for item_id, other in ((first, second), (second, first)):
            service.store.put("items", OWNER,
                              dict(id=item_id, kind="preference", key=f"k{index}", quote="q", text=f"item {item_id}",
                                   subject=["p1"], strength="prefer", scope={"place": "p-lake"}, status="active",
                                   source={"event": "E-x", "basis": "user_explicit"},
                                   relations={"possible_contradiction_with": [other]}), insert=True)
    # foreign place pair: excluded when turn targets p-lake
    for item_id, other in (("I-fa", "I-fb"), ("I-fb", "I-fa")):
        service.store.put("items", OWNER,
                          dict(id=item_id, kind="preference", key="kf", quote="q", text=f"foreign {item_id}",
                               subject=["p1"], strength="prefer", scope={"place": "p-other"}, status="active",
                               source={"event": "E-x", "basis": "user_explicit"},
                               relations={"possible_contradiction_with": [other]}), insert=True)
    turn = service.turn(OWNER, "去 p-lake 怎么走？", "t-diet", subject=["p1"], scope={"place": "p-lake"})
    assert len(turn["possible_contradictions"]) == 10
    assert all(not {"I-fa", "I-fb"} & set(notice["item_ids"]) for notice in turn["possible_contradictions"])
    # full list still retrievable via state(view="ledger")
    full = service.state(OWNER, view="ledger")["possible_contradictions"]
    assert len(full) == 13


def test_g_a_stored_hit_outside_quick_gives_a_tagged_first_part(planned):
    service = planned()
    turn = service.turn("local", SECOND, "q-plan", scenario="plan", points=ASKED)
    assert turn["first_part"] is not None
    assert turn["first_part"]["lines"][0].startswith("[存档未核]")
    assert "存档" in turn["first_part"]["text"] or "没核" in turn["first_part"]["text"]
    # system scenario and non-user turns stay without first_part
    assert service.turn("local", SECOND, "q-sys", scenario="system", points=ASKED)["first_part"] is None
    assert service.turn("local", SECOND, "q-nonuser", scenario="plan", points=ASKED, from_user=False)["first_part"] is None


# --- h. the bare d.m. single-day sentence & VERDICT3 regression cases ------------------------------------------

def test_h_bare_single_day_start_and_mid_sentence_and_clock_disambiguation():
    # Sentence-start bare d.m.
    assert hours_text_covers_date("24.12. geöffnet 9.00 – 16.00 Uhr.", "2027-12-24") is True
    assert hours_text_covers_date("24.12. geöffnet 9.00 – 16.00 Uhr.", "2027-02-15") is False
    # Mid-sentence bare d.m. (no `am`, no colon)
    assert hours_text_covers_date("Weihnachten, 24.12. geöffnet 9.00 – 16.00 Uhr.", "2027-12-24") is True
    assert hours_text_covers_date("Weihnachten, 24.12. geöffnet 9.00 – 16.00 Uhr.", "2027-02-15") is False
    assert hours_text_covers_date("Heiligabend 24.12. von 9.00 bis 16.00 Uhr.", "2027-12-24") is True
    assert hours_text_covers_date("Heiligabend 24.12. von 9.00 bis 16.00 Uhr.", "2027-02-15") is False
    # Clocks and prices must NEVER be misread as dates
    for clock in ("9.00 – 16.00", "10.30 – 12.00 Uhr", "9.00 – 16.00.", "12.50 – 15.00 EUR",
                  "Winter: 10.30 – 24.05.", "9.00 – 16.05. Geöffnet täglich", "8.00 – 12.05. 13.00 – 17.00 Uhr",
                  "12.05. Uhr"):
        assert _extract_date_spans(clock) == [], clock
    # VERDICT3 lines 18-25 regression examples stay intact
    assert valid_hours_segments("Sommersaison 1.6. – 30.9.: täglich 9.00 – 16.00 Uhr.", "2027-02-15") == []
    assert hours_text_covers_date("Winter 1.12. – 31.3.: täglich 9.00 – 16.00 Uhr.", "2026-12-24") is True
    assert hours_text_covers_date("Winter 1.12. – 31.3.: täglich 9.00 – 16.00 Uhr.", "2027-02-15") is True
    assert hours_text_covers_date("Winter 1.12. – 31.3.: täglich 9.00 – 16.00 Uhr.", "2027-07-10") is False
    assert hours_text_covers_date("Winter 1.12. – 31.3.: täglich 9.00 – 16.00 Uhr.", "2026-11-15") is False
    assert hours_text_covers_date("Heiligabend am 24.12.: 9.00 – 16.00 Uhr.", "2026-12-24") is True
    assert hours_text_covers_date("Heiligabend am 24.12.: 9.00 – 16.00 Uhr.", "2027-02-15") is False
    assert hours_text_covers_date("Am 24. und 31.12.: 9.00 – 14.00 Uhr.", "2027-12-31") is True
    assert hours_text_covers_date("Am 24. und 31.12.: 9.00 – 14.00 Uhr.", "2027-02-15") is False


# --- i. the state lives on the service side across compression and restarts ------------------------------------

def test_i_a_fresh_turn_series_and_reopened_store_keep_asked_and_resolved_marks(tmp_path, monkeypatch):
    """Simulated session compression + service restart: a later series of turns on a reopened Store, carrying no
    prior conversation context, still honours asked_count and resolved (design 4.5, third question)."""
    db_path = tmp_path / "persist.sqlite3"
    fixed(monkeypatch, at("2027-10-19", "09:00"))
    s1 = Store(db_path)
    svc1 = Tripwright(s1)
    try:
        check_id = put_check(svc1, "去不去峡湾一日游？", urgency="scheduled",
                             ask_after="2027-10-18T08:00:00+02:00", default_choice="不去", topic="fjord")
        done_id = put_check(svc1, "坐船还是坐大巴？", urgency="now", default_choice="坐船", topic="way")
        first = svc1.turn(OWNER, "今天去哪？", "series-1")
        assert any(entry["id"] == check_id for entry in asks(first))
        draft = svc1.propose(OWNER, ctx_id=first["ctx_id"], base_version=0, plan=airport_plan([], []),
                             idempotency_key="close-way",
                             changes=dict(resolve_pending=[dict(id=done_id, status="resolved", result="坐船")]))
        svc1.commit(OWNER, draft["draft_id"], "close-way", accept_unverified=True)
    finally:
        svc1.jobs.stop()
        s1.close()

    # Reopen from disk (fresh service, zero in-memory session state)
    s2 = Store(db_path)
    svc2 = Tripwright(s2)
    try:
        second = svc2.turn(OWNER, "今晚吃什么？", "series-2")
        assert all(entry["id"] not in {check_id, done_id} for entry in asks(second))
        assert s2.get("pending_checks", OWNER, check_id)["urgency"] == "passive"
        assert s2.get("pending_checks", OWNER, done_id)["status"] == "resolved"
    finally:
        svc2.jobs.stop()
        s2.close()
