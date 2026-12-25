"""A restart counts the unanswered question and its time."""
from __future__ import annotations

import asyncio
import time
from types import SimpleNamespace

from plan_fakes import chart, planning  # noqa: F401
from test_guides import until
from test_planner import Traveler, ended, press, ready, rows, boot  # noqa: F401

from tripwright.platform.model_router import ModelRouter
from tripwright.platform.planner import worker


def test_a_restart_counts_the_unanswered_call_and_its_time(boot, planning, chart, tmp_path, monkeypatch):  # noqa: F811
    complete = ModelRouter.complete
    elapsed, once = 0, True

    async def interrupted(self, *args, **kwargs):
        nonlocal elapsed, once
        if once:
            once = False
            await complete(self, *args, **kwargs)
            elapsed = 55
            raise asyncio.CancelledError
        return await complete(self, *args, **kwargs)

    monkeypatch.setenv("TRIPWRIGHT_MODEL_DAILY_USD", "5")
    monkeypatch.setenv("TRIPWRIGHT_MODEL_DAILY_USD_ACCOUNT", "5")
    with monkeypatch.context() as patch:
        patch.setattr(ModelRouter, "complete", interrupted)
        patch.setattr(worker, "time", SimpleNamespace(time=time.time, monotonic=lambda: time.monotonic() + elapsed))
        patch.setattr(worker, "LOOK_EVERY_S", 10.0)  # the machine stops, it does not pick the same run up again at once
        planning.tokens = (300, 150)
        with boot() as client:
            who = ready(Traveler(client, "lea"))
            press(who)
            until(lambda: elapsed >= 55)
        with boot() as client:
            who = Traveler(client, "lea")
            assert ended(who)["state"] == "done"
        calls, usd = rows(tmp_path / "site", "spend.sqlite", "SELECT count(*), coalesce(sum(amount), 0) FROM receipts WHERE run <> ''")[0]
        daily = rows(tmp_path / "site", "spend.sqlite", "SELECT amount FROM totals WHERE key LIKE 'site:cost:%'")[0][0]
        assert calls == 4 and usd > 0.006 and daily >= usd - 1e-9


def test_the_deadline_is_stored_once_and_an_outage_past_it_ends_without_a_use(boot, planning, chart, monkeypatch):  # noqa: F811
    clock = {"now": time.time()}
    monkeypatch.setattr(worker, "time", SimpleNamespace(time=lambda: clock["now"]))
    planning.holding = True
    with boot() as client:
        who = ready(Traveler(client, "lea"))
        press(who)
        until(lambda: planning.held, seconds=4)
        run = client.app.state.planner.runs.open_runs()[0]
        assert run.deadline > clock["now"] and run.deadline <= clock["now"] + 301
        clock["now"] += 301
    planning.holding = False
    with boot() as client:
        who = Traveler(client, "lea")
        result = ended(who)
        assert (result["state"], result["error"], result["left"]) == ("failed", "took_too_long", 1)
    assert planning.asked == []


def test_a_retry_wait_never_passes_the_deadline(boot, planning, chart, monkeypatch):  # noqa: F811
    monkeypatch.setattr(worker, "WORK_S", 0.5)
    monkeypatch.setattr(worker, "PAUSE_S", 10.0)
    planning.busy = [429, 0]
    start = time.monotonic()
    with boot() as client:
        who = ready(Traveler(client, "lea"))
        press(who)
        result = ended(who)
    assert result["error"] == "took_too_long" and len(planning.asked) == 1
    assert time.monotonic() - start < 3


def test_a_500_counts_as_a_question_but_429_and_503_are_refunded(boot, planning, chart, tmp_path):  # noqa: F811
    planning.busy = [500, 429, 0]
    with boot() as client:
        who = ready(Traveler(client, "lea"))
        press(who)
        assert ended(who)["state"] == "done"
        receipts = rows(tmp_path / "site", "spend.sqlite", "SELECT count(*) FROM receipts WHERE run <> ''")[0][0]
        assert receipts == 4  # 500 plus the successful request, plan and check; 429 deleted its receipt


def test_two_google_error_answers_count_but_charge_nothing_and_stop_with_model_unavailable(boot, planning, chart, tmp_path):  # noqa: F811
    planning.busy = [500, 500, 0]
    with boot() as client:
        who = ready(Traveler(client, "lea"))
        press(who)
        result = ended(who)
        assert (result["state"], result["error"], result["left"]) == ("failed", "model_unavailable", 1)
        assert len(planning.asked) == 2
        calls, usd = rows(tmp_path / "site", "spend.sqlite", "SELECT count(*), coalesce(sum(amount),0) FROM receipts WHERE run <> ''")[0]
        assert calls == 2 and usd == 0
        assert rows(tmp_path / "site", "spend.sqlite", "SELECT coalesce(sum(amount),0) FROM totals WHERE key LIKE 'site:cost:%'")[0][0] == 0
