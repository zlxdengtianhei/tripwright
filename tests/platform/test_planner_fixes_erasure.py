"""Deletion, expiring counts, and old databases opening."""
from __future__ import annotations

import json
import sqlite3
import threading
import time

import pytest
from plan_fakes import chart, planning  # noqa: F401
from test_erasure import press as confirm
from test_guides import until
from test_planner import Traveler, ended, left, press, ready, rows, stops, trip, boot  # noqa: F401

from tripwright.platform import allowance as allowance_mod
from tripwright.platform.allowance import Origin
from tripwright.platform.planner.places import PlaceBook
from tripwright.platform.planner.store import RunStore


def test_deleting_an_account_keeps_its_count_with_an_expiry(boot, planning, chart, tmp_path, monkeypatch):  # noqa: F811
    with boot() as client:
        who = ready(Traveler(client, "lea"))
        auth, planner = client.app.state.cloud_auth, client.app.state.planner
        planner.allowance.take(who.user_id, allowance_mod.CHANGE, "before-delete")
        planning.hold_at = "check"
        press(who)
        until(lambda: planning.held)
        run = planner.runs.open_runs()[0]
        erase = auth.erase_account

        def overlap(user):
            gone = erase(user)  # the account is gone before the run comes to save
            planning.hold_at = None
            until(lambda: planner.runs.last(run.ledger).state == "done", seconds=5)
            return gone

        monkeypatch.setattr(auth, "erase_account", overlap)
        confirm(who.browser, "/account/delete", words="delete my account")
        client.app.state.erasure.expire()
        saved = [json.loads(payload) for payload, in rows(tmp_path / "site", "cloud.sqlite", "SELECT payload FROM allowance")]
        account_rows = [row for row in saved if row.get("window") is None]
        assert account_rows and all(row.get("orphan") is not None for row in account_rows)
        assert not any(row["plan"] for row in account_rows)  # the save found the account gone and counted nothing
        assert any(len(row["change"]) == 1 for row in account_rows)
        planner.allowance._clock = lambda: time.time() + 31 * 86400
        client.app.state.erasure.expire()
        again = Traveler(client, "lea")
        assert left(again)["plans_left"] == 1 and left(again)["changes_left"] == 5


def test_network_counts_expire_by_each_plan_time(boot, planning, chart, tmp_path):  # noqa: F811
    with boot() as client:
        allowance = client.app.state.planner.allowance
        now = time.time()
        for hours, name in ((0, "lea"), (18, "tom")):
            allowance._clock = lambda hours=hours: now + hours * 3600
            who = ready(Traveler(client, name))
            press(who)
            assert ended(who)["state"] == "done"
        allowance._clock = lambda: now + 26 * 3600
        client.app.state.erasure.expire()
        saved = [json.loads(payload) for payload, in rows(tmp_path / "site", "cloud.sqlite", "SELECT payload FROM allowance")]
        network = next(row for row in saved if row.get("window") == allowance_mod.DAY_S)
        ages = sorted(round((allowance._clock() - at) / 3600) for at in network["plan"].values())
        assert ages == [8] and network["until"] == pytest.approx(now + 42 * 3600, abs=120)


def test_old_databases_open_and_upgrade(tmp_path):
    (tmp_path / "plans.sqlite").unlink(missing_ok=True)
    with sqlite3.connect(tmp_path / "plans.sqlite") as db:
        db.execute("CREATE TABLE runs (id TEXT PRIMARY KEY, ledger TEXT NOT NULL, lang TEXT NOT NULL, browser TEXT NOT NULL, network TEXT NOT NULL, state TEXT NOT NULL, step TEXT NOT NULL, error TEXT NOT NULL, calls INTEGER NOT NULL, usd REAL NOT NULL, worked_s REAL NOT NULL, brought TEXT NOT NULL, asked_at REAL NOT NULL, changed_at REAL NOT NULL)")
        db.execute("INSERT INTO runs VALUES ('r1', 'ledger', 'en', '', '', 'stopped', 'check', '', 1, 0.1, 5, '{}', 1, 2)")
        db.commit()
    store = RunStore(tmp_path)
    old = store.last("ledger")
    assert old is not None and old.state == "stopped" and old.brought == {} and old.deadline == 0
    begun = store.begin("ledger2", "en", Origin("", "network"))
    assert begun.deadline == 0
    store.close()
    with sqlite3.connect(tmp_path / "plans.sqlite") as db:
        columns = {row[1] for row in db.execute("PRAGMA table_info(runs)")}
    assert not columns & {"calls", "usd", "worked_s", "pending_usd", "pending_at", "pending_work"}
    with sqlite3.connect(tmp_path / "places.sqlite") as db:
        db.execute("CREATE TABLE places (name TEXT NOT NULL, city TEXT NOT NULL, state TEXT NOT NULL DEFAULT 'waiting', lat REAL, lon REAL, urgent INTEGER NOT NULL DEFAULT 0, changed_at REAL NOT NULL, PRIMARY KEY (name, city))")
        db.execute("INSERT INTO places VALUES ('old mill', 'example bay', 'found', 1, 2, 0, 1)")
        db.execute("INSERT INTO places VALUES ('x', 'example bay, door code 4711', 'found', 1, 2, 0, 1)")
        db.commit()
    book = PlaceBook(tmp_path)
    book.close()
    with sqlite3.connect(tmp_path / "places.sqlite") as db:
        kept = db.execute("SELECT name, city FROM places").fetchall()
    assert kept == [("old mill", "example bay")]


def test_an_old_count_row_still_expires(boot, planning, chart, tmp_path):  # noqa: F811
    with boot() as client:
        allowance = client.app.state.planner.allowance
        who = ready(Traveler(client, "lea"))
        press(who)
        assert ended(who)["state"] == "done"
        with sqlite3.connect(tmp_path / "site" / "cloud.sqlite") as db:
            for owner, payload in db.execute("SELECT owner, payload FROM allowance").fetchall():
                row = json.loads(payload)
                row.pop("window", None)
                row.pop("kind", None)
                db.execute("UPDATE allowance SET payload = ? WHERE owner = ?", (json.dumps(row), owner))
            db.commit()
        allowance._clock = lambda: time.time() + 26 * 3600
        client.app.state.erasure.expire()
        saved_now = [json.loads(payload) for payload, in rows(tmp_path / "site", "cloud.sqlite", "SELECT payload FROM allowance")]
        assert any(row.get("until") is None and row["plan"] for row in saved_now)  # the active account's row has no expiry
        assert all(row.get("until") is None or row["until"] > allowance._clock() for row in saved_now)


def test_cleanup_and_account_deletion_acquire_the_cleanup_lock_before_writing(boot, planning, chart, monkeypatch):  # noqa: F811
    with boot() as client:
        who = ready(Traveler(client, "lea"))
        service = client.app.state.erasure
        real_lock, seen = service._one_at_a_time, []

        class Checked:
            def __enter__(self):
                assert not service.workspace.writing._is_owned()  # never writing first
                seen.append("cleanup")
                real_lock.acquire()
                return self

            def __exit__(self, *exc):
                real_lock.release()

        erase, sweep = service.auth.erase_account, threading.Thread(target=service.expire)

        def erase_while_sweeping(user):
            gone = erase(user)
            sweep.start()
            sweep.join(3)
            assert not sweep.is_alive()
            return gone

        monkeypatch.setattr(service, "_one_at_a_time", Checked())
        monkeypatch.setattr(service.auth, "erase_account", erase_while_sweeping)
        service.account(who.user_id)
        assert seen


def test_a_failed_deletion_preparation_leaves_no_mark_and_the_plan_still_saves(boot, planning, chart, monkeypatch):  # noqa: F811
    with boot() as client:
        who = ready(Traveler(client, "lea"))
        service = client.app.state.erasure

        def fail(*args):
            raise OSError("database unavailable")

        with monkeypatch.context() as patch:
            patch.setattr(service, "on_leaving", [fail])
            with pytest.raises(OSError):
                service.account(who.user_id)
        assert not hasattr(service.workspace, "deleting_accounts")
        press(who)
        result = ended(who)
        assert result["state"] == "done" and len(stops(trip(who))) == 4 and result["left"] == 0


def test_an_interrupted_deletion_leaves_the_live_accounts_count_alive(boot, planning, chart, monkeypatch):  # noqa: F811
    with boot() as client:
        who = ready(Traveler(client, "lea"))
        press(who)
        assert ended(who)["left"] == 0
        service = client.app.state.erasure

        def fail(*args):
            raise OSError("test interruption")

        with monkeypatch.context() as patch:
            patch.setattr(service.auth, "erase_account", fail)
            with pytest.raises(OSError):
                service.account(who.user_id)
    with boot() as client:
        current = Traveler(client, "lea")
        client.app.state.planner.allowance._clock = lambda: time.time() + 31 * 86400
        client.app.state.erasure.expire()
        assert left(current)["plans_left"] == 0


def test_a_returned_account_loses_its_orphan_start(boot, planning, chart, tmp_path):  # noqa: F811
    with boot() as client:
        nora = ready(Traveler(client, "nora"))
        press(nora)
        assert ended(nora)["left"] == 0
        confirm(nora.browser, "/account/delete", words="delete my account")
        allowance = client.app.state.planner.allowance
        client.app.state.erasure.expire()
        saved = [json.loads(payload) for payload, in rows(tmp_path / "site", "cloud.sqlite", "SELECT payload FROM allowance")]
        assert any(row.get("orphan") for row in saved if row.get("window") is None)
        returned = Traveler(client, "nora")
        client.app.state.erasure.expire()
        saved = [json.loads(payload) for payload, in rows(tmp_path / "site", "cloud.sqlite", "SELECT payload FROM allowance")]
        assert all(row.get("orphan") is None for row in saved if row.get("window") is None)
        allowance._clock = lambda: time.time() + 400 * 86400
        client.app.state.erasure.expire()
        assert left(returned)["plans_left"] == 0
