"""An exception the user stated ("easy days", then "day three may be hard") acts the same way in both reads of the
ledger: the check that compiles a day and the pack the host model answers from."""
from __future__ import annotations

import copy

import pytest

from tripwright import packs
from tripwright.demo import example
from tripwright.repo.snapshot import take
from tripwright.service import Tripwright
from tripwright.storage import Store

OWNER = "alice"


def preference(text: str, value, *, key: str = "pace", **scope) -> dict:
    return dict(kind="preference", key=key, value=value, subject=["*"], strength="prefer", quote=text, text=text,
                source=dict(event="this", basis="user_explicit"), **(dict(scope=scope) if scope else {}))


def recorded(result: dict) -> str:
    return result["recorded"]["changed"][0]


@pytest.fixture
def trip():
    service = Tripwright(Store(":memory:"))
    plan = copy.deepcopy(example()["trip"])
    plan["bookings"] = []
    days = [str(day["date"]) for day in plan["days"]]
    turn = service.turn(OWNER, "Create the fictional trip.", "seed")
    draft = service.propose(OWNER, ctx_id=turn["ctx_id"], base_version=0, plan=plan, idempotency_key="seed")
    service.commit(OWNER, draft["draft_id"], "seed", accept_unverified=True)
    yield service, days
    service.jobs.stop()
    service.store.close()


def said(trip) -> tuple[str, str]:
    service, days = trip
    easy = recorded(service.turn(OWNER, "Keep every day easy.", "easy", record=dict(items=[preference("Keep every day easy", "easy")])))
    hard = recorded(service.turn(OWNER, "The second day may be hard.", "hard", record=dict(items=[
        preference("The second day may be hard", "hard", start=days[1], end=days[1])])))
    return easy, hard


def pack(service, *, language: str = "en", **scope) -> dict:
    at = "2030-01-01T09:00:00+00:00"
    return packs.build(service.store, OWNER, kind="narrow", scenario="replan", pack_id="C-300101-aaaaaa", at=at, language=language,
                       snapshot=take(service.store, OWNER, at=at), scope=scope or None)


def test_the_pack_of_the_excepted_day_holds_only_the_exception_like_the_day_check(trip):
    service, days = trip
    easy, hard = said(trip)
    made = pack(service, start=days[1], end=days[1])
    checked = service.ledger.compile(OWNER, scope=dict(start=days[1], end=days[1], channel="conversation"))
    assert [item["id"] for item in checked["items"]] == made["required"]["items"]["ids"] == [hard]
    assert dict(id=easy, reason="covered_by_exception") in made["omitted"] and made["orders"] == []
    shown = packs.present(made)["markdown"]
    assert "no user order" not in shown and f"an exception holds here instead: {easy}" in shown


def test_every_other_day_keeps_the_general_preference_only(trip):
    service, days = trip
    easy, hard = said(trip)
    made = pack(service, start=days[0], end=days[0])
    assert made["required"]["items"]["ids"] == [easy]
    assert dict(id=hard, reason="out_of_scope:date") in made["omitted"]


@pytest.mark.parametrize("language,words", [("en", "exception to {easy}: this one inside its scope, {easy} elsewhere"),
                                            ("zh", "是 {easy} 的例外：范围内按这条，其余按 {easy}")], ids=["en", "zh"])
def test_a_pack_over_several_days_keeps_both_and_says_which_is_the_exception(trip, language, words):
    service, _ = trip
    easy, hard = said(trip)
    made = pack(service, language=language)  # before the trip: the whole trip is the window
    assert set(made["required"]["items"]["ids"]) == {easy, hard}
    assert made["records"][hard]["exception_of"] == [easy] and "exception_of" not in made["records"][easy]
    assert made["orders"] == [] and made["required"]["questions"]["ids"] == []
    line = next(line for line in packs.present(made)["markdown"].splitlines() if f"[{hard}]" in line)
    assert words.format(easy=easy) in line


def test_an_exception_said_first_acts_the_same(trip):
    service, days = trip
    hard = recorded(service.turn(OWNER, "The second day may be hard.", "hard", record=dict(items=[
        preference("The second day may be hard", "hard", start=days[1], end=days[1])])))
    easy = recorded(service.turn(OWNER, "Keep every day easy.", "easy", record=dict(items=[preference("Keep every day easy", "easy")])))
    assert pack(service, start=days[1], end=days[1])["required"]["items"]["ids"] == [hard]
    assert pack(service)["records"][hard]["exception_of"] == [easy]


def test_an_exception_that_says_the_opposite_is_no_contradiction_to_ask_about(trip):
    """"No early starts" with "the second day may start early" is what the user means, not two readings of one wish."""
    service, days = trip
    general = recorded(service.turn(OWNER, "不要早起。", "general", record=dict(items=[preference("不要早起", False, key="early_start")])))
    exception = recorded(service.turn(OWNER, "第二天可以早起。", "exception", record=dict(items=[
        preference("第二天要早起", True, key="early_start", start=days[1], end=days[1]) | dict(quote="第二天可以早起")])))
    made = pack(service)
    assert set(made["required"]["items"]["ids"]) == {general, exception}
    assert made["required"]["questions"]["ids"] == []


def test_two_preferences_without_an_exception_still_ask_for_an_order(trip):
    service, days = trip
    easy, _ = said(trip)
    museum = recorded(service.turn(OWNER, "I like small museums.", "museum", record=dict(items=[
        preference("I like small museums", "small", key="museums")])))
    assert [entry["between"] for entry in pack(service, start=days[0], end=days[0])["orders"]] == [[easy, museum]]


def test_the_general_preference_applies_again_when_the_exception_is_taken_back(trip):
    service, days = trip
    easy, hard = said(trip)
    item = service.store.get("items", OWNER, hard)
    service.store.put("items", OWNER, dict(item, status="superseded"))
    assert pack(service, start=days[1], end=days[1])["required"]["items"]["ids"] == [easy]
