"""The site plans a whole trip in the background: once per press, on from where it was after a restart, around what is there.

Everything goes in through HTTP. The model follows a simple rule and the map is made up; the engine, the databases, the
steps, the restarts and the counting are real.
"""
from __future__ import annotations

import json
import sqlite3
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import pytest
from guide_pictures import zipped
from plan_fakes import PlanningGemini, chart, planning, stop  # noqa: F401  (chart and planning are fixtures)
from starlette.testclient import TestClient
from test_guides import send, settled, until
from test_trip_space import ORIGIN, Traveler, boot, plan_of  # noqa: F401  (boot is a fixture)

from tripwright.platform import allowance
from tripwright.platform.model_router import BudgetExceededError, ModelRouter
from tripwright.platform.planner import worker

ADDRESS = "/api/v1/trips/{}/plan"
NOTHING = {"uploads": [], "requests": [], "trip": {"days": [{"date": "2030-05-02"}]}}
MILL = "* The old mill / Example Bay / sight\nShut on Mondays"


def press(who: Traveler, trip: str = "sea", **more):
    return who.browser.post(ADDRESS.format(trip), **more)


def status(who: Traveler, trip: str = "sea") -> dict:
    answer = who.browser.get(ADDRESS.format(trip))
    assert answer.status_code == 200, answer.text
    return answer.json()


def left(who: Traveler) -> dict:
    return who.browser.get("/api/v1/account/allowance").json()


def ended(who: Traveler, trip: str = "sea") -> dict:
    """How far it is once nothing is under way any more."""
    runs = who.browser.app.state.planner.runs
    ledger = who.browser.app.state.trip_workspace.index.get(who.user_id, trip).ledger_key
    until(lambda: (run := runs.last(ledger)) and not run.is_open)
    return status(who, trip)


def trip(who: Traveler, name: str = "sea") -> dict:
    return who.browser.get(f"/api/v1/trips/{name}").json()


def stops(detail: dict) -> list[dict]:
    return [{**block, "date": day["date"]} for day in detail["plan"]["days"] for track in day["plans"][0]["tracks"] for block in track["blocks"]]


def rows(directory: Path, name: str, sql: str) -> list[tuple]:
    db = sqlite3.connect(f"{(directory / name).as_uri()}?mode=ro", uri=True)
    try:
        return db.execute(sql).fetchall()
    finally:
        db.close()


def adopt(who: Traveler, name: str = "sea"):
    """One change from a sentence, accepted. The model of ``one_change`` answers it."""
    drafted = who.browser.post(f"/api/v1/trips/{name}/changes", json={"sentence": "Add a swim"})
    if drafted.status_code != 200:
        return drafted
    return who.browser.post(f"/api/v1/trips/{name}/changes", json={"decision": "adopt", "draft": drafted.json()["draft"]["id"]})


def ready(who: Traveler, name: str = "sea", **more) -> Traveler:
    who.make(name, **{"requirements": ["Something by the water"], **more})
    return who


# --- one press ------------------------------------------------------------------------------------------------------------


def test_one_press_plans_every_day_with_its_source_and_its_place_on_the_map(boot, planning, chart):  # noqa: F811
    with boot() as client:
        nora = Traveler(client, "nora")
        before = nora.make("sea", requirements=["Something by the water"])["version"]
        send(nora, zipped({"a.png": planning.draw(MILL)}), "guide.zip")
        settled(nora)
        begun = press(nora)
        assert begun.status_code == 202 and begun.json()["state"] in ("waiting", "working"), begun.text
        assert ended(nora) | {"started": None} == {"state": "done", "step": None, "started": None, "error": None, "detail": None, "left": 4}
        now = trip(nora)
        assert now["version"] > before and [day["title"] for day in now["plan"]["days"]] == ["Day 1", "Day 2"]
        mill = stops(now)[0]
        find = nora.browser.app.state.guides.lookup(nora.user_id, "sea")[0]
        assert (mill["start"], mill["evidence_ids"], mill["note"]) == ("10:00", [find["id"]], "It was asked for") and "guide.zip" in mill["source"]
        places = {place["id"]: place for place in now["plan"]["places"]}
        assert places[mill["place"]]["name"] == "The old mill" and places[mill["place"]]["coords"]
        shown = nora.browser.get("/api/v1/trips/sea/guides").json()["pages"][0]["finds"][0]["stops"]
        assert [one["date"] for one in shown] == ["2030-05-01"]
        assert any("opening hours" in check["question"] for check in now["pending_checks"])
        assert [use["block_ids"] for use in now["usages"] ] == [[mill["id"], stops(now)[2]["id"]]]
        assert planning.asked == ["requests", "plan", "check"] and left(nora) == {"plans_left": 4, "changes_left": 4, "total_left": 4, "total": 5, "used_plans": 1, "used_changes": 0, "unlimited": False}


def test_a_trip_can_be_made_and_planned_in_one_go(boot, planning, chart, monkeypatch):  # noqa: F811
    monkeypatch.setenv("TRIPWRIGHT_FREE_TOTAL", "1")
    with boot() as client:
        nora = Traveler(client, "nora")
        made = nora.make("sea", plan=True)
        assert made["planning"]["state"] in ("waiting", "working") and made["plan"]["days"]
        assert ended(nora)["state"] == "done" and len(stops(trip(nora))) == 4
        second = nora.make("lake", plan=True)["planning"]  # the trip is there all the same
        assert (second["state"], second["error"], second["left"]) == ("idle", "no_plans_left", 0) and "edit them yourself" in second["detail"]
        assert "planning" not in nora.make("city")
        form = nora.browser.post("/trips/new", data={"title": "Hills", "start": "2030-05-01", "end": "2030-05-02", "plan": "true"}, follow_redirects=False)
        assert form.status_code == 303 and form.headers["location"].startswith("/trips/hills")


def test_ten_presses_in_two_browsers_are_one_plan_and_one_use(boot, planning, chart, tmp_path, monkeypatch):  # noqa: F811
    monkeypatch.setenv("TRIPWRIGHT_FREE_TOTAL", "1")
    with boot() as client:
        nora = ready(Traveler(client, "nora"))
        phone = Traveler(client, "nora")
        planning.holding = True
        with ThreadPoolExecutor(10) as pool:
            answers = list(pool.map(lambda number: press((nora, phone)[number % 2]), range(10)))
        assert [answer.status_code for answer in answers] == [202] * 10 and len({answer.json()["started"] for answer in answers}) == 1
        planning.holding = False
        assert ended(nora)["state"] == "done" and planning.asked == ["requests", "plan", "check"]
        assert left(nora)["plans_left"] == 0
        assert len(rows(tmp_path / "site", "plans.sqlite", "SELECT id FROM runs")) == 1
        again = press(nora)
        assert (again.status_code, again.json()["error"]) == (409, "no_plans_left") and len(planning.asked) == 3


def test_two_trips_are_planned_at_a_time_and_the_third_waits(boot, planning, chart):  # noqa: F811
    with boot() as client:
        people = [ready(Traveler(client, name)) for name in ("nora", "omar", "gus")]
        planning.holding = True
        assert all(press(who).status_code == 202 for who in people)
        until(lambda: planning.held == 2)
        assert [status(who)["state"] for who in people] == ["working", "working", "waiting"]
        assert status(people[0])["step"] == "requests" and status(people[2])["step"] is None
        planning.holding = False
        assert [ended(who)["state"] for who in people] == ["done"] * 3


def test_the_guides_somebody_just_sent_are_read_before_the_plan_begins(boot, planning, chart):  # noqa: F811
    with boot() as client:
        nora = ready(Traveler(client, "nora"))
        planning.hold.clear()
        send(nora, planning.draw(MILL))
        press(nora)
        time.sleep(0.3)
        assert status(nora)["state"] == "waiting" and planning.asked == []
        planning.hold.set()
        assert ended(nora)["state"] == "done" and planning.seen[1]["uploads"][0]["name"] == "The old mill"


# --- a restart, a stop, a limit -------------------------------------------------------------------------------------------


@pytest.mark.parametrize("during", ["requests", "plan", "check"])
def test_a_restart_goes_on_with_the_step_that_was_not_finished(boot, planning, chart, during):  # noqa: F811
    before = ["requests", "plan", "check"][:["requests", "plan", "check"].index(during)]
    with boot() as client:
        nora = ready(Traveler(client, "nora"))
        planning.hold_at = during
        press(nora)
        until(lambda: planning.held)
        assert planning.asked == before
    planning.hold_at = None
    with boot() as client:
        nora = Traveler(client, "nora")
        assert ended(nora)["state"] == "done" and planning.asked == ["requests", "plan", "check"]
        assert left(nora)["plans_left"] == 4 and len(stops(trip(nora))) == 4


def test_a_server_that_stops_right_after_saving_neither_saves_nor_counts_twice(boot, planning, chart, monkeypatch):  # noqa: F811
    def broken(*_):
        raise OSError("no power")

    with boot() as client:
        nora = ready(Traveler(client, "nora"))
        runs = client.app.state.planner.runs
        with monkeypatch.context() as patch:
            patch.setattr(runs, "end", broken)  # the power goes before this is written
            press(nora)
            until(lambda: len(stops(trip(nora))) == 4)
            version = trip(nora)["version"]
        # Neither the failure to write it down nor a press on Stop says that there is no plan.
        assert nora.browser.post("/api/v1/trips/sea/plan/stop").json()["state"] == "done"
    with boot() as client:
        nora = Traveler(client, "nora")
        assert ended(nora)["state"] == "done" and trip(nora)["version"] == version and left(nora)["plans_left"] == 4


def test_a_plan_that_is_stopped_is_not_counted_and_can_be_asked_for_again(boot, planning, chart, monkeypatch):  # noqa: F811
    monkeypatch.setenv("TRIPWRIGHT_FREE_TOTAL", "1")
    with boot() as client:
        nora = ready(Traveler(client, "nora"))
        assert (status(nora)["state"], nora.browser.post("/api/v1/trips/sea/plan/stop").json()["state"]) == ("idle", "idle")
        planning.hold_at = "plan"
        press(nora)
        until(lambda: planning.held)
        halted = nora.browser.post("/api/v1/trips/sea/plan/stop").json()
        assert (halted["state"], halted["left"]) == ("stopped", 1)
        until(lambda: not planning.held)  # the question that was out is broken off
        planning.hold_at = None
        assert stops(trip(nora)) == [] and status(nora)["state"] == "stopped"
        press(nora)
        assert ended(nora)["state"] == "done"


@pytest.mark.parametrize("limit, code", [("questions", "too_large"), ("dollars", "too_large"), ("minutes", "took_too_long")])
def test_a_plan_that_reaches_a_limit_is_given_up_and_not_counted(boot, planning, chart, monkeypatch, limit, code):  # noqa: F811
    monkeypatch.setenv("TRIPWRIGHT_MODEL_DAILY_USD", "50")
    monkeypatch.setenv("TRIPWRIGHT_FREE_TOTAL", "1")
    if limit == "questions":
        planning.lost = 99
        monkeypatch.setattr(worker, "DOLLARS", 99.0)
    elif limit == "dollars":
        planning.tokens = (150_000, 20_000)  # 37 cents
    else:
        planning.holding = True
        monkeypatch.setattr(worker, "WORK_S", 0.3)
    with boot() as client:
        nora = ready(Traveler(client, "nora"))
        press(nora)
        given_up = ended(nora)
        assert (given_up["state"], given_up["error"], given_up["left"]) == ("failed", code, 1) and "not count" in given_up["detail"]
        assert len(planning.asked) == {"questions": 12, "dollars": 1, "minutes": 0}[limit]
        assert stops(trip(nora)) == []


def test_a_busy_model_is_waited_for_and_a_lost_or_unreadable_answer_is_asked_for_again(boot, planning, chart, tmp_path):  # noqa: F811
    planning.busy = [429, 503]
    planning.plans = ["no JSON"]
    with boot() as client:
        nora = ready(Traveler(client, "nora"))
        planning.lost = 1
        press(nora)
        assert ended(nora)["state"] == "done"
        assert planning.asked == ["requests"] * 4 + ["plan", "plan", "check"]
    calls, usd = rows(tmp_path / "site", "spend.sqlite", "SELECT count(*), coalesce(sum(amount), 0) FROM receipts WHERE run <> ''")[0]
    assert calls == 5 and usd > 4 * 0.0157  # the two that were turned away count nothing; the lost one may have cost


def test_one_free_plan_cannot_be_used_for_two_trips_at_the_same_moment(boot, planning, chart, monkeypatch):  # noqa: F811
    monkeypatch.setenv("TRIPWRIGHT_FREE_TOTAL", "1")
    with boot() as client:
        nora = ready(ready(Traveler(client, "nora")), "lake")
        planning.holding = True
        with ThreadPoolExecutor(2) as pool:
            answers = list(pool.map(lambda name: press(nora, name), ("sea", "lake")))
        assert sorted(answer.status_code for answer in answers) == [202, 409]
        second = next(answer for answer in answers if answer.status_code == 409).json()
        assert second["error"] == "already_planning" and "Another of your trips" in second["detail"]
        planning.holding = False


def test_somebody_who_spent_their_part_of_the_day_is_told_so(boot, planning, chart, monkeypatch):  # noqa: F811
    async def spent(*_, **__):
        raise BudgetExceededError(kind="user_daily_cost", user_id="", limit=1, current=1, unit="USD")

    with boot() as client:
        nora = ready(Traveler(client, "nora"))
        monkeypatch.setattr(ModelRouter, "complete", spent)
        press(nora)
        assert (ended(nora)["error"], "your share for today" in status(nora)["detail"], left(nora)["plans_left"]) == ("your_day_spent", True, 5)


def test_when_the_money_of_the_day_is_spent_nothing_is_planned_or_counted(boot, planning, chart, monkeypatch):  # noqa: F811
    monkeypatch.setenv("TRIPWRIGHT_MODEL_DAILY_USD", "0.01")
    with boot() as client:
        nora = ready(Traveler(client, "nora"))
        press(nora)
        assert (ended(nora)["error"], left(nora)["plans_left"], planning.asked) == ("budget_spent", 5, [])


# --- what it does with the trip -------------------------------------------------------------------------------------------


def test_what_the_traveler_put_there_stays_and_the_plan_goes_around_it(boot, planning, chart):  # noqa: F811
    with boot() as client:
        nora = Traveler(client, "nora")
        plan = plan_of("sea", "Sea", day="2030-05-01", text="Breakfast with Mia")
        plan["bookings"] = [{"id": "k1", "date": "2030-05-01", "kind": "ticket", "what": "Boat tour", "subject": ["p1"], "status": "bought"}]
        plan["days"][0]["plans"][0]["tracks"][0]["blocks"] += [
            {"id": "b2", "start": "12:45", "end": "14:00", "kind": "visit", "text": "Boat tour", "booking": "k1", "certainty": "fixed"}]
        nora.save(nora.call("turn", {"text": "To the sea"}), plan)
        mine = stops(trip(nora))
        press(nora)
        assert ended(nora)["state"] == "done"
        after = stops(trip(nora))
        assert [one for one in after if one["id"] in ("b1", "b2")] == mine
        assert [(one["start"], one["end"]) for one in after] == [("10:00", "11:00"), ("11:00", "12:00"), ("12:30", "12:45"), ("12:45", "14:00")]
        assert [one["text"] for one in planning.seen[0]["kept"]] == ["Breakfast with Mia", "Boat tour"] and planning.seen[0]["kept"][1]["fixed"]


def test_a_stop_added_while_the_plan_is_made_is_kept_too(boot, planning, chart):  # noqa: F811
    with boot() as client:
        nora = ready(Traveler(client, "nora"))
        planning.hold_at = "check"
        press(nora)
        until(lambda: planning.held)
        added = nora.browser.post("/api/v1/trips/sea/ai-edit", json={"day_date": "2030-05-01", "add_block_text": "Tea with Mia", "block_start": "12:30"})
        assert added.status_code == 200, added.text
        planning.hold_at = None
        assert ended(nora)["state"] == "done"
        assert [one["text"] for one in stops(trip(nora)) if one["date"] == "2030-05-01"] == ["See Pier 1", "Tea with Mia"]
        assert any("Kitchen 1" in check["question"] for check in trip(nora)["pending_checks"])


def test_a_flight_that_would_be_missed_goes_back_and_what_stays_wrong_is_listed_for_the_traveler(boot, planning, chart):  # noqa: F811
    chart.known["Airport"] = (50.2, 10.0)  # 22 km away: about 100 minutes
    planning.needs = {**planning.needs, "tickets": [{"date": "2030-05-02", "time": "18:00", "until": "", "what": "Flight home", "place": "Airport",
                                                     "city": "Example Bay", "mode": "flight", "ready_minutes": 120}]}

    def with_flight(walk_ends: str) -> dict:
        return {"days": [{"date": "2030-05-01", "title": "One", "stops": [stop("10:00", "11:00", "Pier 1")]},
                         {"date": "2030-05-02", "title": "Two", "stops": [stop("13:00", walk_ends, "Pier 2"), stop("16:00", "18:00", "Airport", kind="booked")]}],
                "unchecked": []}

    planning.plans = [with_flight("15:30"), with_flight("14:00")]
    with boot() as client:
        nora, omar = ready(Traveler(client, "nora")), ready(Traveler(client, "omar"))
        press(nora)
        assert ended(nora)["state"] == "done"
        fix = planning.seen[-1]
        assert len(fix["problems"]) == 1 and "to be at Airport by 16:00, Pier 2 has to end by 14:1" in fix["problems"][0]
        flight = stops(trip(nora))[-1]
        assert (flight["kind"], flight["certainty"], stops(trip(nora))[-2]["end"]) == ("travel", "fixed", "14:00")
        assert [check["question"] for check in trip(nora)["pending_checks"]] == [
            "Thu 2 May 18:00, “Flight home”: you did not say when it arrives, so the time in the plan is a guess."]
        planning.plans = [with_flight("15:30")] * 3  # it never listens
        press(omar)
        assert ended(omar)["state"] == "done" and planning.asked[-5:] == ["requests", "plan", "check", "fix", "fix"]
        assert any("Airport" in check["question"] and "16:00" in check["question"] for check in trip(omar)["pending_checks"])


def test_what_the_program_and_the_second_reader_find_goes_back_to_be_fixed(boot, planning, chart):  # noqa: F811
    chart.nowhere = {"Atlantis"}
    planning.problems = ["2030-05-01 Pier: closed on Wednesdays"]
    planning.plans = [{"days": [{"date": "2030-05-01", "title": "One", "stops": [
        stop("10:00", "12:00", "Atlantis"), stop("11:00", "13:00", "Pier", sources=["nothing.1"]), stop("13:00", "14:00", "Kitchen", kind="meal"),
        stop("19:00", "20:00", "Kitchen", kind="meal"), stop("25:00", "26:00", "Bar"), stop("20:00", "21:00", kind="meal")]}], "unchecked": []}]
    with boot() as client:
        nora = ready(Traveler(client, "nora"))
        press(nora)
        assert ended(nora)["state"] == "done"
        told = "\n".join(planning.seen[-1]["problems"])
        assert planning.asked == ["requests", "plan", "check", "fix"]
        for part in ("2030-05-02: this day is missing", "Atlantis: the map does not know", "Pier: starts before Atlantis ends", "source nothing.1 does not exist",
                     "Kitchen: the same place to eat", "Bar: needs a start", "20:00 meal: name the restaurant", "closed on Wednesdays"):
            assert part in told, (part, told)
        assert planning.seen[-1]["plan"]["days"][0]["stops"][0]["place"] == "Atlantis" and planning.seen[2]["plan"]["days"]


def test_a_source_in_another_language_counts_when_the_map_says_it_is_the_same_place(boot, planning, chart):  # noqa: F811
    chart.known |= {"The old mill": (50.01, 10.01), "Alte Mühle": (50.0101, 10.01), "Pier": (50.02, 10.02)}
    with boot() as client:
        nora = ready(Traveler(client, "nora"))
        send(nora, planning.draw(MILL))
        settled(nora)
        find = client.app.state.guides.lookup(nora.user_id, "sea")[0]["id"]
        planning.plans = [{"days": [{"date": day, "title": day, "stops": [stop("10:00", "11:00", place, sources=[find])]}
                                    for day, place in (("2030-05-01", "Alte Mühle"), ("2030-05-02", "Pier"))], "unchecked": []}] * 3
        press(nora)
        assert ended(nora)["state"] == "done"
        assert planning.seen[-1]["problems"] == [f"2030-05-02 Pier: source {find} is about The old mill, not about this stop"]
        assert [one.get("evidence_ids") or [] for one in stops(trip(nora))] == [[find], []]


def test_the_hotel_is_no_place_and_a_restaurant_the_map_does_not_know_is_named(boot, planning, chart):  # noqa: F811
    chart.nowhere = {"Sunshine"}
    planning.plans = [{"days": [{"date": "2030-05-01", "title": "One", "stops": [
        stop("10:00", "10:30", "Sunshine", kind="travel"), stop("10:30", "12:00", "Sunshine", kind="meal"),
        stop("14:00", "15:00", "Example Bay hotel", kind="rest", text="A nap")]}, PlanningGemini.plan_of(NOTHING)["days"][0]], "unchecked": []}] * 3
    with boot() as client:
        nora = ready(Traveler(client, "nora"))
        press(nora)
        assert ended(nora)["state"] == "done"
        assert any("Sunshine" in check["question"] and "map" in check["question"] for check in trip(nora)["pending_checks"])
        assert not any("hotel" in place["name"] for place in trip(nora)["plan"]["places"]) and "A nap" in [one["text"] for one in stops(trip(nora))]


def test_a_plan_the_trip_does_not_take_goes_back_with_the_reason(boot, planning, chart):  # noqa: F811
    with boot() as client:
        nora = ready(Traveler(client, "nora"), requirements=["We must go bouldering once"])
        climb = {"days": [{"date": "2030-05-01", "title": "One", "stops": [stop("10:00", "12:00", "The Block", text="An hour of bouldering", requests=["r1"])]},
                          {"date": "2030-05-02", "title": "Two", "stops": [stop("10:00", "12:00", "Pier 2")]}], "unchecked": []}
        planning.plans = [planning.plan_of, climb]
        press(nora)
        assert ended(nora)["state"] == "done"
        assert any("must not be broken" in problem and "bouldering" in problem for problem in planning.seen[-1]["problems"])
        assert [place["kind"] for place in trip(nora)["plan"]["places"] if place["name"] == "The Block"] == ["climbing"]


def test_a_request_the_trip_never_meets_ends_the_run_without_a_plan(boot, planning, chart):  # noqa: F811
    with boot() as client:
        nora = ready(Traveler(client, "nora"), requirements=["We must go bouldering once"])
        press(nora)
        assert (ended(nora)["error"], left(nora)["plans_left"], stops(trip(nora))) == ("refused", 5, [])


def test_a_plan_can_be_taken_back_and_the_use_stays_counted(boot, planning, chart):  # noqa: F811
    with boot() as client:
        nora = ready(Traveler(client, "nora"))
        press(nora)
        ended(nora)
        back = nora.browser.post("/api/v1/trips/sea/changes", json={"decision": "undo", "version": trip(nora)["version"]})
        assert back.status_code == 200 and stops(back.json()["trip"]) == [] and left(nora)["plans_left"] == 4
        assert back.json()["trip"]["pending_checks"] == []  # they were about the plan that is gone


def test_what_looks_like_a_password_stays_here_and_is_named(boot, planning, chart):  # noqa: F811
    with boot() as client:
        nora = ready(Traveler(client, "nora"), requirements=["Something by the water", "Door code: 4711"])
        press(nora)
        assert ended(nora)["state"] == "done"
        assert "4711" not in json.dumps(planning.seen) and nora.user_id not in json.dumps(planning.seen)
        assert any("4711" in check["question"] for check in trip(nora)["pending_checks"])


# --- places ---------------------------------------------------------------------------------------------------------------


def test_places_are_looked_up_once_as_soon_as_a_guide_is_read(boot, planning, chart, tmp_path):  # noqa: F811
    with boot() as client:
        nora, omar = Traveler(client, "nora"), Traveler(client, "omar")
        for who in (nora, omar):
            who.make("sea")
            send(who, planning.draw(MILL + "\n* A tip / Example Bay / tip\n* Flat of Ann, door code 4711 / Example Bay / stay"))
            settled(who)
            until(lambda: not client.app.state.planner.places.waiting([("The old mill", "Example Bay")]))
        assert [asked for asked in chart.asked if "mill" in asked.casefold() or asked.casefold() == "example bay"].count("the old mill, example bay") == 1
        assert not any("tip" in asked or "4711" in asked for asked in chart.asked)
    kept = rows(tmp_path / "site", "places.sqlite", "SELECT name, city, state FROM places")
    assert ("the old mill", "example bay", "found") in kept and ("", "example bay", "found") in kept


def test_a_map_that_does_not_answer_or_know_a_place_does_not_stop_a_plan(boot, planning, chart, monkeypatch):  # noqa: F811
    monkeypatch.setattr(worker, "PLACES_S", 0.1)
    monkeypatch.setattr(worker, "NEW_PLACES_S", 0.1)
    with boot() as client:
        nora = ready(Traveler(client, "nora"))
        chart.down = True
        press(nora)
        assert ended(nora)["state"] == "done"
        assert any("Not found on the map" in check["question"] and "Kitchen 1" in check["question"] for check in trip(nora)["pending_checks"])
        chart.down = False
        until(lambda: not client.app.state.planner.places.waiting([("Kitchen 1", "Example Bay")]))


# --- the free use -----------------------------------------------------------------------------------------------------------


@pytest.fixture
def one_change(monkeypatch):
    """Sentences on a trip page get one more swim, at a time that is free."""
    from tripwright.platform import trip_changes

    async def answer(self, user_id, ledger, plan, requests, seen, sentence, message, lang):
        taken = {block["start"] for day in plan["days"][:1] for track in day["plans"][0]["tracks"] for block in track["blocks"]}
        start = next(f"{hour}:00" for hour in range(14, 23) if f"{hour}:00" not in taken)
        said = trip_changes.Answer(outcome="change", say="A swim.", edits=[{
            "action": "add", "stop": "new1", "date": plan["days"][0]["date"], "start": start, "end": start.replace(":00", ":30"), "kind": "visit", "text": "Swim"}])
        draft = trip_changes.Draft(id=f"d{len(taken)}", ledger=ledger, sentence=sentence, base=seen["plan_version"], seen=seen, view={}, say=said.say, lang=lang)
        return self._judged(draft, said, plan, requests)

    monkeypatch.setattr(trip_changes.TripChanges, "_ask", answer)


def test_the_sixth_change_is_refused_in_plain_words_and_editing_by_hand_still_works(boot, planning, chart, one_change):  # noqa: F811
    with boot() as client:
        nora = ready(Traveler(client, "nora"))
        for number in range(1, 6):
            assert adopt(nora).status_code == 200 and left(nora)["changes_left"] == 5 - number
        undone = nora.browser.post("/api/v1/trips/sea/changes", json={"decision": "undo", "version": trip(nora)["version"]})
        assert undone.status_code == 200 and left(nora)["changes_left"] == 0
        sixth = adopt(nora)
        assert (sixth.status_code, sixth.json()["error"]) == (409, "no_changes_left") and "Edit it yourself" in sixth.json()["detail"]
        page = nora.browser.post("/trips/sea/changes", data={"sentence": "Add a swim"})
        assert page.status_code == 409 and "All 5 free uses (creating and changing combined) have been used" in page.text and "a connected AI app" in page.text
        assert nora.browser.post("/api/v1/trips/sea/ai-edit", json={"add_block_text": "Walk"}).status_code == 200


def test_only_someone_who_may_connect_an_app_is_told_to_go_on_there(boot, planning, chart, monkeypatch):  # noqa: F811
    monkeypatch.setenv("TRIPWRIGHT_AI_APP_ACCOUNTS", "dev_local:local:nora")
    monkeypatch.setenv("TRIPWRIGHT_FREE_TOTAL", "1")
    with boot() as client:
        for name, told in (("nora", True), ("omar", False)):
            who = ready(Traveler(client, name), plan=True)
            ended(who)
            refused = press(who).json()
            assert refused["error"] == "no_plans_left" and ("Claude" in refused["detail"]) == told


def test_a_draft_is_not_counted_and_the_same_one_counts_once(boot, planning, chart, one_change):  # noqa: F811
    with boot() as client:
        nora = ready(Traveler(client, "nora"))
        drafted = nora.browser.post("/api/v1/trips/sea/changes", json={"sentence": "Add a swim"}).json()["draft"]["id"]
        assert left(nora)["changes_left"] == 5
        with ThreadPoolExecutor(5) as pool:
            list(pool.map(lambda _: nora.browser.post("/api/v1/trips/sea/changes", json={"decision": "adopt", "draft": drafted}), range(5)))
        assert left(nora)["changes_left"] == 4


def test_joined_accounts_have_used_what_the_busier_one_used(boot, planning, chart, one_change):  # noqa: F811
    with boot() as client:
        nora, omar = ready(Traveler(client, "nora")), ready(Traveler(client, "omar"), "lake")
        press(nora)
        assert ended(nora)["state"] == "done"
        assert adopt(nora).status_code == adopt(omar, "lake").status_code == adopt(omar, "lake").status_code == 200
        assert omar.join(nora).status_code in (200, 303)
        assert left(nora) == {"plans_left": 2, "changes_left": 2, "total_left": 2, "total": 5, "used_plans": 1, "used_changes": 2, "unlimited": False}
        assert adopt(nora).status_code == 200 and left(nora)["changes_left"] == 1


def test_an_email_address_that_brings_an_empty_account_brings_no_second_plan(boot, planning, chart):  # noqa: F811
    with boot() as client:
        auth, workspace = client.app.state.cloud_auth, client.app.state.trip_workspace
        nora, mail = ready(Traveler(client, "nora")), Traveler(client, "mail")
        press(nora)
        ended(nora)
        auth.link_identity(nora.user_id, "dev_local", "local:mail", is_unused=lambda user_id: not workspace.list_trips(user_id))
        assert auth.get_user(mail.user_id).user_id == nora.user_id and left(nora)["plans_left"] == 4


def test_deleting_the_account_does_not_start_the_count_again_until_thirty_days_later(boot, planning, chart, tmp_path):  # noqa: F811
    from test_erasure import press as confirm

    with boot() as client:
        nora, second = ready(Traveler(client, "nora")), Traveler(client, "second")
        press(nora)
        ended(nora)
        second.join(nora)
        page = nora.browser.get("/account/delete").text
        assert "30 more days" in page and "kept for two more days under a scrambled form" in page
        assert "All of this is deleted:" in page and "usage counts and what the model cost" not in page
        confirm(nora.browser, "/account/delete", words="delete my account")
        counted = rows(tmp_path / "site", "cloud.sqlite", "SELECT owner, payload FROM allowance")
        assert counted and nora.user_id not in str(counted) and "nora" not in str(counted)
        free = client.app.state.planner.allowance
        client.app.state.erasure.expire()  # cleanup records that these sign-ins have no live owner
        assert rows(tmp_path / "site", "cloud.sqlite", "SELECT * FROM allowance")
        free._clock = lambda: time.time() + allowance.MONTH_S - 60
        client.app.state.erasure.expire()
        assert rows(tmp_path / "site", "cloud.sqlite", "SELECT * FROM allowance")
        free._clock = lambda: time.time() + allowance.MONTH_S + 60
        client.app.state.erasure.expire()
        assert rows(tmp_path / "site", "cloud.sqlite", "SELECT * FROM allowance") == []
        for name in ("nora", "second"):  # also the way of signing in that was added later
            again = ready(Traveler(client, name))
            assert again.user_id != nora.user_id and left(again)["plans_left"] == 5


def test_one_browser_and_one_network_have_a_share_that_new_accounts_do_not_renew(boot, planning, chart, monkeypatch):  # noqa: F811
    monkeypatch.setenv("TRIPWRIGHT_FREE_PLANS_BROWSER", "1")
    monkeypatch.setenv("TRIPWRIGHT_FREE_PLANS_NETWORK", "2")
    monkeypatch.setenv("TRIPWRIGHT_UNLIMITED_ACCOUNTS", "dev_local:local:owner")
    with boot() as client:
        nora = ready(Traveler(client, "nora"))
        planning.holding = True
        assert press(nora).status_code == 202
        same_browser = ready(Traveler(client, "nora2"))
        same_browser.browser.cookies.set("tw_browser", nora.browser.cookies["tw_browser"])
        refused = press(same_browser)  # also while the first is under way
        assert (refused.status_code, refused.json()["error"]) == (429, "browser_full") and "this browser" in refused.json()["detail"]
        planning.holding = False
        ended(nora)
        assert press(same_browser).json()["error"] == "browser_full"
        assert press(ready(Traveler(client, "omar"))).status_code == 202
        third = press(ready(Traveler(client, "gus")))
        assert (third.status_code, third.json()["error"]) == (429, "network_full") and "2 trips from your network" in third.json()["detail"]
        owner = Traveler(client, "owner")
        assert left(owner) == {"plans_left": None, "changes_left": None, "total_left": None, "total": None, "used_plans": 0, "used_changes": 0, "unlimited": True}
        for name in ("one", "two", "three"):
            assert press(ready(owner, name), name).status_code == 202
            assert ended(owner, name) == status(owner, name) and status(owner, name)["state"] == "done"
        before, checks = [one["id"] for one in stops(trip(owner, "one"))], trip(owner, "one")["pending_checks"]
        assert press(owner, "one").status_code == 202 and ended(owner, "one")["state"] == "done"
        assert len(stops(trip(owner, "one"))) == len(before) and not set(before) & {one["id"] for one in stops(trip(owner, "one"))}
        assert checks and [one["question"] for one in trip(owner, "one")["pending_checks"]] == [one["question"] for one in checks]
        free = client.app.state.planner.allowance
        free._clock = lambda: time.time() + allowance.DAY_S + 60
        assert press(Traveler(client, "gus")).status_code == 202


# --- whose it is, and the switch ----------------------------------------------------------------------------------------------


def test_nobody_else_starts_stops_or_sees_it(boot, planning, chart):  # noqa: F811
    with boot() as client:
        nora, omar = ready(Traveler(client, "nora")), Traveler(client, "omar")
        assert press(omar).status_code == omar.browser.get(ADDRESS.format("sea")).status_code == 404
        assert press(nora, headers={"Origin": "https://evil.example"}).status_code == 403
        stranger = TestClient(client.app, base_url=ORIGIN, headers={"Origin": ORIGIN})
        assert stranger.post(ADDRESS.format("sea")).status_code == stranger.get("/api/v1/account/allowance").status_code == 401
        assert status(nora)["state"] == "idle" and planning.asked == []


@pytest.mark.parametrize("what", ["trip", "account"])
def test_a_trip_that_is_deleted_while_it_is_planned_leaves_nothing(boot, planning, chart, tmp_path, what):  # noqa: F811
    from test_erasure import holding, press as confirm

    said = "Feed the violet pelican"
    with boot() as client:
        nora = ready(Traveler(client, "nora"), requirements=[said])
        planning.needs = {**planning.needs, "wishes": [said]}
        planning.hold_at = "plan"
        press(nora)
        until(lambda: planning.held)
        assert "plans.sqlite" in holding(tmp_path / "site", said)
        confirm(nora.browser, "/trips/sea/delete") if what == "trip" else confirm(nora.browser, "/account/delete", words="delete my account")
        planning.hold_at = None
        until(lambda: not planning.held)
        time.sleep(0.3)
        if what == "trip":
            assert client.app.state.planner.runs.open_runs() == []
            assert "plans.sqlite" in holding(tmp_path / "site", said)  # soft-deleted: kept to be restored
            purged = nora.browser.post("/trips/sea/purge", follow_redirects=False)
            assert purged.status_code == 303
            assert client.app.state.erasure.finish() is None
        assert holding(tmp_path / "site", said) == set() and client.app.state.planner.runs.open_runs() == []


def test_switched_off_the_site_is_as_it_was(boot, planning, chart, monkeypatch, one_change):  # noqa: F811
    monkeypatch.setenv("TRIPWRIGHT_PLANNER", "0")
    with boot() as client:
        nora = Traveler(client, "nora")
        assert "planning" not in nora.make("sea", plan=True)
        assert press(nora).status_code == nora.browser.get("/api/v1/account/allowance").status_code == 404
        assert all(adopt(nora).status_code == 200 for _ in range(6))
        send(nora, planning.draw(MILL))
        settled(nora)
        assert chart.asked == [] or not any("mill" in asked for asked in chart.asked)
        assert 'id="plans"' not in nora.browser.get("/privacy").text and "30 more days" not in nora.browser.get("/account/delete").text


def test_the_privacy_page_says_what_is_sent_and_counted(boot, planning, chart):  # noqa: F811
    with boot() as client:
        for lang, words in (
            ("en", ("Photon", "OpenStreetMap", "30 days", "one network in a day", "When it picks wrongly, it sends a few words of yours", "kept for two more days under a scrambled form")),
            ("zh", ("Photon", "OpenStreetMap", "30 天", "同一个网络一天里", "地名是程序从文字里认的，认错的时候，发出去的会是你写的几个字", "按打乱后的登录方式再留两天")),
        ):
            page = client.get(f"/privacy?lang={lang}").text
            assert all(word in page[page.index('id="plans"'):] for word in words)
