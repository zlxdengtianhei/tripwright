"""Count expiry for live, deleted and returned accounts."""
from __future__ import annotations

import json
import time

from plan_fakes import chart, planning  # noqa: F401
from test_erasure import press as confirm
from test_planner import Traveler, ended, left, press, ready, rows, boot  # noqa: F401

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
        assert left(again)["plans_left"] == 0


def test_a_deleted_account_count_expires_thirty_days_after_deletion(boot, planning, chart, tmp_path):  # noqa: F811
    with boot() as client:
        nora = ready(Traveler(client, "nora"))
        press(nora)
        assert ended(nora)["state"] == "done"
        confirm(nora.browser, "/account/delete", words="delete my account")
        allowance = client.app.state.planner.allowance
        client.app.state.erasure.expire()  # cleanup records that this sign-in has no live owner
        rows_after = [row for row in saved_rows(tmp_path) if row["plan"] and row.get("window") is None]
        assert rows_after and all(row["orphan"] is not None for row in rows_after)
        until = rows_after[0]["orphan"] + allowance_mod.MONTH_S
        allowance._clock = lambda: until - 60
        client.app.state.erasure.expire()
        assert any(row["plan"] for row in saved_rows(tmp_path))
        allowance._clock = lambda: until + 60
        client.app.state.erasure.expire()
        assert not saved_rows(tmp_path)
        assert left(Traveler(client, "nora"))["plans_left"] == 1


def test_a_returned_active_account_keeps_the_count_without_a_new_expiry(boot, planning, chart, tmp_path):  # noqa: F811
    with boot() as client:
        nora = ready(Traveler(client, "nora"))
        press(nora)
        assert ended(nora)["state"] == "done"
        confirm(nora.browser, "/account/delete", words="delete my account")
        returned = Traveler(client, "nora")
        assert left(returned)["plans_left"] == 0
        allowance = client.app.state.planner.allowance
        allowance.take(returned.user_id, allowance_mod.CHANGE, "after-return")
        rows_after = [row for row in saved_rows(tmp_path) if row["change"]]
        assert rows_after and rows_after[0]["until"] is None and rows_after[0]["orphan"] is None and len(rows_after[0]["change"]) == 1
        allowance._clock = lambda: time.time() + 400 * 86400
        client.app.state.erasure.expire()
        assert left(Traveler(client, "nora"))["plans_left"] == 0
