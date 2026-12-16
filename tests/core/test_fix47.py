"""PR #47 (fix47): what the service tells a host about accept_unverified is true and says the same everywhere.

pr46-review found two receipts that sent a host down a path the service then refused: propose's `commit` line said
"without accept_unverified" and a verifier report arriving after it made commit need it; UNBOUND_HOURS taught staging
ahead of propose, which fails once a plan is saved. And three texts disagreed with propose's verify-first steps: the
role file ("commit with accept_unverified=true in the same turn"), the commit tool ("the user agreed after seeing
them") and the proactive refusal (only "commit with accept_unverified"). The gates themselves are unchanged.

Invented 2027 Graz trip and example.org pages only (fixtures from test_fix46).
"""
from __future__ import annotations

import asyncio
from pathlib import Path

import pytest
from test_fix46 import BOULDER, _plan, host_commit, trip, web  # noqa: F401  (trip is a fixture)

from tripwright.adapters.mcp import create_server
from tripwright.query import UNBOUND_HOURS, UNBOUND_HOURS_SAVED
from tripwright.service import Tripwright
from tripwright.storage import Store

ROOT = Path(__file__).resolve().parents[2]
QUOTE = "Bouldern ist jeden Tag von 9.00 bis 23.00 Uhr möglich"


# 1. The commit line and the verifier's verdict ----------------------------------------------------------------------

def test_commit_line_defers_to_an_incomplete_verifier_report_and_is_not_repeated_after_it(trip):
    """pr46-review's sequence: propose (nothing outside unverified) -> deep_check -> the verifier reports incomplete ->
    a plain commit is refused. The line now names that case, result's report.next says to add accept_unverified, and
    the same draft proposed again carries no line."""
    t = trip.turn("alice", "先把格拉茨这两天的框架存下来", "t", scenario="plan")
    draft = trip.propose("alice", ctx_id=t["ctx_id"], base_version=0, plan=_plan(empty=True), idempotency_key="frame")
    assert "不带 accept_unverified" in draft["commit"] and "核对员报 incomplete" in draft["commit"]
    assert "report.next" in draft["commit"]
    trip.jobs.run_once("alice")
    answer = trip.result("alice", draft["job_id"], report=dict(verdict="incomplete", unchecked=["第二天的缆车班次没核到"]))
    assert answer["result"]["report"]["recorded"] and "commit(accept_unverified=true)" in answer["result"]["report"]["next"]
    with pytest.raises(ValueError, match="verifier could not check"):
        host_commit(trip, draft["draft_id"])  # the gate is unchanged
    again = trip.propose("alice", ctx_id=t["ctx_id"], base_version=0, plan=_plan(empty=True), idempotency_key="frame")
    assert again["draft_id"] == draft["draft_id"] and "commit" not in again
    version = host_commit(trip, draft["draft_id"], accept_unverified=True)
    assert version["verifier"]["verdict"] == "incomplete"


def test_a_passed_report_still_needs_no_accept_unverified(trip):
    t = trip.turn("alice", "先把格拉茨这两天的框架存下来", "t", scenario="plan")
    draft = trip.propose("alice", ctx_id=t["ctx_id"], base_version=0, plan=_plan(empty=True), idempotency_key="frame")
    trip.jobs.run_once("alice")
    trip.result("alice", draft["job_id"], report=dict(verdict="passed"))
    again = trip.propose("alice", ctx_id=t["ctx_id"], base_version=0, plan=_plan(empty=True), idempotency_key="frame")
    assert again["draft_id"] == draft["draft_id"] and "不带 accept_unverified" in again["commit"]  # still true after passed
    assert host_commit(trip, draft["draft_id"])["accept_unverified"] is False


def test_in_the_proactive_mode_the_verifier_refusal_does_not_wait_for_the_user(trip):
    """The default mode: result's report.next says commit(accept_unverified=true) and tell the user; the refusal of a
    plain commit said "With the user's agreement", which the proactive mode does not wait for."""
    t = trip.turn("alice", "先把格拉茨这两天的框架存下来", "t", scenario="plan")
    draft = trip.propose("alice", ctx_id=t["ctx_id"], base_version=0, plan=_plan(empty=True), idempotency_key="frame")
    trip.jobs.run_once("alice")
    trip.result("alice", draft["job_id"], report=dict(verdict="incomplete", unchecked=["第二天的缆车班次没核到"]))
    with pytest.raises(ValueError, match="verifier could not check") as refused:
        host_commit(trip, draft["draft_id"])
    assert "With the user's agreement" not in str(refused.value)
    assert "Commit with accept_unverified=true and say each unchecked item in the answer" in str(refused.value)


def test_in_the_cautious_mode_the_verifier_refusal_still_asks_for_the_users_agreement(trip, monkeypatch):
    monkeypatch.setenv("TRIPWRIGHT_SAVE_UNVERIFIED", "ask")
    t = trip.turn("alice", "先把格拉茨这两天的框架存下来", "t", scenario="plan")
    draft = trip.propose("alice", ctx_id=t["ctx_id"], base_version=0, plan=_plan(empty=True), idempotency_key="frame")
    trip.jobs.run_once("alice")
    trip.result("alice", draft["job_id"], report=dict(verdict="incomplete", unchecked=["第二天的缆车班次没核到"]))
    with pytest.raises(ValueError, match="With the user's agreement, commit with accept_unverified=true"):
        host_commit(trip, draft["draft_id"])


# 2. Unbound hours with a plan already saved -----------------------------------------------------------------------

def test_unbound_hours_with_a_saved_plan_teaches_propose_first_and_that_path_commits_plainly(trip):
    """pr46-review's sequence: a plan is saved, no draft; an hours record without a target; staging as UNBOUND_HOURS
    taught failed with "Fact target is absent from this plan or date" and no direction."""
    t = trip.turn("alice", "先把格拉茨这两天的框架存下来", "t", scenario="plan")
    frame = trip.propose("alice", ctx_id=t["ctx_id"], base_version=0, plan=_plan(empty=True), idempotency_key="frame")
    assert host_commit(trip, frame["draft_id"])["number"] == 1

    record = web(trip, type="opening_hours", read_from="page", url=BOULDER, quote=QUOTE, claim="Felsblock hours")
    assert record["status"] == "sourced" and record["notice"] == UNBOUND_HOURS_SAVED
    assert "propose first" in record["notice"] and "to stage it" not in record["notice"]
    # the same record sent again says the same
    assert web(trip, type="opening_hours", read_from="page", url=BOULDER, quote=QUOTE, claim="Felsblock hours")["notice"] == UNBOUND_HOURS_SAVED
    # a host that stages anyway is refused with the way forward
    with pytest.raises(ValueError, match="Propose the plan with that block first"):
        web(trip, type="opening_hours", read_from="page", url=BOULDER, quote=QUOTE, claim="Felsblock hours",
            target=dict(block_id="d1-boulder", date="2027-02-15", fact="opening_hours", place_id="felsblock"))

    t2 = trip.turn("alice", "加上 Felsblock 抱石和 Hangbahn 缆车", "t2", scenario="plan")
    draft = trip.propose("alice", ctx_id=t2["ctx_id"], base_version=1, plan=_plan(), idempotency_key="full")
    calls = {call["arguments"]["target"]["block_id"]: call["arguments"] for call in draft["tell_user"]["verify"]}
    assert web(trip, **dict(calls["d1-boulder"], url=BOULDER, quote=QUOTE))["status"] == "sourced"
    from test_fix46 import CABLE
    assert web(trip, **dict(calls["d2-cable"], url=CABLE, quote="January 1 – February 28 9:00 a.m. – 4:00 p.m."))["status"] == "sourced"
    version = host_commit(trip, draft["draft_id"])
    assert version["number"] == 2 and version["accept_unverified"] is False


def test_before_any_plan_the_staging_advice_stays(trip):
    trip.turn("alice", "格拉茨抱石馆几点开？", "t", scenario="plan")
    assert web(trip, type="opening_hours", read_from="page", url=BOULDER, quote=QUOTE, claim="hours")["notice"] == UNBOUND_HOURS


# 3. The texts that spoke about accept_unverified -----------------------------------------------------------------

OLD_ROLE = "then commit with `accept_unverified=true` in the same turn"


def test_role_file_and_its_generated_skill_say_verify_first():
    for path in ("src/tripwright/agents/roles/tripwright-main.md", "skills/tripwright-main/references/tools.md"):
        text = (ROOT / path).read_text(encoding="utf-8")
        assert OLD_ROLE not in text, path
        assert "Record the `verify` ones first" in text and "only for the facts no official page could check" in text, path


def test_commit_tool_description_tells_the_two_modes_apart(tmp_path):
    store = Store(tmp_path / "d.sqlite3")
    service = Tripwright(store)
    try:
        server = create_server(service, local_user="local", manage_jobs=False)
        tools = {tool.name: tool for tool in asyncio.run(server.list_tools())}
        description = tools["commit"].description
        assert "states that the user agreed after seeing them" not in description
        assert "in the proactive mode after recording tell_user.verify" in description
        assert "in the cautious mode once the user agreed via turn" in description
        assert len(description) <= 400
    finally:
        service.jobs.stop()
        store.close()


def test_the_proactive_refusal_says_to_record_the_checkable_facts_first(trip):
    t = trip.turn("alice", "排格拉茨两天", "t", scenario="plan")
    draft = trip.propose("alice", ctx_id=t["ctx_id"], base_version=0, plan=_plan(), idempotency_key="p")
    with pytest.raises(ValueError) as refused:
        host_commit(trip, draft["draft_id"])
    text = str(refused.value)
    assert "Record first the facts that say How to verify, then commit again." in text
    assert text.index("How to verify") < text.index("Commit with accept_unverified=true to save it with them")
