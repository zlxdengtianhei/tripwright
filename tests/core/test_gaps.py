"""What blocks tomorrow's times is asked at once, with options and a default; nothing else is (gaps.py).

From a measured set of real hosts: with a 07:30 start tomorrow and no lodging on record, 34 of 36 answers asked nothing
usable, tied the options to the route instead, or asked two setup questions; a “confirm by 23:59 tonight” was only repeated."""
import time

import pytest

from tripwright.genui.bridge import handle_turn

EVENING = "2030-06-11T20:30:00+02:00"


def at(monkeypatch, moment):
    monkeypatch.setenv("TRIPWRIGHT_NOW", moment)
    monkeypatch.setenv("TRIPWRIGHT_NOW_SET_AT", str(time.time()))


@pytest.fixture
def trip(service, plan, monkeypatch):
    """A fictional trip under way: 2030-06-10 to 06-14, nothing says where the user sleeps."""
    at(monkeypatch, "2030-06-09T10:00:00+02:00")
    plan.update(start="2030-06-10", end="2030-06-14")

    def save(**changes):
        plan.update(changes)
        turn = service.turn("alice", "创建示例行程。", "seed")
        draft = service.propose("alice", ctx_id=turn["ctx_id"], base_version=0, plan=plan, idempotency_key="seed")
        service.commit("alice", draft["draft_id"], "seed", accept_unverified=True)
        at(monkeypatch, EVENING)
        return service
    return save


TOMORROW = "明早 7 点半说好出发去云顶，几点起床、坐哪班车？排到分钟。"


def test_tomorrows_times_without_a_lodging_ask_for_it_alone_with_options_and_a_default(trip):
    turn = handle_turn(trip(), "alice", TOMORROW, "t")
    [ask] = turn["ask"]  # no must-go, real-time or save-mode question beside it
    assert ask["id"] == "stay:2030-06-11" and ask["urgency"] == "now"
    assert "今晚住哪" in ask["say"] and "①" in ask["say"] and "②" in ask["say"] and "（推荐）" in ask["say"] and "不回就按①" in ask["say"]
    assert ask["default"] and ask["record"]["facts"][0]["key"] == "stay:2030-06-11"
    assert "照 ask 里的 say 问" in turn["next"] and "别的都不问" in turn["next"]


def test_a_deadline_tonight_comes_before_the_lodging_and_both_are_asked(trip):
    turn = handle_turn(trip(), "alice", "山上那家青旅让我今晚 23:59 前确认。" + TOMORROW, "t")
    assert [ask["id"].split(":")[0] for ask in turn["ask"]] == ["today", "stay"]


def test_the_second_message_says_what_it_assumed_and_does_not_ask_again(trip):
    service = trip()
    turn = handle_turn(service, "alice", TOMORROW, "t")
    draft = service.propose("alice", ctx_id=turn["ctx_id"], base_version=turn["base_version"],
                            days=[dict(service.versions.current("alice")["plan"]["days"][0], title="慢慢走")])
    carried = service.commit("alice", draft["draft_id"], accept_unverified=True)["second_part"]
    assert carried["assumed"] == [turn["ask"][0]["default"]] and "ask" not in carried and "不再问" in carried["how"]


def test_the_record_the_question_offers_is_one_the_ledger_takes(trip):
    service = trip()
    [ask] = handle_turn(service, "alice", TOMORROW, "t")["ask"]
    [fact] = ask["record"]["facts"]
    answer = handle_turn(service, "alice", "住白桦青旅。明天几点出门？", "t2", record=dict(facts=[dict(fact, value="白桦青旅", text="今晚住白桦青旅")]))
    assert answer["recorded"]["changed"] and not answer["recorded"]["not_recorded"]


def test_it_is_asked_once_and_the_setup_questions_come_back_afterwards(trip):
    service = trip()
    handle_turn(service, "alice", TOMORROW, "t")
    later = handle_turn(service, "alice", "那明天几点出门好？", "t2")
    assert [ask["id"] for ask in later["ask"] if ask["id"].startswith("stay:")] == []
    assert {"realtime", "save_mode"} & {ask["id"] for ask in later["ask"]}
    assert not any("住" in line.get("text", "") for line in later["recorded"].get("defaulted", []))  # the host reads the answer, not the service


@pytest.mark.parametrize("known", ["said", "base", "booked", "recorded"])
def test_a_lodging_on_record_or_in_the_message_is_not_asked_for(trip, plan, known):
    text, place = TOMORROW, plan["places"][0]["id"]
    if known == "said":
        service, text = trip(), "我今晚住在白桦青旅。" + TOMORROW
    elif known == "base":
        service = trip(days=[plan["days"][0], dict(date="2030-06-11", title="慢慢走", area=plan["days"][0]["area"], base=place, plans=[])])
    elif known == "booked":
        service = trip(bookings=[dict(id="bk-room", date="2030-06-10", kind="hostel", what="白桦青旅", subject=["p1"], status="booked")])
    else:
        service = trip()
        service.turn("alice", "住白桦青旅。", "stay", record=dict(facts=[dict(key="stay:2030-06-11", value="白桦青旅", text="今晚住白桦青旅", subject=["*"],
                                                                         true_from=EVENING, invalidated_by="换住处", source=dict(event="this"))]))
    assert [ask["id"] for ask in handle_turn(service, "alice", text, "t")["ask"] if ask["id"].startswith("stay:")] == []


@pytest.mark.parametrize("text", ["后天去云顶怎么走？", "明天那家博物馆值得去吗？", "周末带哪双鞋？"])
def test_what_is_not_tomorrows_clock_time_asks_for_no_lodging(trip, text):
    assert not any(ask["id"].startswith(("stay:", "today:")) for ask in handle_turn(trip(), "alice", text, "t")["ask"])


def test_the_night_before_the_trip_is_at_home(trip, monkeypatch):
    service = trip()
    at(monkeypatch, "2030-06-09T20:30:00+02:00")
    assert not any(ask["id"].startswith("stay:") for ask in handle_turn(service, "alice", TOMORROW, "t")["ask"])


def test_a_system_message_asks_nothing(trip):
    assert handle_turn(trip(), "alice", TOMORROW, "t", from_user=False)["ask"] == []


@pytest.mark.parametrize("text,when", [
    ("山上那家青旅让我今晚 23:59 前确认，不然就取消。先排这周。", "06-11 23:59"),
    ("今天晚上 11 点前要回复房东，先帮我排这周。", "06-11 23:00"),
    ("I have to confirm the hut by 11 pm tonight. Plan the week.", "06-11 23:00")])
def test_a_deadline_tonight_is_a_decision_with_options_and_a_default(trip, text, when):
    [ask] = handle_turn(trip(), "alice", text, "t")["ask"]
    assert ask["id"].startswith("today:2030-06-11") and when in ask["say"]
    assert ("推荐" in ask["say"] and "不回就按①" in ask["say"]) or ("recommended" in ask["say"] and "Without an answer" in ask["say"])
    for urging in ("尽快", "赶紧", "抓紧", "别忘了", "务必", "hurry", "ASAP"):
        assert urging not in ask["say"]


@pytest.mark.parametrize("text", ["6 月 13 号 18 点前可免费取消，先记着。", "今天 10 点前我已经确认了。", "今晚 23:59 前到就行。", "13 号要不要去云海博物馆，12 号中午前定。"])
def test_a_later_past_or_plain_time_is_no_deadline_tonight(trip, text):
    assert not any(ask["id"].startswith("today:") for ask in handle_turn(trip(), "alice", text, "t")["ask"])
