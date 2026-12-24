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
        calls, usd, worked = rows(tmp_path / "site", "plans.sqlite", "SELECT calls, usd, worked_s FROM runs")[0]
        daily = rows(tmp_path / "site", "spend.sqlite", "SELECT amount FROM totals WHERE key LIKE 'site:cost:%'")[0][0]
        assert usd >= 0.17 and daily >= 0.17 and worked >= 55
