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

QUESTION = "帮我找 2027 年 3 月伦敦飞纽约最便宜的机票，再看看纽约住两晚大概多少钱"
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
    assert "不自己估价" in steps and "fares.record.arguments" in steps and "cite" in steps
    record = answer["fares"]["record"]
    assert record["kind"] == "web_evidence" and record["arguments"]["type"] == "fare"
    assert set(record["arguments"]) == {"type", "read_from", "url", "quote", "claim"}
    # after the first message the pointer comes first, before the conflict and recall lines
    assert answer["after_first_part"].startswith(AFTER_OPEN["zh"] + fares.POINTER["zh"])


def test_an_english_price_question_gets_the_english_block(service):
    answer = service.turn("alice", ENGLISH)
    assert answer["fares"] == fares.block("en") and fares.POINTER["en"] in answer["next"]
    assert "Never estimate a price" in answer["fares"]["do"][0]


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


def test_links_return_the_same_recording_arguments(service):
    result = asyncio.run(service.query("alice", "links", dict(place="Paris", checkin="2027-03-15", checkout="2027-03-18")))
    assert result["record"]["arguments"]["type"] == "fare" and result["record"] in (fares.RECORD["zh"], fares.RECORD["en"])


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
    assert "copy its `cite`" in text
    agents = (ROOT / "src/tripwright/agents/generated/repo/AGENTS.init.md").read_text(encoding="utf-8")
    assert "Look each price up with a connected fare tool" in agents


def test_the_steps_send_trains_and_buses_to_virail_and_say_to_send_a_broken_search_again():
    # 2026-12-15: hosts gave no ground fare in 9 of 9 replays; Virail's connector prices trains and buses. Its first
    # search often breaks off and answers when sent again; the steps say so. The service calls none of it.
    for words, tool, retry in (("zh", "Virail 的 search_transport", "等 15—20 秒原样重试一次"),
                               ("en", "Virail's search_transport", "wait 15–20 seconds and send it again unchanged")):
        first = fares.STEPS[words][0]
        assert tool in first and "OUIGO" in first and "journey_search" in first
        # only where the host has it: "已连的 Virail" / "when it is connected", not an order to use it
        assert ("已连的 Virail 的 search_transport" if words == "zh" else "Virail's search_transport when it is connected") in first
        assert first.endswith(fares.VIRAIL[words]) and fares.VIRAIL[words].count(retry) == 1
        url = fares.RECORD[words]["arguments"]["url"]
        assert "bookingUrl" in url and "deepLink" in url and fares.RECORD[words]["arguments"]["read_from"] == "connector"
    assert fares.block("en")["do"][0] == fares.STEPS["en"][0]


def test_ground_links_say_to_price_with_virail_first_only_where_it_is_connected(service):
    # the host knows its own tools, so the line holds only when Virail's search_transport is one of them
    result = asyncio.run(service.query("alice", "links", dict(
        legs=[dict(**{"from": "London", "to": "Paris", "date": "2027-03-15"}),
              dict(**{"from": "Paris", "to": "Lyon", "date": "2027-03-17", "by": "ground"})],
        place="Lyon", checkin="2027-03-17", checkout="2027-03-19")))
    ground = [row for row in result["links"] if row["for"] == "ground"]
    assert ground and all(row["note"].endswith(" " + fares.GROUND_FIRST["en"]) for row in ground)
    assert fares.GROUND_FIRST["en"].startswith("If Virail's search_transport is among your tools")
    assert fares.GROUND_FIRST["zh"].startswith("宿主工具里有 Virail 的 search_transport 时")
    others = [row for row in result["links"] if row["for"] != "ground"]
    assert {row["for"] for row in others} == {"flight", "stay"}
    assert all("Virail" not in row["note"] for row in others)


def test_a_ground_leg_without_search_links_still_points_to_virail(service):
    for language, line in (("zh", fares.GROUND_FIRST["zh"]), ("en", fares.GROUND_FIRST["en"])):
        from tripwright.query import fare_links
        result = fare_links(dict(legs=[dict(**{"from": "Nowhereville", "to": "Lyon", "date": "2027-03-17", "by": "ground"})]), language)
        assert result["unlinked"] and all(gap["note"].endswith(line) for gap in result["unlinked"])


def test_quote_prices_parses_amounts_currencies_and_ignores_dates_times_and_words():
    from decimal import Decimal

    for raw, expected in (
        ("24.99 EUR", ((Decimal("24.99"), "EUR"),)),
        ("price 24.99 EUR", ((Decimal("24.99"), "EUR"),)),
        ("EUR 24.99", ((Decimal("24.99"), "EUR"),)),
        ("24.99 EUR.", ((Decimal("24.99"), "EUR"),)),
        ("  24.99  eur ", ((Decimal("24.99"), "EUR"),)),
        ("€24.99", ((Decimal("24.99"), "EUR"),)),
        ("24,99 €", ((Decimal("24.99"), "EUR"),)),
        ("€24.99 EUR", ((Decimal("24.99"), "EUR"),)),
        ("124.99 EUR", ((Decimal("124.99"), "EUR"),)),
        ("24.99 USD", ((Decimal("24.99"), "USD"),)),
        ("$24.99", ((Decimal("24.99"), "USD"),)),
        ("$24.99 CAD", ((Decimal("24.99"), "CAD"),)),
        ("CA$24.99", ((Decimal("24.99"), "CAD"),)),
        ("£24.99", ((Decimal("24.99"), "GBP"),)),
        ("1 258 kr", ((Decimal("1258"), "KR"),)),
        ("1,258 kr", ((Decimal("1258"), "KR"),)),
        ("1.250,50 EUR", ((Decimal("1250.50"), "EUR"),)),
        ("1,250.50 EUR", ((Decimal("1250.50"), "EUR"),)),
        ("EUR 140/night", ((Decimal("140"), "EUR"),)),
        ("2027-04-09 EUR 24.99", ((Decimal("24.99"), "EUR"),)),
        ("14:30 EUR 24.99", ((Decimal("24.99"), "EUR"),)),
        ("12.05.2027 EUR 24.99", ((Decimal("24.99"), "EUR"),)),
        ("Day 2 - 24.99 EUR", ((Decimal("24.99"), "EUR"),)),
        ("EUR 24.99 - 10% off", ((Decimal("24.99"), "EUR"),)),
        ("24.99–34.99 EUR", ((Decimal("24.99"), "EUR"), (Decimal("34.99"), "EUR"))),
        ("EUR 24.99-34.99", ((Decimal("24.99"), "EUR"), (Decimal("34.99"), "EUR"))),
        ("EUR 24.99 USD 30.00", ((Decimal("24.99"), "EUR"), (Decimal("30.00"), "USD"))),
        ("Hotel €80 per night, €561 per stay", ((Decimal("80"), "EUR"), (Decimal("561"), "EUR"))),
        ("London Heathrow → New York, 15 Mar, direct: 3 210 SEK", ((Decimal("3210"), "SEK"),)),
        ("500 TRY", ((Decimal("500"), "TRY"),)),
        ("24.99 欧元", ((Decimal("24.99"), "EUR"),)),
    ):
        assert fares.quote_prices(raw) == expected, raw

    assert fares.quote_prices("24 EUR") == fares.quote_prices("24.00 EUR")

    for unparseable in ("Sold out", "24.99", "124.99", "24.99 all included", "try 24.99", "24.99 eurostar", "2 欧洲", ""):
        assert fares.quote_prices(unparseable) == (), unparseable
