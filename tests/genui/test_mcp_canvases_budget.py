"""Tests for MCP tools/list <= 19,850 B byte budget, propose(canvases), state(view='canvases'), and root index.html."""
from __future__ import annotations

import asyncio
import json
from copy import deepcopy
from pathlib import Path

import pytest

from tripwright.adapters.mcp import create_server
from tripwright.demo import example
from tripwright.service import Tripwright
from tripwright.site.privacy import PUBLIC_BLOCKS, Policy, scan_text
from tripwright.site.publish import _root_files
from tripwright.storage import Store, now


@pytest.fixture
def seeded(tmp_path):
    store = Store(tmp_path / "trip.sqlite3")
    service = Tripwright(store)
    plan = deepcopy(example()["trip"])
    plan["days"] = [plan["days"][0]]
    plan["bookings"] = []
    for day in plan["days"]:
        for candidate in day["plans"]:
            for track in candidate["tracks"]:
                for block in track["blocks"]:
                    if block["kind"] not in ("visit", "meal"):
                        continue
                    ev_id = f"EV-fixture-{block['id']}"
                    service.store.put("evidence", "alice", dict(
                        id=ev_id, source="fixture:first-hand", fetched_at=now(),
                        valid_until="2100-01-01T00:00:00+00:00", stale=False,
                        date=day["date"], place_id=block["place"], facts=["opening_hours"],
                    ), insert=True)
                    block["evidence_ids"] = [ev_id]
    t = service.turn("alice", "Create fictional demo trip", "seed")
    d = service.propose("alice", ctx_id=t["ctx_id"], base_version=0, plan=plan, idempotency_key="seed")
    service.commit("alice", d["draft_id"], "seed")
    yield service
    service.jobs.stop()
    store.close()


def _dump_tools(service: Tripwright) -> list[dict]:
    async def _list():
        tools = await create_server(service, local_user="alice", manage_jobs=False).list_tools()
        return [t.model_dump(by_alias=True, exclude_none=True) for t in tools]
    return asyncio.run(_list())


def _schema_nodes(schema, path="inputSchema"):
    yield path, schema
    if not isinstance(schema, dict):
        return
    for key in ("items", "additionalProperties", "contains", "not", "if", "then", "else"):
        if isinstance(schema.get(key), dict):
            yield from _schema_nodes(schema[key], f"{path}.{key}")
    for key in ("anyOf", "oneOf", "allOf", "prefixItems"):
        for index, child in enumerate(schema.get(key) or []):
            yield from _schema_nodes(child, f"{path}.{key}.{index}")
    for key in ("properties", "$defs", "patternProperties"):
        for name, child in (schema.get(key) or {}).items():
            yield from _schema_nodes(child, f"{path}.{key}.{name}")


def test_mcp_tools_list_stays_under_19850_bytes_and_20000_with_pr51_from_user(tmp_path):
    store = Store(tmp_path / "state.sqlite")
    try:
        svc = Tripwright(store)
        tools = _dump_tools(svc)
        assert len(tools) == 7  # No 8th top-level tool added!
        raw_bytes = len(json.dumps({"tools": tools}, ensure_ascii=False).encode("utf-8"))
        assert raw_bytes <= 19_850, f"tools/list is {raw_bytes} B > 19,850 B budget"

        by_name = {t["name"]: t for t in tools}
        assert "canvases" in by_name["propose"]["inputSchema"]["properties"]
        assert "canvases" in by_name["state"]["inputSchema"]["properties"]["view"]["enum"]
        assert by_name["state"]["annotations"]["readOnlyHint"] is True

        for tool in tools:
            cap = 1200 if tool["name"] in ("turn", "query", "propose") else 400
            assert len(tool["description"]) <= cap
            for path, node in _schema_nodes(tool["inputSchema"]):
                if not isinstance(node, dict):
                    continue
                assert not ("enum" in node and "type" not in node), path
                assert "type" in node or "anyOf" in node or "$ref" in node, (path, node)

        # Simulate concurrent PR #51 turn.from_user (+149 B) overlay and verify total <= 20,000 B.
        with_pr51 = deepcopy(tools)
        for tool in with_pr51:
            if tool["name"] == "turn":
                tool["inputSchema"]["properties"]["from_user"] = {
                    "type": ["boolean", "null"],
                    "description": "True when this message came directly from the user rather than an automated continuation.",
                }
        overlay_bytes = len(json.dumps({"tools": with_pr51}, ensure_ascii=False).encode("utf-8"))
        assert overlay_bytes <= 20_000, f"With PR #51 overlay: {overlay_bytes} B > 20,000 B"
    finally:
        store.close()


def test_mcp_propose_canvases_commit_sync_delete_and_restore_version(seeded):
    server = create_server(seeded, local_user="alice", manage_jobs=False)

    async def call(tool_name: str, args: dict) -> dict:
        res = await server.call_tool(tool_name, args)
        return res.structured_content if hasattr(res, "structured_content") and res.structured_content else json.loads(res.content[0].text)

    # 0. state(view='canvases') is strictly read-only (zero SQLite schema/data mutation on fresh DB).
    before_dump = "\n".join(seeded.store.connection.iterdump())
    empty_state = asyncio.run(call("state", {"view": "canvases"}))
    assert empty_state["canvases"] == [] and empty_state["subpages"] == []
    assert "\n".join(seeded.store.connection.iterdump()) == before_dump

    # Seed one verified fare in the current plan so propose(canvases) hydrates _ledger deterministically.
    t0 = seeded.turn("alice", "Add bouldering pass fare and create a topic page")
    current_plan = seeded.state("alice", "plan")["plan"]
    first_day = str(current_plan["days"][0]["date"])
    booking = {
        "id": "bk-boulder-demo",
        "date": first_day,
        "kind": "ticket",
        "what": "Nordwand Bloc Day Entry",
        "subject": ["p1"],
        "status": "on_site",
        "fares": [
            {"id": "nw_day_pass", "segment": "Nordwand Bloc", "ticket": "Day Entry", "subject": ["p1"], "amount_per_person": 16.5, "currency": "EUR"},
        ],
    }
    d0 = seeded.propose("alice", ctx_id=t0["ctx_id"], base_version=t0["base_version"], idempotency_key="bk-seed", bookings=[booking])
    seeded.commit("alice", d0["draft_id"], "bk-seed", accept_unverified=True)

    # 1. Bare price canvas is rejected with readable refusals + suggested_fare_ids.
    t1 = seeded.turn("alice", "Create bouldering summary page")
    bad_canvas = {
        "slug": "vienna-bouldering",
        "kind": "topic",
        "title": {"zh": "维也纳抱石专题", "en": "Vienna Bouldering"},
        "blocks": [{"type": "spot_cards", "cards": [{"id": "nw", "name": "Nordwand Bloc", "area": "1090", "price_text": "€16.50"}]}],
    }
    r1 = asyncio.run(call("propose", {"ctx_id": t1["ctx_id"], "base_version": t1["base_version"], "canvases": [bad_canvas]}))
    assert r1["status"] == "rejected"
    assert r1["refusals"][0]["code"] == "bare_price_in_canvas"
    assert "nw_day_pass" in r1["refusals"][0]["suggested_fare_ids"]

    # 2. Valid canvas referencing verified fare_id succeeds, commits, appears in state(view='canvases') and sync subpages.
    good_canvas = {
        "slug": "vienna-bouldering",
        "kind": "topic",
        "title": {"zh": "维也纳抱石专题", "en": "Vienna Bouldering"},
        "pin_nav": True,
        "blocks": [
            {"type": "spot_cards", "cards": [{"id": "nw", "name": "Nordwand Bloc", "area": "1090", "entry_fare_id": "nw_day_pass", "recommended": True}]},
        ],
    }
    p_ok = asyncio.run(call("propose", {"ctx_id": t1["ctx_id"], "base_version": t1["base_version"], "idempotency_key": "cv-ok", "canvases": [good_canvas]}))
    assert p_ok["status"] == "proposed" and p_ok["canvases"][0]["slug"] == "vienna-bouldering"
    c_ok = asyncio.run(call("commit", {"draft_id": p_ok["draft_id"], "idempotency_key": "cv-ok", "accept_unverified": True}))
    assert any(
        sp["slug"] == "vienna-bouldering"
        and sp["pin_nav"] is True
        and sp["published"] is False
        and sp["nav_mounted"] is False
        and sp["url"] is None
        and sp["planned_url"].endswith("vienna-bouldering.html")
        for sp in c_ok["page"]["subpages"]
    )

    listed = asyncio.run(call("state", {"view": "canvases"}))
    assert [c["slug"] for c in listed["canvases"]] == ["vienna-bouldering"]

    synced = asyncio.run(call("state", {"view": "sync"}))
    assert any(sp["slug"] == "vienna-bouldering" for sp in synced["page"]["subpages"])

    # 3. delete=True removes an active canvas on commit.
    t_del = seeded.turn("alice", "Remove bouldering page for a second")
    p_del = asyncio.run(call("propose", {
        "ctx_id": t_del["ctx_id"], "base_version": t_del["base_version"], "idempotency_key": "cv-del",
        "canvases": [{"slug": "vienna-bouldering", "delete": True}],
    }))
    assert p_del["status"] == "proposed" and p_del["canvases"][0]["status"] == "staged_delete"
    asyncio.run(call("commit", {"draft_id": p_del["draft_id"], "idempotency_key": "cv-del", "accept_unverified": True}))
    assert asyncio.run(call("state", {"view": "canvases"}))["canvases"] == []

    # Re-add canvas so we can test restore_version rollback linkage.
    t_re = seeded.turn("alice", "Re-add bouldering page")
    p_re = asyncio.run(call("propose", {
        "ctx_id": t_re["ctx_id"], "base_version": t_re["base_version"], "idempotency_key": "cv-readd",
        "canvases": [good_canvas],
    }))
    asyncio.run(call("commit", {"draft_id": p_re["draft_id"], "idempotency_key": "cv-readd", "accept_unverified": True}))
    assert [c["slug"] for c in asyncio.run(call("state", {"view": "canvases"}))["canvases"]] == ["vienna-bouldering"]

    # 4. restore_version marks canvases created after the restored version as superseded_by_undo.
    t2 = seeded.turn("alice", "Undo back to version 1")
    asyncio.run(call("propose", {"ctx_id": t2["ctx_id"], "restore_version": 1}))
    after_undo = asyncio.run(call("state", {"view": "canvases"}))
    assert after_undo["canvases"][0]["status"] == "superseded_by_undo"
    assert after_undo["subpages"] == []

    # 5. Two consecutive guard failures degrade cleanly on the 3rd attempt (consecutive_failures == 2).
    t3 = seeded.turn("alice", "Try another page")
    bad2 = {
        "slug": "retry-calc",
        "kind": "module",
        "title": "Retry Calc",
        "formulas": {"tot": "9999"},
        "blocks": [{"type": "budget_calc", "scenarios": [{"id": "a", "label": "A", "formula_ref": "tot"}]}],
    }
    ref1 = asyncio.run(call("propose", {"ctx_id": t3["ctx_id"], "base_version": t3["base_version"], "canvases": [bad2]}))
    ref2 = asyncio.run(call("propose", {"ctx_id": t3["ctx_id"], "base_version": t3["base_version"], "canvases": [bad2]}))
    assert ref1["status"] == "rejected" and ref2["status"] == "rejected"
    deg = asyncio.run(call("propose", {"ctx_id": t3["ctx_id"], "base_version": t3["base_version"], "idempotency_key": "cv-deg", "canvases": [bad2]}))
    assert deg["status"] == "proposed" and deg["canvases"][0]["degraded"] is True


def test_root_files_creates_privacy_safe_no_directory_listing_index_html(tmp_path):
    clone = tmp_path / "public-clone"
    clone.mkdir()
    # Create fake trip subpaths + a stray file at root.
    (clone / "vienna-secret-x9").mkdir()
    (clone / "vienna-secret-x9" / "index.html").write_text("<h1>Trip</h1>", encoding="utf-8")
    (clone / "alps-private-k2").mkdir()
    (clone / "stray.txt").write_text("stale", encoding="utf-8")

    _root_files(clone)

    assert not (clone / "stray.txt").exists()
    assert (clone / "robots.txt").read_text(encoding="utf-8") == "User-agent: *\nDisallow: /\n"
    assert (clone / ".nojekyll").is_file()
    index_html = (clone / "index.html").read_text(encoding="utf-8")
    assert "<!doctype html>" in index_html.lower()
    assert "noindex,nofollow" in index_html
    assert "vienna-secret-x9" not in index_html
    assert "alps-private-k2" not in index_html
    assert scan_text(index_html, Policy(blocks=PUBLIC_BLOCKS)) == []
    assert (clone / "vienna-secret-x9" / "index.html").is_file()


def test_g3_g4_uncommitted_draft_isolation_and_update_delete_restore_on_sqlite_store(tmp_path):
    from copy import deepcopy
    from tripwright.backends.sqlite import SQLiteStore
    from tripwright.demo import example
    from tripwright.storage import now

    store = SQLiteStore(tmp_path / "g3_port.sqlite3")
    service = Tripwright(store)
    plan = deepcopy(example()["trip"])
    plan["days"] = [plan["days"][0]]
    plan["bookings"] = []
    for day in plan["days"]:
        for c in day["plans"]:
            for tr in c["tracks"]:
                for b in tr["blocks"]:
                    if b["kind"] in ("visit", "meal"):
                        eid = f"EV-{b['id']}"
                        service.store.put(
                            "evidence",
                            "alice",
                            dict(
                                id=eid,
                                source="fixture",
                                fetched_at=now(),
                                valid_until="2100-01-01T00:00:00+00:00",
                                stale=False,
                                date=day["date"],
                                place_id=b["place"],
                                facts=["opening_hours"],
                            ),
                            insert=True,
                        )
                        b["evidence_ids"] = [eid]
    t0 = service.turn("alice", "seed", "seed")
    d0 = service.propose("alice", ctx_id=t0["ctx_id"], base_version=0, plan=plan, idempotency_key="seed")
    service.commit("alice", d0["draft_id"], "seed")
    server = create_server(service, local_user="alice", manage_jobs=False)

    def call(name, args):
        res = asyncio.run(server.call_tool(name, args))
        return res.structured_content if getattr(res, "structured_content", None) else json.loads(res.content[0].text)

    cv = lambda title, slug="bouldering": {"slug": slug, "title": title, "blocks": [{"type": "markdown_note", "body": f"{title} note"}]}

    # Commit V-A at v2
    t1 = service.turn("alice", "create A")
    p1 = call("propose", {"ctx_id": t1["ctx_id"], "base_version": t1["base_version"], "canvases": [cv("V-A")]})
    call("commit", {"draft_id": p1["draft_id"], "accept_unverified": True})
    vA = service.versions.current("alice")["number"]

    # Propose V-B without commit -> V-A stays live
    t2 = service.turn("alice", "draft B")
    call("propose", {"ctx_id": t2["ctx_id"], "base_version": t2["base_version"], "canvases": [cv("V-B")]})
    assert [(c["slug"], c["title"]["en"]) for c in call("state", {"view": "canvases"})["canvases"]] == [("bouldering", "V-A")]

    # Propose delete without commit -> V-A stays live
    t3 = service.turn("alice", "draft del")
    call("propose", {"ctx_id": t3["ctx_id"], "base_version": t3["base_version"], "canvases": [{"slug": "bouldering", "delete": True}]})
    assert [(c["slug"], c["title"]["en"]) for c in call("state", {"view": "canvases"})["canvases"]] == [("bouldering", "V-A")]

    # Commit V-B then restore to vA -> V-A restored active
    t4 = service.turn("alice", "commit B")
    p4 = call("propose", {"ctx_id": t4["ctx_id"], "base_version": t4["base_version"], "canvases": [cv("V-B")]})
    call("commit", {"draft_id": p4["draft_id"], "accept_unverified": True})
    assert [(c["slug"], c["title"]["en"]) for c in call("state", {"view": "canvases"})["canvases"]] == [("bouldering", "V-B")]
    t5 = service.turn("alice", "undo update")
    call("propose", {"ctx_id": t5["ctx_id"], "restore_version": vA})
    assert [(c["slug"], c["title"]["en"]) for c in call("state", {"view": "canvases"})["canvases"]] == [("bouldering", "V-A")]

    # Commit delete then restore to vA -> V-A restored active
    t6 = service.turn("alice", "commit delete")
    p6 = call("propose", {"ctx_id": t6["ctx_id"], "base_version": t6["base_version"], "canvases": [{"slug": "bouldering", "delete": True}]})
    call("commit", {"draft_id": p6["draft_id"], "accept_unverified": True})
    assert call("state", {"view": "canvases"})["canvases"] == []
    t7 = service.turn("alice", "undo delete")
    call("propose", {"ctx_id": t7["ctx_id"], "restore_version": vA})
    assert [(c["slug"], c["title"]["en"]) for c in call("state", {"view": "canvases"})["canvases"]] == [("bouldering", "V-A")]


def test_r2_restore_to_restored_version_mcp_role_ref_and_topic_tracker_turn_isolation(tmp_path):
    from copy import deepcopy
    from tripwright.backends.sqlite import SQLiteStore
    from tripwright.demo import example
    from tripwright.guidance import TopicTracker, load_pack
    from tripwright.storage import now

    store = SQLiteStore(tmp_path / "r2_bridge.sqlite3")
    service = Tripwright(store)
    plan = deepcopy(example()["trip"])
    plan["days"] = [plan["days"][0]]
    plan["bookings"] = []
    for day in plan["days"]:
        for c in day["plans"]:
            for tr in c["tracks"]:
                for b in tr["blocks"]:
                    if b["kind"] in ("visit", "meal"):
                        eid = f"EV-{b['id']}"
                        service.store.put(
                            "evidence",
                            "alice",
                            dict(
                                id=eid,
                                source="fixture",
                                fetched_at=now(),
                                valid_until="2100-01-01T00:00:00+00:00",
                                stale=False,
                                date=day["date"],
                                place_id=b["place"],
                                facts=["opening_hours"],
                            ),
                            insert=True,
                        )
                        b["evidence_ids"] = [eid]
    t0 = service.turn("alice", "seed", "seed")
    d0 = service.propose("alice", ctx_id=t0["ctx_id"], base_version=0, plan=plan, idempotency_key="seed")
    service.commit("alice", d0["draft_id"], "seed")
    server = create_server(service, local_user="alice", manage_jobs=False)

    def call(name, args):
        res = asyncio.run(server.call_tool(name, args))
        return res.structured_content if getattr(res, "structured_content", None) else json.loads(res.content[0].text)

    cv = lambda title, slug="bouldering": {"slug": slug, "title": title, "blocks": [{"type": "markdown_note", "body": f"{title} note"}]}

    # Blocker 1: restore -> commit Other -> restore back to restored version must preserve restored state
    t1 = service.turn("alice", "A")
    p1 = call("propose", {"ctx_id": t1["ctx_id"], "base_version": t1["base_version"], "canvases": [cv("V-A")]})
    call("commit", {"draft_id": p1["draft_id"], "accept_unverified": True})
    vA = service.versions.current("alice")["number"]

    t2 = service.turn("alice", "B")
    p2 = call("propose", {"ctx_id": t2["ctx_id"], "base_version": t2["base_version"], "canvases": [cv("V-B")]})
    call("commit", {"draft_id": p2["draft_id"], "accept_unverified": True})

    t3 = service.turn("alice", "undo to A")
    call("propose", {"ctx_id": t3["ctx_id"], "restore_version": vA})
    vRestored = service.versions.current("alice")["number"]
    assert [(c["slug"], c["title"]["en"]) for c in call("state", {"view": "canvases"})["canvases"]] == [("bouldering", "V-A")]

    t4 = service.turn("alice", "Other")
    p4 = call("propose", {"ctx_id": t4["ctx_id"], "base_version": t4["base_version"], "canvases": [cv("Other", "other-page")]})
    call("commit", {"draft_id": p4["draft_id"], "accept_unverified": True})

    t5 = service.turn("alice", "restore to restored version")
    call("propose", {"ctx_id": t5["ctx_id"], "restore_version": vRestored})
    active_after = [(c["slug"], c["title"]["en"]) for c in call("state", {"view": "canvases"})["canvases"] if c["status"] == "active"]
    assert active_after == [("bouldering", "V-A")]

    # Blocker 1 case 2: restore to version where page did not exist -> commit Other -> restore back must NOT resurrect page
    t6 = service.turn("alice", "undo to v1 empty")
    call("propose", {"ctx_id": t6["ctx_id"], "restore_version": 1})
    vEmpty = service.versions.current("alice")["number"]
    assert [c["slug"] for c in call("state", {"view": "canvases"})["canvases"] if c["status"] == "active"] == []

    t7 = service.turn("alice", "commit Other after empty")
    p7 = call("propose", {"ctx_id": t7["ctx_id"], "base_version": t7["base_version"], "canvases": [cv("Other2", "other-two")]})
    call("commit", {"draft_id": p7["draft_id"], "accept_unverified": True})
    assert [c["slug"] for c in call("state", {"view": "canvases"})["canvases"] if c["status"] == "active"] == ["other-two"]

    t8 = service.turn("alice", "restore back to empty restored version")
    call("propose", {"ctx_id": t8["ctx_id"], "restore_version": vEmpty})
    assert [c["slug"] for c in call("state", {"view": "canvases"})["canvases"] if c["status"] == "active"] == []

    # Blocker 4: every role_ref in default GuidancePack is readable via real MCP state(view="role")
    pack = load_pack("src/tripwright/guidance/packs/default.toml")
    for ref in sorted({c.role_ref for c in pack.cards if c.role_ref}):
        role_res = call("state", {"view": "role", "role": ref})
        assert isinstance(role_res.get("text"), str) and len(role_res["text"]) > 100

    # Blocker 7: TopicTracker on business store never pollutes carry, breaks turns, or leaks into canvases view
    tracker = TopicTracker(pack.topic_tracker, store)
    tracker.observe("alice", "t", "维也纳抱石馆几点开", 1)
    cue = tracker.observe("alice", "t", "维也纳抱石馆周日开吗", 2)
    assert cue is not None and cue.action == "create"
    assert store.all("carry", "alice") == []
    assert any(r.get("record_kind") == "topic_tracker" for r in store.all("canvases", "alice"))
    assert "ctx_id" in service.turn("alice", "turn right after topic tracker")
    visible_slugs = [c.get("slug") for c in call("state", {"view": "canvases"})["canvases"]]
    assert set(visible_slugs) <= {"bouldering", "other-page", "other-two"}
    assert None not in visible_slugs


    store.close()
