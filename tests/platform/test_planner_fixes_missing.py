"""A missing day is asked once, then saved without taking a use."""
from __future__ import annotations

from plan_fakes import chart, planning  # noqa: F401
from test_planner import Traveler, ended, press, ready, stops, trip, boot  # noqa: F401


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


def test_a_day_whose_saved_stops_are_invalid_is_unplanned_and_keeps_the_use(boot, planning, chart):  # noqa: F811
    def invalid(body):
        plan = planning.plan_of(body)
        for stop in plan["days"][1]["stops"]:
            stop["end"] = stop["start"]
        return plan

    planning.plans = [invalid] * 8
    with boot() as client:
        who = ready(Traveler(client, "lea"))
        press(who)
        result = ended(who)
        assert result["state"] == "done" and result["left"] == 1
        assert sorted({stop["date"] for stop in stops(trip(who))}) == ["2030-05-01"]
        assert any("not planned yet" in check["question"] for check in trip(who)["pending_checks"])
