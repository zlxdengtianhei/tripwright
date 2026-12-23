"""PR #44 continuation (trial-fixes9): actionable opening-hours remediation in receipts,
automatic recognition of bound opening-hours web_evidence across propose/commit/recheck,
PLAN_VENUES target hint, and two-step end-to-end verification flow.

All fixtures use invented 2027 Salzburg trips only.
"""
from __future__ import annotations

import asyncio
import json
import re
import time
from copy import deepcopy

import httpx
import pytest

from tripwright import fares
from tripwright.adapters.mcp import create_server
from tripwright.agents import server_instructions
from tripwright.checks import check_plan
from tripwright.providers.pages import PageReader
from tripwright.query import QueryRouter
from tripwright.service import AFTER_OPEN, OPEN_FIRST, PLAN_VENUES, SAY_BEFORE_SAVE, Tripwright
from tripwright.site import build_site
from tripwright.storage import Store


def _is_subsequence(needle: str, haystack: str) -> bool:
    it = iter(haystack)
    return all(ch in it for ch in needle)


def _page_reader(pages: dict[str, tuple[int, str, str]]) -> tuple[PageReader, httpx.AsyncClient]:
    async def handle(request: httpx.Request) -> httpx.Response:
        status, ctype, body = pages.get(str(request.url), (404, "text/plain", "not found"))
        return httpx.Response(status, headers={"content-type": ctype}, text=body)

    client = httpx.AsyncClient(transport=httpx.MockTransport(handle))
    return PageReader(client=client, check_address=False), client


def _single_gym_plan(*, start: str = "10:00", end: str = "12:00") -> dict:
    return dict(
        id="2027-04-salzburg",
        title="Salzburg Climbing 2027",
        start="2027-04-10",
        end="2027-04-11",
        timezone="Europe/Vienna",
        areas=["salzburg"],
        people=[dict(id="p1", name="Alex")],
        places=[
            dict(
                id="nordwand-gym",
                name="Nordwand Climbing Gym",
                name_local="Nordwand Kletterzentrum, Bergstraße 5, Salzburg",
                area="salzburg",
                kind="climbing",
                coords=[47.8095, 13.0550],
            ),
            dict(
                id="alpine-museum",
                name="Alpine Museum",
                name_local="Alpenmuseum Salzburg",
                area="salzburg",
                kind="museum",
                coords=[47.7985, 13.0470],
            ),
        ],
        days=[
            dict(
                date="2027-04-10",
                title="Gym Day",
                area="salzburg",
                plans=[
                    dict(
                        name="Main",
                        tracks=[
                            dict(
                                subject=["p1"],
                                blocks=[
                                    dict(
                                        id="d1-gym",
                                        start=start,
                                        end=end,
                                        kind="visit",
                                        place="nordwand-gym",
                                    ),
                                ],
                            )
                        ],
                    )
                ],
            )
        ],
    )


def _multi_block_plan() -> dict:
    plan = _single_gym_plan()
    plan["days"][0]["plans"][0]["tracks"][0]["blocks"].extend([
        dict(
            id="d1-museum",
            start="14:00",
            end="16:00",
            kind="visit",
            place="alpine-museum",
            transfer_minutes=20,
        ),
        dict(
            id="d1-gym-eve",
            start="18:00",
            end="20:00",
            kind="visit",
            place="nordwand-gym",
            transfer_minutes=20,
        ),
    ])
    plan["days"].append(
        dict(
            date="2027-04-11",
            title="Second Gym Day",
            area="salzburg",
            plans=[
                dict(
                    name="Main",
                    tracks=[
                        dict(
                            subject=["p1"],
                            blocks=[
                                dict(
                                    id="d2-gym",
                                    start="10:00",
                                    end="12:00",
                                    kind="visit",
                                    place="nordwand-gym",
                                ),
                            ],
                        )
                    ],
                )
            ],
        )
    )
    return plan


# ======================================================================================
# Item 4: End-to-end two-step host flow: propose (unverified) -> web_evidence -> commit
# ======================================================================================

def test_item4_e2e_two_step_propose_web_evidence_commit_without_accept_unverified(tmp_path, monkeypatch):
    monkeypatch.setenv("TRIPWRIGHT_NOW", "2027-04-08T10:00:00+02:00")
    monkeypatch.setenv("TRIPWRIGHT_NOW_SET_AT", str(time.time()))
    monkeypatch.setenv("TRIPWRIGHT_SAVE_UNVERIFIED", "ask")
    reader, client = _page_reader({
        "https://nordwand.example.org/hours": (
            200, "text/html",
            "<html><body><h1>Nordwand Kletterzentrum</h1><p>Open Tue-Sun 09:00-21:00.</p></body></html>",
        ),
    })
    store = Store(tmp_path / "e2e_two_step.sqlite3")
    service = Tripwright(store, query_router=QueryRouter(store, pages=reader))
    try:
        # Step 1: turn + propose -> unverified receipt directly supplies the exact call + target
        t0 = service.turn("alice", "Plan a Salzburg climbing day on 2027-04-10.", "t0", scenario="plan")
        draft0 = service.propose("alice", ctx_id=t0["ctx_id"], base_version=0, plan=_single_gym_plan(), idempotency_key="d0")
        unverified_oh = next(c for c in draft0["checks"]["unverified"] if c["id"] == "evidence:2027-04-10:d1-gym:opening_hours")
        assert "No opening-hours provider" in unverified_oh["reason"]
        assert "web_evidence" in unverified_oh["reason"] and "target" in unverified_oh["reason"]
        rec = unverified_oh["record"]
        assert rec["kind"] == "web_evidence"
        assert rec["arguments"]["type"] == "opening_hours"
        assert rec["arguments"]["read_from"] == "page"
        assert rec["arguments"]["target"] == dict(
            block_id="d1-gym",
            date="2027-04-10",
            fact="opening_hours",
            place_id="nordwand-gym",
            draft_id=draft0["draft_id"],
        )
        # Same copyable call is surfaced right on ask_user.verify
        assert draft0["ask_user"]["verify"][0]["id"] == unverified_oh["id"]
        assert draft0["ask_user"]["verify"][0]["arguments"]["target"] == rec["arguments"]["target"]

        # Step 2: host copies receipt's call verbatim, fills only url/quote/claim (NO evidence_ids edit!)
        call_args = dict(
            rec["arguments"],
            url="https://nordwand.example.org/hours",
            quote="Open Tue-Sun 09:00-21:00.",
            claim="Nordwand Kletterzentrum is open 09:00-21:00 on 2027-04-10",
        )
        ev_res = asyncio.run(service.query("alice", rec["kind"], call_args))
        assert ev_res["status"] == "sourced"
        assert ev_res["evidence"]["facts"] == ["opening_hours"]

        # Step 3: commit the SAME draft WITHOUT accept_unverified and WITHOUT re-proposing!
        v1 = service.commit("alice", draft0["draft_id"], "c0", accept_unverified=False, ask_first=True)
        assert v1["number"] == 1
        assert v1["accept_unverified"] is False
        oh_passed = next(c for c in v1["checks"]["checks"] if c["id"] == "evidence:2027-04-10:d1-gym:opening_hours")
        assert oh_passed["status"] == "passed"
        assert "record" not in oh_passed

        # Same two-step flow when moving an already-committed block to a new time (14:00-16:00)
        t1 = service.turn("alice", "Move climbing to 14:00-16:00.", "t1", scenario="replan")
        draft1 = service.propose("alice", ctx_id=t1["ctx_id"], base_version=1,
                                 plan=_single_gym_plan(start="14:00", end="16:00"), idempotency_key="d1")
        unv1 = next(c for c in draft1["checks"]["unverified"] if c["id"] == "evidence:2027-04-10:d1-gym:opening_hours")
        assert unv1["record"]["arguments"]["target"]["draft_id"] == draft1["draft_id"]
        ev_res1 = asyncio.run(service.query("alice", unv1["record"]["kind"], dict(
            unv1["record"]["arguments"],
            url="https://nordwand.example.org/hours",
            quote="Open Tue-Sun 09:00-21:00.",
            claim="Nordwand Kletterzentrum is open 09:00-21:00 on 2027-04-10 (afternoon slot)",
        )))
        assert ev_res1["status"] == "sourced"
        v2 = service.commit("alice", draft1["draft_id"], "c1", accept_unverified=False, ask_first=True)
        assert v2["number"] == 2 and v2["accept_unverified"] is False
    finally:
        service.jobs.stop()
        asyncio.run(client.aclose())
        store.close()


# ======================================================================================
# Item 1: Receipts in commit refusal, recheck / deep_check, and opening query
# ======================================================================================

def test_item1_commit_refusal_recheck_and_opening_query_give_copyable_remedy(tmp_path, monkeypatch):
    monkeypatch.setenv("TRIPWRIGHT_NOW", "2027-04-08T10:00:00+02:00")
    monkeypatch.setenv("TRIPWRIGHT_NOW_SET_AT", str(time.time()))
    reader, client = _page_reader({
        "https://nordwand.example.org/hours": (
            200, "text/html",
            "<html><body><p>Open Tue-Sun 09:00-21:00.</p></body></html>",
        ),
    })
    store = Store(tmp_path / "item1_receipts.sqlite3")
    service = Tripwright(store, query_router=QueryRouter(store, pages=reader))
    try:
        t0 = service.turn("alice", "Plan gym day.", "t0", scenario="plan")
        draft0 = service.propose("alice", ctx_id=t0["ctx_id"], base_version=0, plan=_single_gym_plan(), idempotency_key="d0")

        # 0. In proactive mode (default), tell_user.verify surfaces the exact copyable call + target
        assert draft0["tell_user"]["verify"][0]["id"] == "evidence:2027-04-10:d1-gym:opening_hours"
        assert draft0["tell_user"]["verify"][0]["arguments"]["target"]["draft_id"] == draft0["draft_id"]

        # 1. commit refusal gives the exact call + target JSON directly in the refusal text
        with pytest.raises(ValueError) as exc:
            service.commit("alice", draft0["draft_id"], "c0-fail", accept_unverified=False)
        refusal_text = str(exc.value)
        assert "No opening-hours provider" in refusal_text
        assert "query(kind='web_evidence'" in refusal_text
        match = re.search(r"query\(kind='web_evidence', arguments=(\{.*?\})\), then commit again", refusal_text)
        assert match, refusal_text
        refusal_args = json.loads(match.group(1))
        assert refusal_args["type"] == "opening_hours"
        assert refusal_args["read_from"] == "page"
        assert refusal_args["target"] == dict(
            block_id="d1-gym",
            date="2027-04-10",
            fact="opening_hours",
            place_id="nordwand-gym",
            draft_id=draft0["draft_id"],
        )

        # 2. deep_check / recheck on the draft gives full target (with draft_id) + record
        assert service.jobs.run_once("alice")
        job_res = service.result("alice", draft0["job_id"])
        assert job_res["status"] == "completed"
        oh_note = next(n for n in job_res["result"]["value"]["external_requery"] if n.get("fact") == "opening_hours")
        assert oh_note["status"] == "unverified"
        assert "No opening-hours provider" in oh_note["reason"]
        assert "web_evidence" in oh_note["reason"] and "target" in oh_note["reason"]
        assert oh_note["target"] == refusal_args["target"]
        assert oh_note["record"]["kind"] == "web_evidence"
        assert oh_note["record"]["arguments"]["target"] == refusal_args["target"]

        # 3. query(kind="opening", target=...) also gives copyable record + target
        open_res = asyncio.run(service.query("alice", "opening", dict(target=refusal_args["target"])))
        assert open_res["status"] == "unverified"
        assert "No opening-hours provider" in open_res["reason"]
        assert "web_evidence" in open_res["reason"]
        assert open_res["record"]["arguments"]["target"] == refusal_args["target"]

        # 4. Follow the call extracted from commit's refusal -> commit SAME draft passes!
        asyncio.run(service.query("alice", "web_evidence", dict(
            refusal_args,
            url="https://nordwand.example.org/hours",
            quote="Open Tue-Sun 09:00-21:00.",
            claim="Open 09:00-21:00 on 2027-04-10",
        )))
        # recheck now recognizes bound evidence automatically WITHOUT manual evidence_ids
        _, notes_after = asyncio.run(service.query_router.recheck("alice", service.store.get("drafts", "alice", draft0["draft_id"])["plan"]))
        assert any(n.get("fact") == "opening_hours" and n["status"] == "sourced" for n in notes_after)

        v1 = service.commit("alice", draft0["draft_id"], "c0-ok", accept_unverified=False)
        assert v1["number"] == 1 and v1["accept_unverified"] is False

        # 5. Committed version with accept_unverified=True must NOT store a stale draft_id in its checks
        t2 = service.turn("alice", "Add museum too.", "t2", scenario="replan")
        d2 = service.propose("alice", ctx_id=t2["ctx_id"], base_version=1, plan=_multi_block_plan(), idempotency_key="d2")
        v2 = service.commit("alice", d2["draft_id"], "c2", accept_unverified=True)
        mus_check = next(c for c in v2["checks"]["unverified"] if c["id"] == "evidence:2027-04-10:d1-museum:opening_hours")
        assert "draft_id" not in mus_check["record"]["arguments"]["target"]
        assert mus_check["record"]["arguments"]["target"] == dict(
            block_id="d1-museum", date="2027-04-10", fact="opening_hours", place_id="alpine-museum",
        )
        # Calling web_evidence with that committed-plan target works directly (no stale draft error!)
        mus_ev = asyncio.run(service.query("alice", mus_check["record"]["kind"], dict(
            mus_check["record"]["arguments"],
            url="https://nordwand.example.org/hours",
            quote="Open Tue-Sun 09:00-21:00.",
            claim="Alpine Museum open 09:00-21:00 on 2027-04-10",
        )))
        assert mus_ev["status"] == "sourced"
    finally:
        service.jobs.stop()
        asyncio.run(client.aclose())
        store.close()


# ======================================================================================
# Item 2: Automatic recognition across propose/commit/recheck & strict gate enforcement
# ======================================================================================

def test_item2_auto_recognition_and_all_gates_enforced_without_evidence_ids(tmp_path, monkeypatch):
    monkeypatch.setenv("TRIPWRIGHT_NOW", "2027-04-08T10:00:00+02:00")
    monkeypatch.setenv("TRIPWRIGHT_NOW_SET_AT", str(time.time()))
    reader, client = _page_reader({
        "https://nordwand.example.org/hours": (
            200, "text/html",
            "<html><body><p>Open daily 09:00-21:00.</p></body></html>",
        ),
        "https://nordwand.example.org/empty": (
            200, "text/html",
            "<html><body><p>Welcome to Nordwand.</p></body></html>",
        ),
        "https://nordwand.example.org/hours.pdf": (200, "application/pdf", "%PDF-1.4"),
    })
    store = Store(tmp_path / "item2_auto.sqlite3")
    service = Tripwright(store, query_router=QueryRouter(store, pages=reader))
    try:
        plan = _multi_block_plan()
        t0 = service.turn("alice", "Plan multi-block Salzburg trip.", "t0", scenario="plan")
        d0 = service.propose("alice", ctx_id=t0["ctx_id"], base_version=0, plan=plan, idempotency_key="d0")
        target_d1 = dict(block_id="d1-gym", date="2027-04-10", fact="opening_hours",
                         place_id="nordwand-gym", draft_id=d0["draft_id"])

        # Negative gates: NONE of these may auto-verify d1-gym
        # (a) Unbound web_evidence (no target)
        asyncio.run(service.query("alice", "web_evidence", dict(
            url="https://nordwand.example.org/hours", quote="Open daily 09:00-21:00.",
            claim="Open daily 09:00-21:00", type="opening_hours", read_from="page",
        )))
        # (b) search_snippet with target
        asyncio.run(service.query("alice", "web_evidence", dict(
            url="https://nordwand.example.org/hours", quote="Open daily 09:00-21:00.",
            claim="Open daily 09:00-21:00", type="opening_hours", read_from="search_snippet", target=target_d1,
        )))
        # (c) connector with target
        asyncio.run(service.query("alice", "web_evidence", dict(
            url="https://nordwand.example.org/hours", quote="Open daily 09:00-21:00.",
            claim="Open daily 09:00-21:00", type="opening_hours", read_from="connector", target=target_d1,
        )))
        # (d) page fetched, quote NOT found
        asyncio.run(service.query("alice", "web_evidence", dict(
            url="https://nordwand.example.org/empty", quote="Open daily 09:00-21:00.",
            claim="Open daily 09:00-21:00", type="opening_hours", read_from="page", target=target_d1,
        )))
        # (e) another owner ("bob") has valid bound evidence for the same plan shape
        tb = service.turn("bob", "Bob trip", "tb", scenario="plan")
        db = service.propose("bob", ctx_id=tb["ctx_id"], base_version=0, plan=plan, idempotency_key="db")
        asyncio.run(service.query("bob", "web_evidence", dict(
            url="https://nordwand.example.org/hours", quote="Open daily 09:00-21:00.",
            claim="Open daily 09:00-21:00", type="opening_hours", read_from="page",
            target=dict(block_id="d1-gym", date="2027-04-10", fact="opening_hours",
                        place_id="nordwand-gym", draft_id=db["draft_id"]),
        )))

        draft0_plan = service.store.get("drafts", "alice", d0["draft_id"])["plan"]
        r_neg = check_plan(service.store, "alice", draft0_plan, at="2027-04-08T11:00:00+02:00")
        assert next(c for c in r_neg["checks"] if c["id"] == "evidence:2027-04-10:d1-gym:opening_hours")["status"] == "unverified"

        # Now record valid official-page bound evidence for alice's d1-gym ONLY
        ev_ok = asyncio.run(service.query("alice", "web_evidence", dict(
            url="https://nordwand.example.org/hours", quote="Open daily 09:00-21:00.",
            claim="Open daily 09:00-21:00", type="opening_hours", read_from="page", target=target_d1,
        )))
        assert ev_ok["status"] == "sourced"

        # (1) Next propose (brand new draft, NO evidence_ids in input!) auto-recognizes d1-gym ONLY
        d1 = service.propose("alice", ctx_id=t0["ctx_id"], base_version=0, plan=plan, idempotency_key="d1")
        by_id = {c["id"]: c["status"] for c in d1["checks"]["checks"]}
        assert by_id["evidence:2027-04-10:d1-gym:opening_hours"] == "passed"
        assert by_id["evidence:2027-04-10:d1-museum:opening_hours"] == "unverified"  # wrong place
        assert by_id["evidence:2027-04-10:d1-gym-eve:opening_hours"] == "unverified"  # same place & day, different block
        assert by_id["evidence:2027-04-11:d2-gym:opening_hours"] == "unverified"  # same place, wrong day

        # (2) recheck auto-recognizes d1-gym ONLY
        draft1_plan = service.store.get("drafts", "alice", d1["draft_id"])["plan"]
        _, notes = asyncio.run(service.query_router.recheck("alice", draft1_plan))
        oh_notes = {(n["target"]["date"], n["target"]["block_id"]): n["status"] for n in notes if n.get("fact") == "opening_hours"}
        assert oh_notes[("2027-04-10", "d1-gym")] == "sourced"
        assert oh_notes[("2027-04-10", "d1-museum")] == "unverified"
        assert oh_notes[("2027-04-10", "d1-gym-eve")] == "unverified"
        assert oh_notes[("2027-04-11", "d2-gym")] == "unverified"

        # (3) Changing block time invalidates binding -> stays unverified
        moved = deepcopy(plan)
        moved["days"][0]["plans"][0]["tracks"][0]["blocks"][0]["start"] = "11:00"
        moved["days"][0]["plans"][0]["tracks"][0]["blocks"][0]["end"] = "13:00"
        r_moved = check_plan(service.store, "alice", moved, at="2027-04-08T11:00:00+02:00")
        assert next(c for c in r_moved["checks"] if c["id"] == "evidence:2027-04-10:d1-gym:opening_hours")["status"] == "unverified"

        # (4) Expired (>168h) invalidates auto-recognition
        r_exp = check_plan(service.store, "alice", plan, at="2027-04-16T10:00:00+02:00")
        assert next(c for c in r_exp["checks"] if c["id"] == "evidence:2027-04-10:d1-gym:opening_hours")["status"] == "unverified"

        # (4b) Stale or synthetic bound record is never auto-recognized
        stored_ok = service.store.get("evidence", "alice", ev_ok["evidence"]["id"])
        for bad_flag in ("stale", "synthetic"):
            mutated = dict(stored_ok, **{bad_flag: True})
            service.store.put("evidence", "alice", mutated)
            r_bad = check_plan(service.store, "alice", plan, at="2027-04-08T11:00:00+02:00")
            assert next(c for c in r_bad["checks"] if c["id"] == "evidence:2027-04-10:d1-gym:opening_hours")["status"] == "unverified"
        service.store.put("evidence", "alice", stored_ok)

        # (5) Unreadable PDF (PageUnavailable -> quote_found="unchecked", counts_as_checked=True) auto-recognizes for d2-gym
        ev_pdf = asyncio.run(service.query("alice", "web_evidence", dict(
            url="https://nordwand.example.org/hours.pdf", quote="Open daily 09:00-21:00",
            claim="Open 09:00-21:00 on 2027-04-11", type="opening_hours", read_from="page",
            target=dict(block_id="d2-gym", date="2027-04-11", fact="opening_hours",
                        place_id="nordwand-gym", draft_id=d1["draft_id"]),
        )))
        assert ev_pdf["status"] == "sourced"
        r_pdf = check_plan(service.store, "alice", plan, at="2027-04-08T11:00:00+02:00")
        assert next(c for c in r_pdf["checks"] if c["id"] == "evidence:2027-04-11:d2-gym:opening_hours")["status"] == "passed"
    finally:
        service.jobs.stop()
        asyncio.run(client.aclose())
        store.close()


# ======================================================================================
# Item 3: PLAN_VENUES target hint (subsequence-safe, zh+en) & MCP schema / HTML safety
# ======================================================================================

def test_item3_plan_venues_target_hint_subsequence_schema_and_html_clean(tmp_path):
    old_zh = "方案里排了的场馆、缆车、景点等必去处，营业时间与门票价先查一手来源（官网），用 web_evidence 记下再写进方案；查不到的写“没核”。"
    old_en = "For planned venues, cable cars or sights, check official hours and ticket prices and record via web_evidence first, or mark unchecked."

    assert _is_subsequence(old_zh, PLAN_VENUES["zh"])
    assert _is_subsequence(old_en, PLAN_VENUES["en"])
    assert "target" in PLAN_VENUES["zh"] and "回执" in PLAN_VENUES["zh"]
    assert "target" in PLAN_VENUES["en"] and "receipt" in PLAN_VENUES["en"].lower()

    store = Store(tmp_path / "item3.sqlite3")
    service = Tripwright(store)
    try:
        # Turn prompts stay within length budgets and contain no trip60 forbidden invitations
        zh = service.turn("alice", "帮我查萨尔茨堡攀岩馆门票多少钱并生成一个行程网页", scenario="plan")
        assert "target" not in zh["next"] and "target" in zh["after_first_part"]  # no lookup beside "write first"
        assert _is_subsequence(OPEN_FIRST["zh"], zh["next"])
        assert _is_subsequence(SAY_BEFORE_SAVE["zh"], zh["after_first_part"])
        assert fares.POINTER["zh"] not in zh["next"]
        assert zh["after_first_part"].startswith(AFTER_OPEN["zh"] + fares.POINTER["zh"])
        assert len(zh["next"]) <= 600
        for forbidden in ("state(view='memory')", "query(kind=", "state(view='day'", "propose", "先派"):
            assert forbidden not in PLAN_VENUES["zh"] and forbidden not in PLAN_VENUES["en"]

        en = service.turn("alice", "Plan a 2-day Salzburg climbing trip", scenario="plan")
        assert "target" not in en["next"] and "target" in en["after_first_part"]
        assert _is_subsequence(OPEN_FIRST["en"], en["next"])
        assert _is_subsequence(SAY_BEFORE_SAVE["en"], en["after_first_part"])
        assert len(en["next"]) <= 1100

        # MCP size caps & updated QueryArguments schema (no longer requires manual block.evidence_ids)
        server = create_server(service, local_user="local", manage_jobs=False)
        assert len(server.instructions) <= 2048 and server.instructions == server_instructions()
        raw_tools = asyncio.run(server.list_tools())
        doc = json.dumps({"tools": [t.model_dump(by_alias=True, exclude_none=True) for t in raw_tools]}, ensure_ascii=False).encode()
        assert len(doc) <= 20_000
        tools = {t.name: t.model_dump(by_alias=True, exclude_none=True) for t in raw_tools}
        assert len(tools["query"]["description"]) <= 1200
        qargs_desc = tools["query"]["inputSchema"]["properties"]["arguments"]["description"]
        assert "opening_hours" in qargs_desc and "target" in qargs_desc
        assert "block.evidence_ids" not in qargs_desc

        # Rendered human HTML page keeps Fallback human-readable (does not leak MCP tool call)
        t0 = service.turn("alice", "Seed Salzburg trip", "t0", scenario="plan")
        d0 = service.propose("alice", ctx_id=t0["ctx_id"], base_version=0, plan=_single_gym_plan(), idempotency_key="d0")
        service.commit("alice", d0["draft_id"], "c0", accept_unverified=True)
        out_dir = tmp_path / "site"
        build_site(service, "alice", out_dir)
        html = (out_dir / "index.html").read_text(encoding="utf-8")
        assert "web_evidence" not in html
    finally:
        service.jobs.stop()
        store.close()
