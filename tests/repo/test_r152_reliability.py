"""Regression tests for server-side reliability fixes (non-blocking Git sync, deferred requirements-first poke,
non-user turns vs unsettled commit gate, read-only SQLite snapshots & WAL topic tracker, and fare recheck reuse window).

All places, dates, URLs, and quotes in this file are fictional fixtures."""
from __future__ import annotations

import asyncio
from contextlib import contextmanager
from pathlib import Path
import sqlite3
import threading
import time
from copy import deepcopy

import pytest

from repo_fixtures import TRIP, Writer, bare, clone, git, new_repository, page_answer, plan, seeded
from tripwright.backends.postgres import PostgresStore
from tripwright.events import spoken
from tripwright.guidance.topic_tracker import SQLiteTopicBackend, TopicState
from tripwright.repo import files as repo_files
from tripwright.repo import layout, snapshot
from tripwright.repo.workspace import Repository
from tripwright.service import Tripwright
from tripwright.site import publish as sharing
from tripwright.storage import Store, _PINNED_FROM, now
from tripwright.trip import aware


def _fact(text: str, key: str) -> dict:
    return dict(
        facts=[
            dict(
                key=key,
                value=True,
                text=text,
                subject=["p1"],
                true_from=now(),
                invalidated_by="user says otherwise",
                source=dict(event="this", basis="user_explicit"),
            )
        ]
    )


def _updated_day(service: Tripwright, owner: str, title: str) -> dict:
    day = deepcopy(service.versions.current(owner)["plan"]["days"][0])
    day["title"] = title
    return day


# --- Item 1: Network Git push/fetch must not hold committer.lock -----------------------


def test_r152_item1_slow_push_and_fetch_do_not_block_foreground(tmp_path, monkeypatch):
    remote = bare(tmp_path / "remote.git")
    repository = Repository(new_repository(tmp_path / "repo", remote=remote), owner="local")
    store = Store(repository.state_path)
    service = Tripwright(store, repository=repository, commit_wait=0)
    try:
        t0 = service.turn("local", "Create the fictional fjord trip.", "seed")
        d0 = service.propose("local", ctx_id=t0["ctx_id"], base_version=0, plan=plan(), idempotency_key="seed")
        service.commit("local", d0["draft_id"], "seed", accept_unverified=True)
        assert service.committer.flush()["pushed"] == "ok"

        # Prepare a pending write so flush() performs a real push.
        service.turn("local", "Add a note before slow push.", "before-push")

        real_push = repository.git.push
        push_started = threading.Event()

        def slow_push(remote_name, branch, **kwargs):
            push_started.set()
            time.sleep(1.5)
            return real_push(remote_name, branch, **kwargs)

        monkeypatch.setattr(repository.git, "push", slow_push)

        flush_out: dict = {}
        flush_err: list[BaseException] = []

        def run_flush():
            try:
                flush_out["result"] = service.committer.flush()
            except BaseException as exc:  # pragma: no cover - surfaced below
                flush_err.append(exc)

        worker = threading.Thread(target=run_flush)
        worker.start()
        assert push_started.wait(timeout=5.0), "slow push never started"

        # Foreground turn, propose, and web_evidence (record_evidence) must all complete without waiting on push.
        started = time.monotonic()
        fg_turn = service.turn("local", "Quick foreground question during push.", "fg-during-push")
        fg_draft = service.propose(
            "local",
            ctx_id=fg_turn["ctx_id"],
            base_version=fg_turn["base_version"],
            days=[_updated_day(service, "local", "Fjord day — concurrent")],
            idempotency_key="fg-propose",
        )
        fg_ev = asyncio.run(
            service.query(
                "local",
                "web_evidence",
                dict(
                    type="price",
                    read_from="page",
                    url="https://tickets.example.org/fjord-boat",
                    quote="Single ferry ticket 18 EUR",
                    claim="Ferry ticket 18 EUR",
                ),
            )
        )
        elapsed_push = time.monotonic() - started
        assert elapsed_push < 0.5, f"foreground blocked on push for {elapsed_push:.2f}s"
        assert fg_draft["status"] == "proposed"
        assert fg_ev["evidence"]["id"]

        worker.join(timeout=10.0)
        assert not flush_err, flush_err
        assert flush_out["result"]["pushed"] == "ok"

        # Restore fast push and flush remaining concurrent writes; verify nothing was lost.
        monkeypatch.setattr(repository.git, "push", real_push)
        assert service.committer.flush()["pushed"] == "ok"
        assert service.state("local", view="sync")["unsynced"] == 0
        remote_body = git(remote, "log", "--format=%B", "main")
        assert fg_turn["write"]["op_id"] in remote_body
        assert any(ev["id"] == fg_ev["evidence"]["id"] for ev in store.all("evidence", "local"))

        # Slow fetch inside sync(push=False) must likewise leave foreground turn unblocked.
        real_fetch = repository.git.fetch
        fetch_started = threading.Event()

        def slow_fetch(remote_name, branch):
            fetch_started.set()
            time.sleep(1.5)
            return real_fetch(remote_name, branch)

        monkeypatch.setattr(repository.git, "fetch", slow_fetch)
        sync_out: dict = {}

        def run_sync():
            sync_out["result"] = service.committer.sync(push=False)

        sync_thread = threading.Thread(target=run_sync)
        sync_thread.start()
        assert fetch_started.wait(timeout=5.0), "slow fetch never started"

        t_fetch_start = time.monotonic()
        fg_during_fetch = service.turn("local", "Foreground turn during slow fetch.", "fg-during-fetch")
        elapsed_fetch = time.monotonic() - t_fetch_start
        assert elapsed_fetch < 0.5, f"foreground blocked on fetch for {elapsed_fetch:.2f}s"

        sync_thread.join(timeout=10.0)
        assert sync_out["result"]["fetched"] is True
        monkeypatch.setattr(repository.git, "fetch", real_fetch)
        assert service.committer.flush()["pushed"] == "ok"
        assert fg_during_fetch["write"]["op_id"] in git(remote, "log", "--format=%B", "main")
    finally:
        service.committer.stop(budget=5.0)
        service.jobs.stop()
        store.close()


def test_r152_item1_rejected_push_concurrent_write_and_clean_stop(tmp_path, monkeypatch):
    remote = bare(tmp_path / "remote.git")
    first = Writer(new_repository(tmp_path / "laptop", remote=remote))
    seeded(first)
    second = Writer(clone(remote, tmp_path / "phone"))
    try:
        # Second writer pushes a fact first so first's next push is rejected.
        second.turn("Phone adds a raincoat fact.", "phone-fact", record=_fact("p1 carries a raincoat", "raincoat"))
        assert second.service.committer.flush()["pushed"] == "ok"

        # First writer records a local fact before flushing.
        first_op = first.turn("Laptop adds a bottle fact.", "laptop-fact", record=_fact("p1 carries a bottle", "bottle"))

        real_fetch = first.repository.git.fetch
        fetch_started = threading.Event()
        fetch_calls = {"n": 0}

        def slow_first_fetch(remote_name, branch):
            fetch_calls["n"] += 1
            if fetch_calls["n"] == 1:
                fetch_started.set()
                time.sleep(1.5)
            return real_fetch(remote_name, branch)

        monkeypatch.setattr(first.repository.git, "fetch", slow_first_fetch)

        flush_out: dict = {}
        flush_err: list[BaseException] = []

        def run_flush():
            try:
                flush_out["result"] = first.service.committer.flush()
            except BaseException as exc:  # pragma: no cover
                flush_err.append(exc)

        bg = threading.Thread(target=run_flush)
        bg.start()
        assert fetch_started.wait(timeout=5.0), "rejected push did not enter fetch"

        # Foreground write during rejected push's fetch must not block and must not be lost on rebase/swap.
        started = time.monotonic()
        concurrent_op = first.turn(
            "Concurrent snack fact during rejected push.",
            "fg-during-reject",
            record=_fact("p1 carries trail snacks", "snacks"),
        )
        elapsed = time.monotonic() - started
        assert elapsed < 0.5, f"foreground blocked during rejected push fetch for {elapsed:.2f}s"

        bg.join(timeout=15.0)
        assert not flush_err, flush_err
        assert flush_out["result"]["pushed"] == "ok"

        # Flush any op that landed after the rebase commit; verify all three facts exist locally and on remote.
        monkeypatch.setattr(first.repository.git, "fetch", real_fetch)
        if first.service.state("local", view="sync")["unsynced"]:
            assert first.service.committer.flush()["pushed"] == "ok"

        keys = {fact["key"] for fact in first.store.all("facts", "local")}
        assert {"raincoat", "bottle", "snacks"} <= keys, keys
        remote_body = git(remote, "log", "--format=%B", "main")
        assert first_op["write"]["op_id"] in remote_body
        assert concurrent_op["write"]["op_id"] in remote_body

        # Graceful stop() while a brief push is in flight must not deadlock and finishes within budget.
        first.turn("Final note before stop.", "before-stop")
        real_push = first.repository.git.push
        stop_push_started = threading.Event()

        def brief_slow_push(remote_name, branch, **kwargs):
            stop_push_started.set()
            time.sleep(0.3)
            return real_push(remote_name, branch, **kwargs)

        monkeypatch.setattr(first.repository.git, "push", brief_slow_push)
        first.service.committer.batch_seconds = 0.0
        first.service.committer.start()
        first.service.committer.poke()
        assert stop_push_started.wait(timeout=5.0)
        stop_start = time.monotonic()
        first.service.committer.stop(budget=5.0)
        assert time.monotonic() - stop_start < 4.0
        assert first.service.state("local", view="sync")["unsynced"] == 0
    finally:
        first.close()
        second.close()


# --- Item 2: propose(_requirements_first) defers poke and recovers proposed draft ------


def test_r152_item2_requirements_first_defers_poke_and_recovers_proposed_draft(tmp_path, monkeypatch):
    remote = bare(tmp_path / "remote.git")
    repository = Repository(new_repository(tmp_path / "repo", remote=remote), owner="local")
    store = Store(repository.state_path)
    service = Tripwright(store, repository=repository, commit_wait=0)
    try:
        t0 = service.turn("local", "Create the fictional fjord trip.", "seed")
        d0 = service.propose("local", ctx_id=t0["ctx_id"], base_version=0, plan=plan(), idempotency_key="seed")
        service.commit("local", d0["draft_id"], "seed", accept_unverified=True)
        assert service.committer.flush()["pushed"] == "ok"

        t1 = service.turn("local", "Prefer slow mornings and rename day one.", "req-day")
        assert service.committer.flush()["pushed"] == "ok"

        real_push = repository.git.push
        push_started = threading.Event()
        slow_enabled = {"on": True}

        def slow_push(remote_name, branch, **kwargs):
            if slow_enabled["on"]:
                push_started.set()
                time.sleep(1.5)
            return real_push(remote_name, branch, **kwargs)

        monkeypatch.setattr(repository.git, "push", slow_push)

        service.committer.batch_seconds = 0.0
        service.committer.start()

        # Track whether committer.poke() is invoked before the plan-draft _propose_tool runs.
        plan_propose_started = {"seen": False}
        poke_events: list[bool] = []
        orig_propose_tool = service._propose_tool
        orig_poke = service.committer.poke

        def tracked_propose_tool(owner, *args, **kwargs):
            if kwargs.get("days") is not None or kwargs.get("plan") is not None:
                plan_propose_started["seen"] = True
            return orig_propose_tool(owner, *args, **kwargs)

        def tracked_poke():
            poke_events.append(plan_propose_started["seen"])
            orig_poke()
            # Deterministic barrier: if a push is triggered right now, wait only for push to *start* (~20ms),
            # not for its 1.5s sleep to complete.
            if slow_enabled["on"] and not push_started.is_set() and service.outbox.open("local", ("received",)):
                push_started.wait(timeout=2.0)

        monkeypatch.setattr(service, "_propose_tool", tracked_propose_tool)
        monkeypatch.setattr(service.committer, "poke", tracked_poke)

        pref = dict(
            kind="preference",
            key="morning_pace",
            quote="Prefer slow mornings",
            text="Keep mornings unhurried",
            subject=["p1"],
            strength="prefer",
            source=dict(event="this", basis="user_explicit"),
        )
        updated_day = _updated_day(service, "local", "Fjord day — slow morning")

        started = time.monotonic()
        draft = service.propose(
            "local",
            ctx_id=t1["ctx_id"],
            base_version=t1["base_version"],
            days=[updated_day],
            changes=dict(items=[pref]),
            idempotency_key="req-day-propose",
        )
        elapsed = time.monotonic() - started

        assert elapsed < 0.8, f"propose blocked on self-poked push for {elapsed:.2f}s"
        assert draft["recorded_first"]["committed"] is True
        stored_draft = store.get("drafts", "local", draft["draft_id"])
        assert stored_draft["ledger_only"] is False
        assert stored_draft["plan"]["days"][0]["title"] == "Fjord day — slow morning"
        # poke() must only happen AFTER the plan draft _propose_tool started (in propose's finally).
        assert poke_events and all(poke_events), f"premature poke before plan draft: {poke_events}"

        # Idempotent retry of the exact same call returns the same plan draft and creates no duplicate version.
        versions_before_retry = len(store.all("versions", "local"))
        retry = service.propose(
            "local",
            ctx_id=t1["ctx_id"],
            base_version=t1["base_version"],
            days=[updated_day],
            changes=dict(items=[pref]),
            idempotency_key="req-day-propose",
        )
        assert retry["draft_id"] == draft["draft_id"]
        assert retry["recorded_first"]["draft_id"] == draft["recorded_first"]["draft_id"]
        assert len(store.all("versions", "local")) == versions_before_retry
    finally:
        service.committer.stop(budget=5.0)
        service.jobs.stop()
        store.close()


def test_r152_item2_requirements_first_recovers_proposed_draft_on_retry(tmp_path, monkeypatch):
    """Interruption between ledger-only _propose_tool and _commit_tool leaves done(status='proposed');
    retrying the same propose must resume committing that draft rather than failing or orphaning it."""
    store = Store(tmp_path / "recover.sqlite")
    service = Tripwright(store)
    try:
        t0 = service.turn("alice", "Create fictional fjord trip.", "seed")
        d0 = service.propose("alice", ctx_id=t0["ctx_id"], base_version=0, plan=plan(), idempotency_key="seed")
        service.commit("alice", d0["draft_id"], "seed", accept_unverified=True)

        t2 = service.turn("alice", "Note my cabin preference and rename day one.", "req-recover")
        setting_item = dict(
            kind="setting",
            key="cabin_preference",
            value="window_seat",
            quote="cabin preference",
            text="Prefer window seat on ferry",
            subject=["p1"],
            strength="prefer",
            source=dict(event="this", basis="user_explicit"),
        )
        day2 = _updated_day(service, "alice", "Fjord day — recovered")

        orig_commit_tool = service._commit_tool
        boom_once = {"armed": True}

        def failing_commit_once(*args, **kwargs):
            if boom_once["armed"]:
                boom_once["armed"] = False
                raise RuntimeError("simulated interruption before ledger commit")
            return orig_commit_tool(*args, **kwargs)

        monkeypatch.setattr(service, "_commit_tool", failing_commit_once)
        with pytest.raises(RuntimeError, match="simulated interruption"):
            service.propose(
                "alice",
                ctx_id=t2["ctx_id"],
                base_version=t2["base_version"],
                days=[day2],
                changes=dict(items=[setting_item]),
                idempotency_key="req-recover-propose",
            )

        orphan = next(
            d for d in store.all("drafts", "alice") if d.get("idempotency_key") == "req-recover-propose:requirements"
        )
        assert orphan["status"] == "proposed"

        # Retry after recovery must commit the existing `orphan` draft rather than fail or duplicate it.
        monkeypatch.setattr(service, "_commit_tool", orig_commit_tool)
        recovered = service.propose(
            "alice",
            ctx_id=t2["ctx_id"],
            base_version=t2["base_version"],
            days=[day2],
            changes=dict(items=[setting_item]),
            idempotency_key="req-recover-propose",
        )
        assert recovered["recorded_first"]["committed"] is True, recovered.get("recorded_first")
        assert recovered["recorded_first"]["draft_id"] == orphan["id"]
        assert store.get("drafts", "alice", orphan["id"])["status"] == "committed"
        assert store.get("drafts", "alice", recovered["draft_id"])["ledger_only"] is False
    finally:
        service.jobs.stop()
        store.close()


# --- Item 3: from_user=False does not trigger Unsettled commit gate & roundtrips -------


def test_r152_item3_non_user_turn_does_not_block_commit_and_roundtrips(tmp_path):
    root = new_repository(tmp_path / "repo")
    writer = Writer(root)
    try:
        seeded(writer)

        # 1. Draft DR1 created; a late non-user turn arrives; commit(DR1) must SUCCEED.
        t_plan = writer.turn("Rename day one to Harbor walk.", "plan-dr1")
        dr1 = writer.propose(t_plan, "plan-dr1", days=[_updated_day(writer.service, "local", "Harbor walk")])
        sys_turn = writer.turn(
            "Periodic fare check completed: no price drop.",
            "sys-check",
            from_user=False,
            nature="agent_inference",
        )
        sys_event_id = sys_turn["receipt"]["event_id"]
        committed = writer.commit(dr1, "commit-dr1", accept_unverified=True)
        assert committed["accepted"] is True and committed["plan"]["days"][0]["title"] == "Harbor walk"

        # 2. Negative guard: a true from_user=True message after draft DR2 MUST still block commit.
        t_plan2 = writer.turn("Rename day one to Pier walk.", "plan-dr2")
        dr2 = writer.propose(t_plan2, "plan-dr2", days=[_updated_day(writer.service, "local", "Pier walk")])
        user_turn = writer.turn("Actually move lunch to 13:00.", "real-user-msg", from_user=True)
        with pytest.raises(ValueError, match="Unsettled messages after the draft") as err:
            writer.commit(dr2, "commit-dr2", accept_unverified=True)
        assert user_turn["receipt"]["event_id"] in str(err.value)

        # 3. A from_user=False turn can itself drive turn -> propose -> commit and lands in raw/.
        t_sys_edit = writer.turn(
            "System schedule adjustment.",
            "sys-plan",
            from_user=False,
            nature="agent_inference",
        )
        dr3 = writer.propose(t_sys_edit, "sys-plan", days=[_updated_day(writer.service, "local", "Fjord loop")])
        v_sys = writer.commit(dr3, "commit-sys-plan", accept_unverified=True)
        assert v_sys["accepted"] is True

        # 4. Repo flush, raw/ front matter format, event_text/event_record round-trip, and `check`.
        writer.service.committer.flush(push=False)
        sys_event = writer.store.get("events", "local", sys_event_id)
        user_event = writer.store.get("events", "local", user_turn["receipt"]["event_id"])
        assert sys_event["received"].get("from_user") is False
        assert "from_user" not in user_event["received"]
        assert spoken(sys_event) is False
        assert spoken(user_event) is True

        sys_raw = layout.event_text(sys_event)
        user_raw = layout.event_text(user_event)
        assert "from_user: false" in sys_raw
        assert "from_user:" not in user_raw
        assert layout.event_record("raw/sys.md", sys_raw) == sys_event
        assert layout.event_record("raw/user.md", user_raw) == user_event

        checked = repo_files.check(writer.repository)
        assert checked["ok"] is True, checked["problems"]
        assert checked["problems"] == []
    finally:
        writer.close()

    # 5. Rebuilding index from Git files preserves from_user=False and spoken() == False.
    (root / ".tripwright" / "state.sqlite").unlink()
    rebuilt = Writer(root)
    try:
        reloaded = rebuilt.store.get("events", "local", sys_event_id)
        assert reloaded["received"].get("from_user") is False
        assert spoken(reloaded) is False
    finally:
        rebuilt.close()


# --- Item 4: read_transaction for snapshots & SQLiteTopicBackend WAL/busy_timeout ------


def test_r152_item4_readonly_snapshot_and_day_state_do_not_take_write_lock(tmp_path):
    db_path = tmp_path / "state.sqlite"
    store = Store(db_path)
    service = Tripwright(store)
    locker = sqlite3.connect(str(db_path), isolation_level=None)
    try:
        t0 = service.turn("alice", "Create fictional fjord trip.", "seed")
        d0 = service.propose("alice", ctx_id=t0["ctx_id"], base_version=0, plan=plan(), idempotency_key="seed")
        service.commit("alice", d0["draft_id"], "seed", accept_unverified=True)

        # Shorten busy_timeout on the test connection so any write-lock acquisition fails quickly.
        store.connection.execute("PRAGMA busy_timeout=200")

        # Hold an active SQLite write lock on a separate connection in WAL mode.
        locker.execute("BEGIN IMMEDIATE")
        locker.execute("INSERT INTO inbox(owner, id, payload) VALUES('other', 'lock-holder', '{}')")

        started = time.monotonic()
        snap = snapshot.take(store, "alice")
        day_view = service.state("alice", view="day", date="2030-06-10")
        elapsed = time.monotonic() - started

        assert elapsed < 0.5, f"read-only snapshot/day view waited {elapsed:.2f}s"
        assert snap["plan_version"] == 1
        assert day_view["version"] == 1
        assert "2030-06-10" in day_view["text"]
    finally:
        if locker.in_transaction:
            locker.rollback()
        locker.close()
        service.jobs.stop()
        store.close()


def test_r152_item4_store_timeout_and_topic_backend_wal(tmp_path):
    default_store = Store(tmp_path / "default.sqlite")
    try:
        assert default_store.connection.execute("PRAGMA busy_timeout").fetchone()[0] == 15000
    finally:
        default_store.close()

    topic_db = tmp_path / "topics.sqlite"
    backend = SQLiteTopicBackend(topic_db)
    try:
        mode = backend.connection.execute("PRAGMA journal_mode").fetchone()[0].lower()
        timeout = backend.connection.execute("PRAGMA busy_timeout").fetchone()[0]
        assert mode == "wal", f"expected WAL mode, got {mode!r}"
        assert timeout == 15000, f"expected busy_timeout=15000, got {timeout!r}"
        backend.put("alice", "2030-06-fjord", "ferry", TopicState(hits=2, hit_turns=(1, 2), last_turn=2))
        loaded = backend.get("alice", "2030-06-fjord", "ferry")
        assert loaded.hits == 2 and loaded.hit_turns == (1, 2)
    finally:
        backend.close()


# --- Item 5: fare web_evidence recheck after 15-minute reuse window --------------------


def test_r152_item5_fare_recheck_after_window_returns_fresh_cite(tmp_path, monkeypatch):
    def set_clock(iso: str):
        _PINNED_FROM.clear()
        monkeypatch.setenv("TRIPWRIGHT_NOW", iso)
        monkeypatch.setenv("TRIPWRIGHT_NOW_SET_AT", str(time.time()))

    set_clock("2027-03-01T03:38:00+01:00")
    store = Store(tmp_path / "fares.sqlite")
    service = Tripwright(store)
    try:
        # Seed a fictional trip in Europe/Oslo (+01:00 in March) so cite formats in CET.
        t0 = service.turn("alice", "Create fictional fjord trip.", "seed")
        p = plan()
        p["timezone"] = "Europe/Oslo"
        d0 = service.propose("alice", ctx_id=t0["ctx_id"], base_version=0, plan=p, idempotency_key="seed")
        service.commit("alice", d0["draft_id"], "seed", accept_unverified=True)

        fare_args = dict(
            type="fare",
            read_from="page",
            url="https://fares.example.org/rail/oslo-bergen",
            quote="13.98 EUR",
            claim="Train Oslo -> Bergen 2030-06-10, 1 adult",
            date="2030-06-10",
            **{"from": "Oslo", "to": "Bergen"},
        )
        price_args = dict(
            type="price",
            read_from="page",
            url="https://tickets.example.org/museum/fjord",
            quote="Adult ticket 12 EUR",
            claim="Museum adult ticket 12 EUR",
        )

        # 03:38: initial fare + non-fare price record.
        first = asyncio.run(service.query("alice", "web_evidence", fare_args))
        price_first = asyncio.run(service.query("alice", "web_evidence", price_args))
        assert not first.get("reused")
        assert "03:38" in first["cite"]

        # 03:45 (+7 min, inside 15-minute reuse window): same fare MUST reuse first record.
        set_clock("2027-03-01T03:45:00+01:00")
        within = asyncio.run(service.query("alice", "web_evidence", fare_args))
        assert within.get("reused") is True
        assert within["evidence"]["id"] == first["evidence"]["id"]

        # 09:00 (+5h22m, past 15-minute reuse window, still within 12h valid_until): MUST record fresh fare & cite.
        set_clock("2027-03-01T09:00:00+01:00")
        rechecked = asyncio.run(service.query("alice", "web_evidence", fare_args))
        assert not rechecked.get("reused"), rechecked
        assert rechecked["evidence"]["id"] != first["evidence"]["id"]
        assert "09:00" in rechecked["cite"] and "03:38" not in rechecked["cite"]
        assert aware(rechecked["evidence"]["fetched_at"]) > aware(first["evidence"]["fetched_at"])
        assert aware(rechecked["evidence"]["valid_until"]) > aware(first["evidence"]["valid_until"])

        # Non-fare web evidence (type="price") at 09:00 MUST still reuse the 03:38 record unchanged.
        price_again = asyncio.run(service.query("alice", "web_evidence", price_args))
        assert price_again.get("reused") is True
        assert price_again["evidence"]["id"] == price_first["evidence"]["id"]

        # 09:06 (+6 min after 09:00): reuses the 09:00 fare record (not the 03:38 one).
        set_clock("2027-03-01T09:06:00+01:00")
        after_recheck = asyncio.run(service.query("alice", "web_evidence", fare_args))
        assert after_recheck.get("reused") is True
        assert after_recheck["evidence"]["id"] == rechecked["evidence"]["id"]
        assert "09:00" in after_recheck["cite"]
    finally:
        service.jobs.stop()
        store.close()


# --- Fix 2 regressions: publish lock/push serialization, rebase window, PG snapshot ----


def _install_slow_pre_receive(bare_repo: Path, seconds: float) -> Path:
    hook = bare_repo / "hooks" / "pre-receive"
    hook.write_text(f"#!/bin/sh\nsleep {seconds}\nexit 0\n", encoding="utf-8")
    hook.chmod(0o755)
    return hook


def test_r152_p3_publish_write_settings_slow_push_does_not_block_foreground(tmp_path, monkeypatch):
    remote = bare(tmp_path / "remote.git")
    writer = Writer(new_repository(tmp_path / "repo", remote=remote))
    try:
        seeded(writer)
        real_push = writer.repository.git.push
        push_started = threading.Event()

        def slow_push(remote_name, branch, **kwargs):
            push_started.set()
            time.sleep(2.0)
            return real_push(remote_name, branch, **kwargs)

        monkeypatch.setattr(writer.repository.git, "push", slow_push)

        publish_out: dict = {}
        publish_err: list[BaseException] = []

        def run_write_settings():
            try:
                publish_out["result"] = sharing._write_settings(
                    writer.repository,
                    TRIP,
                    {"publish": True, "path": "fjord-p3"},
                    writer.service.committer,
                    "tripwright: record the user's public page choice",
                )
            except BaseException as exc:  # pragma: no cover - surfaced below
                publish_err.append(exc)

        worker = threading.Thread(target=run_write_settings)
        worker.start()
        assert push_started.wait(timeout=5.0), "slow share.yaml push never started"

        started = time.monotonic()
        adopted = writer.service.committer.adopt()
        fg_turn = writer.turn("Foreground message while share.yaml pushes.", "fg-during-share-push")
        elapsed = time.monotonic() - started
        head_during_push = writer.service.committer.head_record()
        git_head_during_push = writer.repository.git.rev("HEAD")

        assert elapsed < 0.5, f"foreground blocked on share.yaml push for {elapsed:.2f}s"
        assert adopted is not None
        assert head_during_push is not None
        assert head_during_push["commit"] == git_head_during_push
        assert head_during_push["trip"] == TRIP

        worker.join(timeout=10.0)
        assert not publish_err, publish_err
        revision, saved = publish_out["result"]
        assert saved["path"] == "fjord-p3"
        assert git(remote, "rev-parse", "main").strip() == revision
        remote_yaml = git(remote, "show", f"main:trips/{TRIP}/share.yaml")
        assert "path: fjord-p3" in remote_yaml and "publish: true" in remote_yaml

        monkeypatch.setattr(writer.repository.git, "push", real_push)
        assert writer.service.committer.flush()["pushed"] == "ok"
        assert fg_turn["write"]["op_id"] in git(remote, "log", "--format=%B", "main")
    finally:
        writer.service.committer.stop(budget=5.0)
        writer.close()


def test_r152_p4_publish_write_settings_and_flush_serialize_without_collision(tmp_path, monkeypatch):
    remote = bare(tmp_path / "remote.git")
    writer = Writer(new_repository(tmp_path / "repo", remote=remote))
    try:
        seeded(writer)
        hook = _install_slow_pre_receive(remote, 1.0)

        bg_turn = writer.turn("Background note queued before concurrent share.yaml write.", "bg-note-p4")

        real_push = writer.repository.git.push
        push_started = threading.Event()
        flight_lock = threading.Lock()
        flight = {"current": 0, "max": 0}

        def observed_push(remote_name, branch, **kwargs):
            with flight_lock:
                flight["current"] += 1
                flight["max"] = max(flight["max"], flight["current"])
                push_started.set()
            try:
                return real_push(remote_name, branch, **kwargs)
            finally:
                with flight_lock:
                    flight["current"] -= 1

        monkeypatch.setattr(writer.repository.git, "push", observed_push)

        flush_out: dict = {}
        flush_err: list[BaseException] = []

        def run_flush():
            try:
                flush_out["result"] = writer.service.committer.flush()
            except BaseException as exc:  # pragma: no cover - surfaced below
                flush_err.append(exc)

        bg = threading.Thread(target=run_flush)
        bg.start()
        assert push_started.wait(timeout=5.0), "background flush never entered git push"

        # Concurrently commit and push share.yaml while background flush is inside remote pre-receive.
        revision, saved = sharing._write_settings(
            writer.repository,
            TRIP,
            {"publish": True, "path": "fjord-p4"},
            writer.service.committer,
            "tripwright: record the user's public page choice",
        )

        bg.join(timeout=15.0)
        assert not flush_err, flush_err
        assert flush_out["result"]["pushed"] == "ok"
        assert flight["max"] == 1, f"concurrent remote pushes overlapped: max_in_flight={flight['max']}"
        assert saved["path"] == "fjord-p4"
        assert revision in git(remote, "rev-list", "main")
        assert bg_turn["write"]["op_id"] in git(remote, "log", "--format=%B", "main")
        assert "path: fjord-p4" in git(remote, "show", f"main:trips/{TRIP}/share.yaml")

        # Piggybacked pending_sync settles cleanly and writing another trip's share.yaml keeps the active trip.
        hook.unlink()
        monkeypatch.setattr(writer.repository.git, "push", lambda *args, **kwargs: "unreachable")
        pending_turn = writer.turn("Offline note waiting to piggyback.", "piggyback-p4")
        assert writer.service.committer.flush()["pushed"] == "unreachable"
        assert writer.service.state("local", view="sync")["unsynced"] == 1
        assert (writer.service.committer.blocked() or {}).get("kind") == "network"

        monkeypatch.setattr(writer.repository.git, "push", real_push)
        other_trip = "2030-09-harbor"
        sharing._write_settings(
            writer.repository,
            other_trip,
            {"publish": True, "path": "harbor-p4"},
            writer.service.committer,
            "tripwright: choose public page path",
        )
        assert writer.service.committer.head_record()["trip"] == TRIP
        assert writer.service.state("local", view="sync")["unsynced"] == 0
        assert not (writer.service.committer.blocked() or {}).get("kind")
        assert pending_turn["write"]["op_id"] in git(remote, "log", "--format=%B", "main")
        assert "path: harbor-p4" in git(remote, "show", f"main:trips/{other_trip}/share.yaml")
    finally:
        writer.service.committer.stop(budget=5.0)
        writer.close()


def test_r152_p9_concurrent_background_committer_and_publisher_end_to_end(tmp_path):
    remote = bare(tmp_path / "private.git")
    public = bare(tmp_path / "public.git")
    data_dir = tmp_path / "data"
    writer = Writer(new_repository(tmp_path / "service", remote=remote))
    committer = writer.service.committer
    try:
        seeded(writer)
        sharing.connect(data_dir, str(public))
        committer.publisher.data_dir = data_dir
        committer.publisher.quiet = 0.15
        committer.batch_seconds = 0.05

        # Install realistic ~0.8s remote push latency after seeding.
        _install_slow_pre_receive(remote, 0.8)

        # User agrees to publish; flush() lands share_page=on and schedules background Publisher.
        page_answer(writer, key="p9-yes", value="on")

        # Real background committer thread starts and immediately flushes follow-up user messages
        # while the Publisher thread wakes up and commits/pushes share.yaml.
        committer.start()
        chat1 = writer.turn("Keep planning: prefer a ferry around 10:00.", "p9-chat-1")
        committer.poke()
        time.sleep(0.25)
        t_fg = time.monotonic()
        chat2 = writer.turn("Also add a lighthouse stop after lunch.", "p9-chat-2")
        fg_elapsed = time.monotonic() - t_fg
        committer.poke()
        assert fg_elapsed < 0.5, f"foreground turn stalled during concurrent publish/push ({fg_elapsed:.2f}s)"

        deadline = time.monotonic() + 25.0
        share_rec = None
        while time.monotonic() < deadline:
            try:
                rec = writer.store.get("share", "local", TRIP)
                if rec.get("status") in ("published", "error"):
                    share_rec = rec
                    break
            except ValueError:
                pass
            time.sleep(0.05)

        assert share_rec is not None, "publisher did not finish within timeout"
        assert share_rec["status"] == "published", f"expected published, got {share_rec}"
        assert git(public, "show", f"main:{share_rec['path']}/index.html")

        sync_deadline = time.monotonic() + 15.0
        while time.monotonic() < sync_deadline and writer.service.state("local", view="sync")["unsynced"] > 0:
            committer.poke()
            time.sleep(0.05)

        assert writer.service.state("local", view="sync")["unsynced"] == 0
        remote_body = git(remote, "log", "--format=%B", "main")
        assert chat1["write"]["op_id"] in remote_body
        assert chat2["write"]["op_id"] in remote_body
        assert "publish: true" in git(remote, "show", f"main:trips/{TRIP}/share.yaml")
    finally:
        committer.stop(budget=8.0)
        writer.close()


def test_r152_p1b_rebase_preserves_concurrent_fact_evidence_and_version(tmp_path, monkeypatch):
    remote = bare(tmp_path / "remote.git")
    first = Writer(new_repository(tmp_path / "laptop", remote=remote))
    seeded(first)
    second = Writer(clone(remote, tmp_path / "phone"))
    try:
        # Remote advances with a different fact so first's sync() must execute _rebase().
        second.turn("Phone notes raincoat.", "p1b-phone", record=_fact("p1 packs a raincoat", "raincoat"))
        assert second.service.committer.flush()["pushed"] == "ok"

        # Local has one initial pending fact plus one drafted version ready to commit during _rebase().
        first.turn("Laptop notes bottle.", "p1b-bottle", record=_fact("p1 packs a bottle", "bottle"))
        t_draft = first.turn("Prepare day-one title update.", "p1b-draft-turn")
        draft = first.propose(
            t_draft,
            "p1b-draft",
            days=[_updated_day(first.service, "local", "Fjord day — during rebase")],
        )

        orig_take_in = first.service.take_in
        orig_replayed = first.service.committer._replayed
        window_open = threading.Event()
        fact_ready = threading.Event()
        ev_ready = threading.Event()
        fact_tid: dict[str, int | None] = {"id": None}
        ev_tid: dict[str, int | None] = {"id": None}

        def gated_take_in():
            orig_take_in()
            tid = threading.get_ident()
            if tid == fact_tid["id"]:
                fact_ready.set()
                assert window_open.wait(timeout=10.0), "rebase window never opened for fact thread"
            elif tid == ev_tid["id"]:
                ev_ready.set()
                assert window_open.wait(timeout=10.0), "rebase window never opened for evidence thread"

        monkeypatch.setattr(first.service, "take_in", gated_take_in)

        results: dict = {}
        errors: list[BaseException] = []

        def run_fact():
            fact_tid["id"] = threading.get_ident()
            try:
                results["fact"] = first.turn(
                    "Concurrent compass fact during rebase.",
                    "p1b-compass",
                    record=_fact("p1 packs a compass", "compass"),
                )
            except BaseException as exc:  # pragma: no cover - surfaced below
                errors.append(exc)

        def run_evidence():
            ev_tid["id"] = threading.get_ident()
            try:
                results["evidence"] = asyncio.run(
                    first.service.query(
                        "local",
                        "web_evidence",
                        dict(
                            type="price",
                            read_from="page",
                            url="https://tickets.example.org/harbor-shuttle",
                            quote="Shuttle ticket 9 EUR",
                            claim="Harbor shuttle ticket 9 EUR",
                        ),
                    )
                )
            except BaseException as exc:  # pragma: no cover - surfaced below
                errors.append(exc)

        def run_commit():
            try:
                results["version"] = first.commit(draft, "p1b-commit", accept_unverified=True)
            except BaseException as exc:  # pragma: no cover - surfaced below
                errors.append(exc)

        fact_thread = threading.Thread(target=run_fact)
        ev_thread = threading.Thread(target=run_evidence)
        commit_thread = threading.Thread(target=run_commit)
        fact_thread.start()
        ev_thread.start()
        assert fact_ready.wait(timeout=5.0), "fact thread did not pass take_in"
        assert ev_ready.wait(timeout=5.0), "evidence thread did not pass take_in"

        replayed_calls = {"n": 0}

        def hooked_replayed(tables, ops, head):
            replayed_calls["n"] += 1
            if replayed_calls["n"] == 1:
                # Commit writes its version + outbox op first (keeping created_at earlier than fact_thread's turn).
                commit_thread.start()
                commit_deadline = time.monotonic() + 5.0
                while time.monotonic() < commit_deadline:
                    if any(op["request"].get("key") == "p1b-commit" for op in first.store.all("outbox", "local")):
                        break
                    time.sleep(0.01)
                assert any(op["request"].get("key") == "p1b-commit" for op in first.store.all("outbox", "local")), (
                    "concurrent commit op did not land before store.replace"
                )
                window_open.set()
                fact_thread.join(timeout=10.0)
                ev_thread.join(timeout=10.0)
                assert not fact_thread.is_alive(), "fact thread hung inside rebase window"
                assert not ev_thread.is_alive(), "evidence thread hung inside rebase window"
            return orig_replayed(tables, ops, head)

        monkeypatch.setattr(first.service.committer, "_replayed", hooked_replayed)

        synced = first.service.committer.sync(push=False)
        commit_thread.join(timeout=10.0)
        assert not commit_thread.is_alive(), "commit thread hung after rebase"
        assert not errors, errors
        assert synced["fetched"] is True

        # Every concurrent write (fact, evidence, version) must survive store.replace().
        fact_keys = {fact["key"] for fact in first.store.all("facts", "local")}
        assert {"raincoat", "bottle", "compass"} <= fact_keys, fact_keys
        ev_id = results["evidence"]["evidence"]["id"]
        assert any(ev["id"] == ev_id for ev in first.store.all("evidence", "local"))
        ver_id = results["version"]["id"]
        assert any(ver["id"] == ver_id for ver in first.store.all("versions", "local"))
        assert first.service.versions.current("local")["plan"]["days"][0]["title"] == "Fjord day — during rebase"

        assert first.service.committer.flush()["pushed"] == "ok"
        assert first.service.state("local", view="sync")["unsynced"] == 0
    finally:
        window_open.set()
        first.service.committer.stop(budget=5.0)
        first.close()
        second.close()


def test_r152_postgres_read_transaction_repeatable_read_and_nesting():
    class FakeConnection:
        def __init__(self):
            self.executed: list[tuple[str, tuple]] = []
            self.commits = 0
            self.rollbacks = 0

        def execute(self, sql: str, params=()):
            self.executed.append((sql, params))
            return self

        def commit(self):
            self.commits += 1

        def rollback(self):
            self.rollbacks += 1

    class FakePool:
        def __init__(self, dsn, **kwargs):
            self.dsn = dsn
            self.kwargs = kwargs
            self.conn = FakeConnection()
            self.acquires = 0

        @contextmanager
        def connection(self):
            self.acquires += 1
            yield self.conn

        def close(self):
            pass

    store = PostgresStore("postgresql://fictional/trips", read_only=True, pool_factory=FakePool)
    conn = store.pool.conn

    # 1. Outer read_transaction uses REPEATABLE READ READ ONLY, nesting reuses it, exit rolls back once.
    with store.read_transaction():
        assert store.pool.acquires == 1
        assert conn.executed == [("BEGIN TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY", ())]
        assert conn.rollbacks == 0
        with store.read_transaction():
            assert store.pool.acquires == 1
            assert len(conn.executed) == 1
            assert conn.rollbacks == 0
        assert conn.rollbacks == 0
    assert conn.rollbacks == 1
    assert conn.commits == 0
    assert store._local.connection is None
    assert store._local.depth == 0

    # 2. Exception inside read_transaction still rolls back and cleans thread-local state.
    with pytest.raises(RuntimeError, match="boom"):
        with store.read_transaction():
            raise RuntimeError("boom")
    assert conn.rollbacks == 2
    assert store._local.connection is None
    assert store._local.depth == 0

    # 3. Nesting read_transaction inside an active write transaction reuses it without reopening or rolling back early.
    before_len = len(conn.executed)
    with store.transaction():
        with store.read_transaction():
            assert store.pool.acquires == 3
            assert not any("REPEATABLE READ" in sql for sql, _ in conn.executed[before_len:])
            assert conn.rollbacks == 2
        assert conn.rollbacks == 2
        assert conn.commits == 0
    assert conn.commits == 1
    assert conn.rollbacks == 2
    assert store._local.connection is None
    assert store._local.depth == 0

