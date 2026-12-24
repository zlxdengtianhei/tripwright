"""A missing day is asked once, then saved without taking a use."""
from __future__ import annotations

from plan_fakes import chart, planning  # noqa: F401
from test_planner import Traveler, ended, press, ready, trip, boot  # noqa: F401


def test_a_missing_day_is_asked_once_then_saved_without_taking_a_use(boot, planning, chart):  # noqa: F811
    def partial(body):
        plan = planning.plan_of(body)
        plan["days"].pop()
        return plan

    planning.plans = [partial] * 10
    with boot() as client:
        who = ready(Traveler(client, "lea"))
        press(who)
        result = ended(who)
        assert result["state"] == "done" and result["left"] == 1
        assert [sum(len(t["blocks"]) for p in d["plans"] for t in p["tracks"]) for d in trip(who)["plan"]["days"]] == [2, 0]
        assert any("planned" in check["question"] or "排" in check["question"] for check in trip(who)["pending_checks"])
