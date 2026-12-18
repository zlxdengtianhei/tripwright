"""The ledger can precede the first plan, including on another writer's branch."""
import asyncio
import json
from contextlib import closing
from pathlib import Path
from unittest.mock import AsyncMock

import pytest
import yaml
from mcp.server.mcpserver.exceptions import ToolError

from tripwright import locks, packs
from tripwright.adapters.mcp import create_server
from tripwright.repo import files, index, layout, workspace
from tripwright.repo.migrate import export_store
from tripwright.service import Tripwright
from tripwright.storage import TABLES, Store, now

WORDS = "Prefer a slow pace."
SOURCE = dict(event="this", basis="user_explicit")
ITEM = dict(kind="preference", key="pace", quote=WORDS, text=WORDS, subject=["*"], strength="prefer", source=SOURCE)
FACT = dict(key="luggage", value=False, text="No luggage.", subject=["*"], true_from="2030-06-01T10:00:00Z",
            invalidated_by="Packing changes", source=SOURCE)
DECISION = dict(question="Pace?", options=["slow", "fast"], choice="slow", decided_by="user", subject=["*"], source=SOURCE)
PENDING = dict(question="Is the gate open?", due_at="2030-06-10T10:00:00Z", responsible="agent", subject=["*"],
               consequence="Use another gate", alternative="Side gate", source=SOURCE)
FIELD = dict(target="booking:entry", field="status", old="on_site", new="bought", source=SOURCE)


@pytest.fixture
def call(service):
    server = create_server(service, local_user="alice", manage_jobs=False)

    def invoke(tool, **arguments):
        return asyncio.run(server.call_tool(tool, arguments)).structured_content

    return invoke


@pytest.mark.parametrize("table, record", [
    ("decisions", DECISION),
    ("decisions", dict(DECISION, decided_by="agent", source=dict(event="this"))),
    ("facts", FACT),
    ("pending_checks", PENDING),
    ("items", ITEM),
])
def test_first_ledger_version_over_mcp(service, call, table, record):
    turn = call("turn", text=WORDS + " No luggage. Check the gate.")
    assert turn["base_version"] == 0
    draft = call("propose", ctx_id=turn["ctx_id"], changes={table: [record]})
    assert draft["status"] == "proposed"
    saved = service.store.get("drafts", "alice", draft["draft_id"])
    assert saved["ledger_only"] and saved["plan"] is None
    committed = call("commit", draft_id=draft["draft_id"])
    assert committed["accepted"] and committed["number"] == 1
    [version] = service.store.all("versions", "alice")
    assert version["plan"] is None and version["changelog"] == []
    assert version["planning_status"] == "current" and not version["needs_replan"]
    [stored] = service.store.all(table, "alice")
    assert stored["source"]["event"] == turn["receipt"]["event_id"]
    if table == "decisions":
        assert stored["decided_by"] == record["decided_by"] and stored["choice"] == "slow"


def propose(service, **changes):
    turn = service.turn("alice", WORDS + " No luggage.")
    return service.propose("alice", ctx_id=turn["ctx_id"], changes=changes)


def test_deep_check_keeps_facts_without_requerying_a_missing_plan(service, monkeypatch):
    requery = AsyncMock()
    monkeypatch.setattr(service.versions, "requery", requery)
    draft = propose(service, facts=[FACT], decisions=[dict(DECISION, source=dict(event="this"))])
    [bad] = draft["not_recorded"]
    assert bad["part"] == "decisions" and "source.basis='user_explicit'" in bad["reason"]
    result = asyncio.run(service.versions.deep_check("alice", dict(draft_id=draft["draft_id"])))
    requery.assert_not_awaited()
    assert result["external_requery"] == []
    checks = result["checks"]
    assert checks["verified"] is False and checks["checked_at"] and "no plan" in checks["coverage"]
    for key in ("checks", "conflicts", "unverified", "activity_coverage", "usages", "applicable_items", "undecided"):
        assert checks[key] == []
    saved = service.store.get("drafts", "alice", draft["draft_id"])
    assert saved["status"] == "proposed" and saved["plan"] is None
    assert saved["changes"]["facts"] and not saved["changes"]["decisions"]
    service.commit("alice", draft["draft_id"])
    assert service.store.all("facts", "alice")[0]["key"] == "luggage"
    assert not service.store.all("decisions", "alice")


@pytest.mark.parametrize("arguments, reason", [
    (dict(changes=dict(decisions=[dict(DECISION, locked_paths={"/blocks/x": {}})])), "locked_paths"),
    (dict(changes=dict(decisions=[dict(DECISION, parts={"/blocks/x": "user"})])), "parts"),
    (dict(changes=dict(reports=[dict(FIELD, quote="Bought")])), "reports"),
    (dict(changes=dict(corrections=[dict(FIELD, basis="Updated", ask="Bought?")])), "corrections"),
    (dict(changes=dict(confirm_corrections=[dict(id="C-1", answer="confirmed", quote="Bought", source=SOURCE)])), "confirm_corrections"),
    (dict(changes=dict(revisions=[dict(decision="D-1", reason="Closed")])), "changes.revisions"),
    (dict(usages=[dict(item_id="I-1", status="not_applicable", reason="Later")]), "Usages describe a plan"),
    (dict(changes=dict(items=[dict(ITEM, subject=["unknown_person"])])), "Ledger subject is outside trip people"),
])
def test_plan_dependent_changes_explain_the_refusal(service, call, arguments, reason):
    ctx = call("turn", text=WORDS + " Bought")["ctx_id"]
    with pytest.raises(ValueError, match=reason):
        service.propose("alice", ctx_id=ctx, **arguments)
    with pytest.raises(ToolError, match=reason) as error:
        call("propose", ctx_id=ctx, **arguments)
    assert "changes must be an object, got null" not in str(error.value)
    assert not service.store.all("drafts", "alice")


def test_first_plan_after_a_ledger_commit_supplies_people_and_starts_anchor_history(service, plan):
    draft = propose(service, facts=[FACT])
    first = service.commit("alice", draft["draft_id"])
    assert locks.plan_objects(first["plan"]) == {} and locks.plan_changes(None, None) == []
    turn = service.turn("alice", "Keep the art visit.", speaker="p1", nature="user_verbatim", native_ref="fixture:art")
    path = "/blocks/d1-art"
    day = plan["days"][0]
    day["anchors"] = [dict(id="gate", time="23:00", text="Meet at the gate", subject=["p1"])]
    lock = dict(DECISION, question="Visit?", choice="art", options=["art"], must=True,
                locked_paths={path: locks.pointer(plan, path)})
    draft = service.propose("alice", ctx_id=turn["ctx_id"], plan=plan, changes=dict(decisions=[lock]))
    assert draft["lock_changes"]["decisions"][0]["people_from"] == "the first plan (no plan was committed yet)"
    second = service.commit("alice", draft["draft_id"], accept_unverified=True)
    assert second["number"] == 2 and second["lock_changes"]["decisions"][0]["speaker"] == "p1"
    assert service.store.get("versions", "alice", first["id"])["plan"] is None
    assert service.store.all("facts", "alice")[0]["key"] == "luggage"
    [line] = second["changelog"]
    assert line["target"] == f"trip:{plan['id']}" and line["change"] == "added"
    assert packs.stored_since([second, first], str(day["date"]), day["anchors"][0])["version"] == 2
    with pytest.raises(ValueError, match="No saved plan in version 1"):
        service.propose("alice", ctx_id=service.turn("alice", "Undo")["ctx_id"], restore_version=1)


@pytest.mark.parametrize("subject", ["*", "p1"])
def test_requirement_survives_an_uncommitted_first_plan_unless_it_needs_its_people(service, plan, subject):
    ctx = service.turn("alice", WORDS)["ctx_id"]
    draft = service.propose("alice", ctx_id=ctx, plan=plan, changes=dict(items=[dict(ITEM, subject=[subject])]))
    recorded = draft["recorded_first"]
    if subject == "*":
        assert recorded["committed"] is True and draft["base_version"] == 1
        [version] = service.store.all("versions", "alice")
        assert version["number"] == 1 and version["plan"] is None
        [item] = service.store.all("items", "alice")
        assert item["text"] == WORDS and item["status"] == "active"
    else:
        assert not recorded["committed"] and "Ledger subject is outside trip people" in recorded["reason"]
        assert not service.store.all("items", "alice")
    saved = service.commit("alice", draft["draft_id"], accept_unverified=True)
    assert saved["number"] == (2 if subject == "*" else 1) and saved["plan"]
    [item] = service.store.all("items", "alice")
    assert item["subject"] == [subject] and item["text"] == WORDS


def test_invalid_first_plan_does_not_roll_back_the_record_or_duplicate_it_on_retry(service, plan):
    ctx = service.turn("alice", WORDS)["ctx_id"]
    for _ in range(2):
        with pytest.raises(ValueError, match="Invalid plan"):
            service.propose("alice", ctx_id=ctx, plan=dict(plan, days="invalid"), changes=dict(items=[ITEM]))
    [version] = service.store.all("versions", "alice")
    [item] = service.store.all("items", "alice")
    assert version["plan"] is None and item["text"] == WORDS


def test_state_views_before_any_plan(service):
    draft = propose(service, decisions=[DECISION])
    service.commit("alice", draft["draft_id"])
    for view in ("current", "plan", "ledger", "decisions", "graph", "history", "profile", "memory", "pack", "sync",
                 "export", "blank", "trips", "role"):
        result = service.state("alice", view=view, draft_id=draft["draft_id"], role="tripwright-main")
        assert result["now"]
        if view in ("current", "plan"):
            assert result["plan"] is None and result["number"] == 1
        if view == "pack":
            assert result["candidate"] is None and result["markdown"]
        if view == "export":
            assert result["records"]["decisions"][0]["choice"] == "slow"
    with pytest.raises(ValueError, match="No committed trip"):
        service.state("alice", view="day")


@pytest.mark.parametrize("add_plan", [False, True])
def test_directory_round_trip_includes_ledger_only_history(service, plan, tmp_path, add_plan):
    service.commit("alice", propose(service, decisions=[DECISION])["draft_id"])
    if add_plan:
        draft = service.propose("alice", ctx_id=service.turn("alice", "Make a plan.")["ctx_id"], plan=plan)
        service.commit("alice", draft["draft_id"], accept_unverified=True)
    path = service.store.export("alice", tmp_path / "export")
    with closing(Store(tmp_path / "copy.sqlite")) as copy:
        copy.import_directory("alice", path)
        for table in TABLES:
            assert copy.all(table, "alice") == service.store.all(table, "alice"), table


def test_database_migration_needs_a_trip_id_then_preserves_both_versions(service, plan, tmp_path):
    service.commit("alice", propose(service, decisions=[DECISION])["draft_id"])
    root = tmp_path / "migrated"
    with pytest.raises(ValueError, match="first plan"):
        export_store(service.store, "alice", root)
    assert not root.exists()
    draft = service.propose("alice", ctx_id=service.turn("alice", "Make a plan.")["ctx_id"], plan=plan)
    saved = service.commit("alice", draft["draft_id"], accept_unverified=True)
    loaded = export_store(service.store, "alice", root).load()
    assert not loaded["problems"]
    assert [v["plan"] for v in loaded["tables"]["versions"]] == [None, saved["plan"]]
    assert loaded["tables"]["decisions"][0]["choice"] == "slow"


def test_empty_changes_before_the_first_plan(service):
    draft = propose(service)
    result = asyncio.run(service.versions.deep_check("alice", {"draft_id": draft["draft_id"]}))
    assert not result["checks"]["conflicts"] and not result["checks"]["verified"]
    version = service.commit("alice", draft["draft_id"])
    assert version["number"] == 1 and version["plan"] is None


@pytest.mark.parametrize("target", ["places.yaml", "bookings.yaml", "days/2030-06-10.yaml", "malformed", "planned_day"])
def test_import_rejects_files_that_disagree_with_the_version(service, plan, tmp_path, target):
    service.commit("alice", propose(service, decisions=[DECISION])["draft_id"])
    if target == "planned_day":
        draft = service.propose("alice", ctx_id=service.turn("alice", "Make a plan.")["ctx_id"], plan=plan)
        service.commit("alice", draft["draft_id"], accept_unverified=True)
    path = service.store.export("alice", tmp_path / "export")
    if target == "planned_day":
        day = next((path / "days").glob("*.yaml"))
        day.write_text(yaml.safe_dump(dict(yaml.safe_load(day.read_text()), title="Changed outside the snapshot")))
    elif target == "malformed":
        (path / "places.yaml").write_text("[")
    else:
        (path / target).write_text("- id: unexpected\n")
    with closing(Store(tmp_path / "copy.sqlite")) as copy:
        with pytest.raises(ValueError, match="Export view differs from its version snapshot"):
            copy.import_directory("alice", path)
        assert not any(copy.all(table, "alice") for table in TABLES)


@pytest.fixture
def git_service(tmp_path):
    repo = workspace.init(tmp_path / "repo")
    with closing(Store(repo.state_path)) as store:
        service = Tripwright(store, repository=repo, commit_wait=0)
        try:
            yield service
        finally:
            service.jobs.stop()


def assert_refused_without_writes(service, ctx, reason, **arguments):
    service.committer.flush()
    head = service.repository.git.rev()
    before = {table: service.store.all(table, "local") for table in TABLES}
    arguments.setdefault("changes", dict(items=[ITEM]))
    with pytest.raises(ValueError, match=reason):
        service.propose("local", ctx_id=ctx, **arguments)
    for table in TABLES:
        assert service.store.all(table, "local") == before[table], table
    service.committer.flush()
    assert service.committer.blocked() is None
    assert service.repository.git.rev() == head


def test_mixed_restore_cannot_commit_requirements_before_rejection(git_service):
    ctx = git_service.turn("local", WORDS)["ctx_id"]
    assert git_service.current_trip("local") is None
    assert_refused_without_writes(git_service, ctx, "restore_version takes", restore_version=1,
                                  plan={"id": "2030-06-rogue"}, changes={"items": [ITEM]})


def test_git_needs_a_destination_before_acknowledging_the_first_ledger_version(git_service, plan):
    service = git_service
    repo = service.repository
    ctx = service.turn("local", WORDS)["ctx_id"]
    assert_refused_without_writes(service, ctx, "new_trip")
    for table in ("versions", "items", "drafts", "jobs"):
        assert service.store.all(table, "local") == []
    proposal = service.propose("local", ctx_id=ctx, plan=plan, changes=dict(items=[ITEM]))
    assert proposal["recorded_first"]["committed"]
    service.committer.flush()
    loaded = repo.load()
    assert not loaded["problems"] and loaded["trip"] == plan["id"]
    [version] = loaded["tables"]["versions"]
    assert version["plan"] is None
    [item] = loaded["tables"]["items"]
    assert item["text"] == WORDS
    saved = service.commit("local", proposal["draft_id"], accept_unverified=True)
    service.committer.flush()
    assert [v["plan"] for v in repo.load()["tables"]["versions"]] == [None, saved["plan"]]


@pytest.mark.parametrize("planned", [False, True])
def test_another_trips_requirements_cannot_land_in_the_active_trip(git_service, plan, planned):
    service = git_service
    active = "2030-06-trip-a"
    turn = service.turn("local", "Start trip A.", new_trip=active)
    if planned:
        draft = service.propose("local", ctx_id=turn["ctx_id"], plan=dict(plan, id=active))
        service.commit("local", draft["draft_id"], accept_unverified=True)
    ctx = service.turn("local", WORDS)["ctx_id"]
    assert_refused_without_writes(service, ctx, "plan.id must be the current trip", plan=dict(plan, id="2031-09-trip-b"))
    loaded = service.repository.load()
    assert loaded["trip"] == active and not loaded["tables"]["items"]
    assert len(loaded["tables"]["versions"]) == int(planned)


@pytest.mark.parametrize("wanted, reason", [
    ("2030-06-dup", 'turn\\(trip="2030-06-fjord"\\)'),
    ("2030-06-fjord", "already exists"),
])
def test_unselected_trip_checks_dates_and_existing_folders_before_saving(git_service, plan, wanted, reason):
    repo = git_service.repository
    existing = "2030-06-fjord"
    relative = layout.trip_folder(existing) + "/trip.yaml"
    path = repo.root / relative
    path.parent.mkdir(parents=True)
    metadata = dict(id=existing)
    if wanted != existing:
        metadata.update(start="2030-06-10", end="2030-06-10")
    path.write_text(layout.dump(metadata))
    repo.git.commit("Open another trip", add=[relative], remove=[], when=now())
    ctx = git_service.turn("local", WORDS)["ctx_id"]
    assert_refused_without_writes(git_service, ctx, reason, plan=dict(plan, id=wanted))
    assert git_service.current_trip("local") is None
    assert not (repo.root / layout.trip_folder("2030-06-dup")).exists()
    assert yaml.safe_load(path.read_text()) == metadata


@pytest.mark.parametrize("wanted", ["", "  ", "../escape", ".hidden", "sub/dir", 42])
@pytest.mark.parametrize("changes", [{}, dict(items=[ITEM])], ids=["plan", "plan-and-requirement"])
def test_bad_trip_id_cannot_start_a_write(git_service, plan, wanted, changes):
    ctx = git_service.turn("local", WORDS)["ctx_id"]
    assert_refused_without_writes(git_service, ctx, "plan.id|Trip ID", plan=dict(plan, id=wanted), changes=changes)
    assert git_service.current_trip("local") is None


@pytest.mark.parametrize("arguments, reason", [
    (dict(plan={}), "plan.id"),
    (dict(plan="invalid"), "Invalid plan"),
    (dict(plan={"id": "test-trip"}, days=[]), "Send either the complete plan"),
])
def test_invalid_proposal_shape_cannot_select_a_trip(git_service, arguments, reason):
    ctx = git_service.turn("local", WORDS)["ctx_id"]
    assert_refused_without_writes(git_service, ctx, reason, **arguments)


@pytest.mark.parametrize("missing", ["only", "older", "latest"])
def test_check_reports_missing_digest_without_adopting_a_manual_plan(git_service, plan, missing):
    service = git_service
    repo = service.repository
    ctx = service.turn("local", WORDS, new_trip=plan["id"])["ctx_id"]
    first = service.propose("local", ctx_id=ctx, changes=dict(items=[ITEM]))
    service.commit("local", first["draft_id"])
    if missing != "only":
        draft = service.propose("local", ctx_id=service.turn("local", "Make a plan.")["ctx_id"], plan=plan)
        service.commit("local", draft["draft_id"], accept_unverified=True)
    service.committer.flush()
    relative = layout.trip_folder(plan["id"]) + "/plan/versions.jsonl"
    log = repo.root / relative
    rows = [json.loads(line) for line in log.read_text().splitlines()]
    assert rows[0]["plan_digest"] is None
    damaged = rows[-1] if missing == "latest" else rows[0]
    del damaged["plan_digest"]
    log.write_text("".join(layout.line(row) for row in rows))
    repo.git.commit("Remove digest", add=[relative], remove=[], when=now())
    result = files.check(repo)
    assert result["ok"] is False
    assert f"plan/versions.jsonl: the plan of {damaged['id']} is not in this history" in result["problems"]
    assert repo.load()["manual_plan"] is None


def test_git_sync_and_replay_onto_the_first_plan(tmp_path, monkeypatch):
    monkeypatch.syspath_prepend(str(Path(__file__).parents[1] / "repo"))
    from repo_fixtures import TRIP, Writer, bare, clone, new_repository, seeded

    remote = bare(tmp_path / "remote.git")
    with closing(Writer(new_repository(tmp_path / "first", remote=remote))) as first:
        turn = first.turn(WORDS, "one")
        first.commit(first.propose(turn, "one", changes=dict(decisions=[DECISION])), "one")
        assert first.service.committer.flush()["pushed"] == "ok"
        folder = first.root / layout.trip_folder(TRIP)
        assert yaml.safe_load((folder / "trip.yaml").read_text()) == {"id": TRIP}
        log = "plan/versions.jsonl"
        row = json.loads((folder / log).read_text())
        assert row["plan_digest"] is None
        assert files.check(first.repository)["problems"] == []
        damaged = first.repository.committed()
        damaged[f"{layout.trip_folder(TRIP)}/{log}"] = json.dumps(dict(row, plan_digest="sha256:missing")) + "\n"
        assert any("not in this history" in error for error in index.generation(damaged)["problems"])
        with closing(Writer(clone(remote, tmp_path / "second"))) as second:
            turn = first.turn("No luggage.", "two")
            draft = first.propose(turn, "two", changes=dict(facts=[FACT]))
            local = first.commit(draft, "two")
            assert local["plan"] is None
            seeded(second)
            plan = second.service.state("local")["plan"]
            assert plan
            assert first.service.committer.flush()["pushed"] == "ok"
            assert first.ops()[local["write"]["op_id"]]["state"] == "effective"
            generation = first.repository.load()
            assert not generation["problems"]
            tables = generation["tables"]
            assert [v["plan"] for v in tables["versions"]] == [None, plan, plan]
            assert tables["facts"][0]["key"] == "luggage" and tables["decisions"][0]["choice"] == "slow"
