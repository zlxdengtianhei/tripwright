"""Count expiry for live, deleted and returned accounts."""
from __future__ import annotations

import json
import threading
import time

from plan_fakes import chart, planning  # noqa: F401
from test_erasure import press as confirm
from test_planner import Traveler, adopt, ended, left, one_change, press, ready, rows, boot  # noqa: F401

from tripwright.platform import allowance as allowance_mod


def saved_rows(tmp_path):
    return [json.loads(payload) for payload, in rows(tmp_path / "site", "cloud.sqlite", "SELECT payload FROM allowance")]


def test_an_active_account_keeps_its_count_past_four_hundred_days(boot, planning, chart, tmp_path):  # noqa: F811
    with boot() as client:
        nora = ready(Traveler(client, "nora"))
        press(nora)
        assert ended(nora)["state"] == "done"
        assert all(row["until"] is None for row in saved_rows(tmp_path) if row["plan"] and row.get("window") is None)
        allowance = client.app.state.planner.allowance
        allowance._clock = lambda: time.time() + 400 * 86400
        client.app.state.erasure.expire()
        again = Traveler(client, "nora")
        assert left(again)["plans_left"] == 4


def test_a_deleted_account_count_expires_thirty_days_after_deletion(boot, planning, chart, tmp_path):  # noqa: F811
    with boot() as client:
        nora = ready(Traveler(client, "nora"))
        press(nora)
        assert ended(nora)["state"] == "done"
        confirm(nora.browser, "/account/delete", words="delete my account")
        allowance = client.app.state.planner.allowance
        rows_after = [row for row in saved_rows(tmp_path) if row["plan"] and row.get("window") is None]
        assert rows_after and all(row["orphan"] is not None for row in rows_after)  # written at deletion, not at first cleanup
        until = rows_after[0]["orphan"] + allowance_mod.MONTH_S
        allowance._clock = lambda: until - 60
        client.app.state.erasure.expire()
        assert any(row["plan"] for row in saved_rows(tmp_path))
        allowance._clock = lambda: until + 60
        client.app.state.erasure.expire()
        assert not saved_rows(tmp_path)
        assert left(Traveler(client, "nora"))["plans_left"] == 5


def test_a_returned_active_account_keeps_the_count_without_a_new_expiry(boot, planning, chart, tmp_path):  # noqa: F811
    with boot() as client:
        nora = ready(Traveler(client, "nora"))
        press(nora)
        assert ended(nora)["state"] == "done"
        confirm(nora.browser, "/account/delete", words="delete my account")
        allowance = client.app.state.planner.allowance
        assert all(row["orphan"] is not None for row in saved_rows(tmp_path) if row["plan"] and row.get("window") is None)
        returned = Traveler(client, "nora")
        assert left(returned)["plans_left"] == 4
        allowance.take(returned.user_id, allowance_mod.CHANGE, "after-return")
        rows_after = [row for row in saved_rows(tmp_path) if row["change"]]
        assert rows_after and rows_after[0]["until"] is None and rows_after[0]["orphan"] is None and len(rows_after[0]["change"]) == 1
        allowance._clock = lambda: time.time() + 400 * 86400
        client.app.state.erasure.expire()
        assert left(Traveler(client, "nora"))["plans_left"] == 3


def test_deleting_an_account_keeps_the_count_for_every_way_to_sign_in(boot, planning, chart, tmp_path):  # noqa: F811
    with boot() as client:
        auth, workspace = client.app.state.cloud_auth, client.app.state.trip_workspace
        who = ready(Traveler(client, "lea"))
        press(who)
        assert ended(who)["left"] == 4
        other = Traveler(client, "mail")
        auth.link_identity(who.user_id, "dev_local", "local:mail", is_unused=lambda user_id: not workspace.list_trips(user_id))
        assert auth.get_user(other.user_id).user_id == who.user_id
        confirm(who.browser, "/account/delete", words="delete my account")
        again = Traveler(client, "mail")
        assert again.user_id != who.user_id
        assert left(again)["plans_left"] == 4


def test_a_live_returning_account_after_a_month_loses_its_old_count_at_cleanup(boot, planning, chart, tmp_path):  # noqa: F811
    with boot() as client:
        nora = ready(Traveler(client, "nora"))
        press(nora)
        assert ended(nora)["state"] == "done"
        confirm(nora.browser, "/account/delete", words="delete my account")
        allowance = client.app.state.planner.allowance
        returned = Traveler(client, "nora")
        assert left(returned)["plans_left"] == 4
        allowance._clock = lambda: time.time() + allowance_mod.MONTH_S + 60
        assert left(returned)["plans_left"] == 5  # over thirty days later, before the hourly cleanup even runs
        client.app.state.erasure.expire()  # the sign-in is live, but its old count is over thirty days old
        assert left(Traveler(client, "nora"))["plans_left"] == 5


def test_cleanup_keeps_a_use_counted_while_it_reads_the_row(boot, planning, chart, one_change, monkeypatch, tmp_path):  # noqa: F811
    with boot() as client:
        who = ready(Traveler(client, "lea"))
        press(who)
        assert ended(who)["left"] == 4
        confirm(who.browser, "/account/delete", words="delete my account")
        allowance = client.app.state.planner.allowance
        allowance.expire()
        who = ready(Traveler(client, "lea"))
        owner, = allowance._sign_ins(who.user_id)
        read = allowance._row
        assert read(owner)["orphan"] is not None
        paused, proceed = threading.Event(), threading.Event()

        def during(owner_id):
            row = read(owner_id)
            if owner_id == owner and threading.current_thread() is sweep:
                paused.set()
                assert proceed.wait(30)
            return row

        monkeypatch.setattr(allowance, "_row", during)
        sweep = threading.Thread(target=allowance.expire)
        sweep.start()
        # The store serialises cleanup and the browser's write on one lock, so adopt waits until cleanup lets go;
        # release the paused read shortly so neither side deadlocks and the timeout assertion in ``during`` stays honest.
        release = threading.Timer(0.2, proceed.set)
        try:
            assert paused.wait(30)
            release.start()
            assert adopt(who).status_code == 200
            before = left(who)["changes_left"]
        finally:
            release.cancel()
            proceed.set()
            sweep.join(30)
        after = left(who)["changes_left"]
        assert before == after == 3
        assert [adopt(who).status_code for _ in range(5)] == [200, 200, 200, 409, 409]
