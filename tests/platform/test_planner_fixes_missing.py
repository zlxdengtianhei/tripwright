"""A day that would be saved empty is listed and keeps the use; a rest day counts as planned."""
from __future__ import annotations

import pytest
from plan_fakes import chart, planning  # noqa: F401
from test_planner import Traveler, ended, press, ready, stops, trip, boot  # noqa: F401


def partial_day(fake):
    def plan(body):
        answer = fake.plan_of(body)
        answer["days"].pop()
        return answer
    return plan


def test_a_missing_day_is_saved_listed_and_keeps_the_use_without_another_question(boot, planning, chart):  # noqa: F811
    planning.plans = [partial_day(planning)] * 10
    with boot() as client:
        who = ready(Traveler(client, "lea"))
        press(who)
        result = ended(who)
        assert result["state"] == "done" and result["left"] == 1
        assert [sum(len(t["blocks"]) for p in d["plans"] for t in p["tracks"]) for d in trip(who)["plan"]["days"]] == [2, 0]
        assert any("planned" in check["question"] or "排" in check["question"] for check in trip(who)["pending_checks"])
        assert planning.asked == ["requests", "plan", "check", "fix", "fix"]


@pytest.mark.parametrize("wish", ["2030-05-02 午饭后休息一小时，下午去博物馆", "2030-05-02 不要留空", "2030-05-02 整天留空"])
def test_a_missing_day_is_missing_whatever_the_traveler_called_it(boot, planning, chart, wish):  # noqa: F811
    planning.plans = [partial_day(planning)] * 10
    with boot() as client:
        who = ready(Traveler(client, "lea"), requirements=[wish])
        press(who)
        result = ended(who)
        assert result["state"] == "done" and result["left"] == 1
        questions = [check["question"] for check in trip(who)["pending_checks"]]
        assert any("5 月 2 日" in q or "2 May" in q for q in questions), questions


def test_a_day_with_one_rest_stop_is_planned_and_takes_the_use(boot, planning, chart):  # noqa: F811
    def rest_day(body):
        plan = planning.plan_of(body)
        plan["days"] = [plan["days"][0], {"date": "2030-05-02", "title": "Rest", "stops": [
            {"start": "09:00", "end": "18:00", "kind": "rest", "text": "Keep this day free"}]}]
        return plan

    planning.plans = [rest_day] * 10
    with boot() as client:
        who = ready(Traveler(client, "lea"), requirements=["2030-05-02 整天留空"])
        press(who)
        result = ended(who)
        assert result["state"] == "done" and result["left"] == 0
        assert not any("5 月 2 日" in check["question"] or "2 May" in check["question"] for check in trip(who)["pending_checks"])


def test_a_missing_day_after_a_failed_fix_is_still_saved_with_its_draft(boot, planning, chart):  # noqa: F811
    planning.busy = [0] * 5 + [500, 500]
    planning.plans = [partial_day(planning)] * 10
    with boot() as client:
        who = ready(Traveler(client, "lea"))
        press(who)
        result = ended(who)
        assert result["state"] == "done" and result["left"] == 1
        assert sorted({stop["date"] for stop in stops(trip(who))}) == ["2030-05-01"]
        assert any("not planned yet" in check["question"] for check in trip(who)["pending_checks"])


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
