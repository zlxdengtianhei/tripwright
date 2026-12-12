"""The price line reaches the host in every turn's `after_first_part` (2026-12-12).

Replays of the fare questions: hosts quoted prices from a connected fare tool (Kiwi.com, called often) and guessed a
room price with trivago connected (called never), and recorded no price with `web_evidence type="fare"`. The fares
section of the researcher's role, which says all this, is read only when `flow.dispatch` names it after a propose, and
no host proposed. The line goes last among the optional ones: it fills the room that is left and never displaces them.

Offline; a fictional London–New York question."""
from __future__ import annotations

import pytest

from tripwright.service import FARES, Tripwright
from tripwright.storage import Store

QUESTION = "帮我找 2027 年 3 月伦敦飞纽约最便宜的机票，再看看纽约住两晚大概多少钱"


@pytest.fixture
def service(tmp_path):
    made = Tripwright(Store(tmp_path / "fares.sqlite3"))
    yield made
    made.jobs.stop()


def test_a_price_question_tells_the_host_to_ask_a_fare_tool_and_record_each_price(service):
    after = service.turn("alice", QUESTION)["after_first_part"]
    assert FARES["zh"] in after
    assert "type 'fare'" in after and "read_from 'connector'" in after and "不自己估" in after
    # the lines it comes after are all still there
    assert "query(kind='web_evidence')" in after and "consider" in after


def test_the_price_line_is_dropped_before_any_other_line_when_room_is_short(service, monkeypatch):
    # control: with the line made too long to fit, the answer keeps everything else unchanged
    monkeypatch.setitem(FARES, "zh", "价" * 600)
    after = service.turn("alice", QUESTION)["after_first_part"]
    assert "价价价" not in after and "query(kind='web_evidence')" in after and "consider" in after
