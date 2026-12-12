"""The fare steps reach the host where it reads first (2026-12-12).

Replays of the fare questions, two builds of 18 cells: hosts called a connected fare tool (Kiwi.com) about 50 times a
build and recorded no price with `web_evidence type="fare"`; one line at the end of `after_first_part` changed nothing.
Now a message that asks about prices gets a `fares` block right after `next` (the steps and the recording call's
arguments written out), one sentence in `next` pointing to it, and `links` returns the same arguments. The server
instructions carry the rule from the session's start, for a host that never calls `turn`.

Offline; fictional London–New York and Paris questions."""
from __future__ import annotations

import asyncio

import pytest

from tripwright import fares
from tripwright.agents import server_instructions
from tripwright.agents.assemble import ROOT
from tripwright.service import AFTER_OPEN, Tripwright
from tripwright.storage import Store

QUESTION = "帮我找 2027 年 3 月伦敦飞纽约最便宜的机票，给两三个方案"
STAY = "2027 年 3 月 15 号在纽约住一晚，给我几个住宿选项和价格"
ENGLISH = "How much is a room for two in Paris from 15 to 18 March 2027, and the cheapest train from London?"


@pytest.fixture
def service(tmp_path):
    made = Tripwright(Store(tmp_path / "fares.sqlite3"))
    yield made
    made.jobs.stop()


def test_a_price_question_gets_the_fares_block_right_after_next(service):
    answer = service.turn("alice", QUESTION)
    assert list(answer)[:2] == ["next", "fares"]
    assert answer["fares"] == fares.block("zh")
    assert answer["next"].endswith(fares.POINTER["zh"]) and len(answer["next"]) <= 1100
    # the steps name the fare tools, a page the host can open, the links, and the recording call
    steps = "".join(answer["fares"]["do"])
    assert "Kiwi.com" in steps and "trivago" in steps and "Skyscanner" in steps and "query(kind='links')" in steps
    assert "cite" in steps and "stay" not in answer["fares"]  # a flight question: no stay steps
    assert "不自己估价" in steps and "fares.record.arguments" in steps
    record = answer["fares"]["record"]
    assert record["kind"] == "web_evidence" and record["arguments"]["type"] == "fare"
    assert set(record["arguments"]) == {"type", "read_from", "url", "quote", "claim"}
    # after the first message the pointer comes first, before the conflict and recall lines
    assert answer["after_first_part"].startswith(AFTER_OPEN["zh"] + fares.POINTER["zh"])


def test_an_english_price_question_gets_the_english_block(service):
    answer = service.turn("alice", ENGLISH)  # a room for two in Paris: a stay question, its steps first
    assert answer["fares"] == fares.block("en", ENGLISH) and fares.STAY_POINTER["en"] in answer["next"]
    assert list(answer["fares"]) == ["stay", "do", "record"]
    assert "Never estimate a price" in answer["fares"]["do"][0]


def test_a_stay_question_gets_the_stay_steps_first_with_calls_to_fill_in(service):
    """Replays (2026-12-12): a question that wanted a night in a city and its price got one sentence for flights and
    stays together; trivago was connected and called 0 times. A stay question now gets its own steps first."""
    answer = service.turn("alice", STAY)
    assert list(answer)[:2] == ["next", "fares"] and list(answer["fares"]) == ["stay", "do", "record"]
    assert answer["next"].endswith(fares.STAY_POINTER["zh"])
    stay = answer["fares"]["stay"]
    assert "trivago-accommodation-search" in stay["do"][0] and "fares.stay.links" in stay["do"][0]
    assert "每晚价还是总价" in stay["record"]["arguments"]["claim"] and "退房" in stay["record"]["arguments"]["claim"]
    assert stay["links"]["kind"] == "links" and set(stay["links"]["arguments"]) == {"place", "checkin", "checkout", "adults"}
    # the links call filled in gives Vio and Booking.com links, and the stay's own recording arguments
    filled = dict(stay["links"]["arguments"], place="Paris", checkin="2027-03-15", checkout="2027-03-16", adults=2)
    result = asyncio.run(service.query("alice", "links", filled))
    assert {"vio", "booking"} <= {row["site"] for row in result["links"]}
    assert result["record"] == fares.STAY["zh"]["record"]


@pytest.mark.parametrize("text", ["巴黎住三晚的酒店", "维也纳住哪比较方便", "Where to stay in Paris for two nights?",
                                  "a hotel near the station", "两晚 Airbnb 大概多少"])
def test_words_of_a_stay_question_are_found(text):
    assert fares.stays(text) and fares.asks(text)


@pytest.mark.parametrize("text", ["有没有过夜巴士", "过夜转机可以接受", "去程机票就选 120 EUR 的", "my flight lands at 23:10"])
def test_words_of_other_price_questions_are_not_a_stay(text):
    assert not fares.stays(text)


def test_a_recorded_fare_comes_back_with_a_cite_to_copy_after_the_price(service):
    """About a third of the prices in 18 replayed answers said where, when and with which link they were found
    (2026-12-12). The recording answers with the three in one piece, before the record itself."""
    arguments = dict(fares.RECORD["zh"]["arguments"], url="https://www.kiwi.com/u/example-booking",
                     quote="London Heathrow → New York, 15 Mar, direct: 3 210 SEK", claim="LHR to JFK on 15 March 2027, 1 adult",
                     timezone="Europe/London")
    result = asyncio.run(service.query("alice", "web_evidence", arguments))
    assert list(result)[:4] == ["status", "kind", "cite", "say"]
    assert result["cite"].startswith("（kiwi.com，") and result["cite"].endswith("查，https://www.kiwi.com/u/example-booking）")
    assert "GMT" in result["cite"] or "BST" in result["cite"]
    again = asyncio.run(service.query("alice", "web_evidence", arguments))  # the same record, reused: the same cite
    assert again["reused"] is True and again["cite"] == result["cite"]
    other = dict(arguments, type="opening_hours", read_from="page", url="https://example.org/hours", quote="Open 9-17",
                 claim="Open 9 to 17", check_quote=False)
    assert "cite" not in asyncio.run(service.query("alice", "web_evidence", other))


def test_a_question_that_is_not_about_prices_gets_no_block(service):
    answer = service.turn("alice", "明天早上从卢浮宫怎么走到北站？")
    assert "fares" not in answer and fares.POINTER["zh"] not in answer["next"]
    assert fares.POINTER["zh"] not in answer.get("after_first_part", "")


def test_the_pointer_is_left_out_of_next_when_it_does_not_fit_and_the_block_stays(service, monkeypatch):
    monkeypatch.setitem(fares.POINTER, "zh", "价" * 1100)
    answer = service.turn("alice", QUESTION)
    assert "价价价" not in answer["next"] and answer["fares"] == fares.block("zh")


def test_the_record_arguments_filled_in_are_a_call_the_service_accepts(service):
    arguments = dict(fares.RECORD["en"]["arguments"], url="https://www.kiwi.com/u/example-booking",
                     quote="London Heathrow → New York, 15 Mar, direct: 3 210 SEK", claim="LHR to JFK on 15 March 2027, 1 adult")
    result = asyncio.run(service.query("alice", "web_evidence", arguments))
    assert result["kind"] == "web_evidence" and result["evidence"]["type"] == "fare"
    assert result["evidence"]["read_from"] == "connector" and result["counts_as_checked"] is True


def test_links_return_the_same_recording_arguments(service):
    """A flight or ground search returns the fare record; a stay search the stay record, whose claim asks for nights."""
    flights = asyncio.run(service.query("alice", "links", dict(legs=[{"from": "LHR", "to": "JFK", "date": "2027-03-15"}])))
    assert flights["record"] in (fares.RECORD["zh"], fares.RECORD["en"])
    result = asyncio.run(service.query("alice", "links", dict(place="Paris", checkin="2027-03-15", checkout="2027-03-18")))
    assert result["record"]["arguments"]["type"] == "fare" and result["record"] in (fares.STAY["zh"]["record"], fares.STAY["en"]["record"])


@pytest.mark.parametrize("text", [
    "帮我找一个去巴黎便宜点的走法", "多用skyscanner再给几套方案", "回程就选 120 EUR的那张", "巴黎住三晚的酒店",
    "How much is a room for two?", "the cheapest fare to Vienna", "Is there a Vio link?", "预算控制在 300 欧元以内"])
def test_words_of_a_price_question_are_found(text):
    assert fares.asks(text)


@pytest.mark.parametrize("text", [
    "明天几点出发去机场", "my 10:05 flight: how do I get to the airport?", "Europe in spring", "video call at nine",
    "卢浮宫周三几点开门，排队要多久", "Vienna to Paris by train, which station?", None])
def test_words_of_other_questions_are_not(text):
    assert not fares.asks(text)


def test_the_server_instructions_carry_the_price_rule_within_claude_codes_cap():
    # Claude Code cuts MCP server instructions at 2048 characters (v2.1.84 and later; a longer text loses its tail)
    text = server_instructions()
    assert len(text) <= 2048
    assert "record it with `query(kind=\"web_evidence\", type=\"fare\")`" in text and "never estimate" in text
    assert "trivago for rooms" in text and "copy its `cite`" in text
    agents = (ROOT / "src/tripwright/agents/generated/repo/AGENTS.init.md").read_text(encoding="utf-8")
    assert "Look each price up with a connected fare tool" in agents
