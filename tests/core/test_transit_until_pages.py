"""A long transit `until` window answers in pages (2026-12-12).

An 18-hour window came back in one result of about 99,000 characters: a chat host saved it to a file and, without file
tools, could not read it. The answer now lists UNTIL_SHOWN departures in full, keeps the window and the summary (every
departure's boarding time) whole, says how many follow and how to get them (`offset`), and the next page comes from the
cache without a new route search. The search itself is unchanged: the stored evidence keeps every departure.

Offline: the fake MOTIS upstream of test_a8 (public Vienna stop names, invented times)."""
from __future__ import annotations

import asyncio

import pytest

import tripwright.query as query_module
from test_a8_transit_facts import Night, local
from test_a9_transit_window import AIRPORT, HBF, make  # noqa: F401  (make is a fixture)
from tripwright.adapters.mcp import compact
from tripwright.query import UNTIL_SHOWN

# a departure every 30 minutes from 18:00 to 11:30 the next morning: 36 trains, five route searches of eight
ALL_NIGHT = tuple(f"{hour:02d}:{minute:02d}" for hour in (*range(18, 24), *range(0, 12)) for minute in (0, 30))
CAP = 25_000  # characters of one result as the MCP adapter sends it; the replay's result had 98,893


def ask(service, **more):
    arguments = dict(origin=HBF, destination=AIRPORT, when=local("18:00").isoformat(), until="11:30", **more)
    return asyncio.run(service.query("local", "transit", arguments))


def size(result: dict) -> int:
    return len(compact(result).content[0].text)


def boards(result: dict) -> list[str]:
    return [view["boards"]["time"] for view in result["connections"]]


def test_a_long_window_answers_one_page_under_the_cap_and_says_how_to_go_on(make):
    upstream = Night(ALL_NIGHT)
    service = make(upstream, at="17:50")
    found = ask(service)
    assert found["window"]["covered"] and found["window"]["count"] == len(ALL_NIGHT)  # the search is unchanged
    assert size(found) <= CAP
    assert boards(found) == list(ALL_NIGHT[:UNTIL_SHOWN])
    page = found["page"]
    assert (page["offset"], page["shown"], page["total"], page["more"], page["next_offset"]) == (
        0, UNTIL_SHOWN, len(ALL_NIGHT), len(ALL_NIGHT) - UNTIL_SHOWN, UNTIL_SHOWN)
    assert f"offset={UNTIL_SHOWN}" in page["how"] and str(page["more"]) in page["how"]
    # every departure's boarding time stays in the summary; one sentence per listed departure
    assert "11:30 REX 7" in found["summary"] and "18:00 REX 7" in found["summary"]
    assert sum("REX 7" in line and line != found["summary"] for line in found["sentences"]) == UNTIL_SHOWN
    # the stored evidence keeps every departure; the answer carries its id, not the values
    assert "value" not in found["evidence"] and found["evidence"]["connections_stored"] == len(ALL_NIGHT)
    stored = service.store.get("evidence", "local", found["evidence"]["id"])
    assert len(stored["value"]) == len(ALL_NIGHT)


def test_the_pages_together_give_every_departure_once_without_a_new_search(make):
    upstream = Night(ALL_NIGHT)
    service = make(upstream, at="17:50")
    first = ask(service)
    searches = len(upstream.requests)
    seen, offset = boards(first), first["page"]["next_offset"]
    while offset is not None:
        page = ask(service, offset=offset)
        assert page["page"]["offset"] == offset and size(page) <= CAP
        seen += boards(page)
        offset = page["page"].get("next_offset")
    assert seen == list(ALL_NIGHT)
    assert len(upstream.requests) == searches  # later pages come from the 30-minute cache
    assert page["page"]["more"] == 0 and "how" not in page["page"]


def test_without_pages_the_same_window_would_exceed_the_cap(make, monkeypatch):
    # negative sample: the cap means something only if the unpaged answer is over it
    monkeypatch.setattr(query_module, "UNTIL_SHOWN", 10_000)
    found = ask(make(Night(ALL_NIGHT), at="17:50"))
    assert len(found["connections"]) == len(ALL_NIGHT) and size(found) > CAP


def test_an_offset_past_the_window_is_refused_and_a_short_window_has_one_page(make):
    service = make(Night(ALL_NIGHT), at="17:50")
    with pytest.raises(ValueError, match="offset"):
        ask(service, offset=len(ALL_NIGHT))
    with pytest.raises(ValueError, match="offset"):
        ask(service, offset=-1)
    short = asyncio.run(service.query("local", "transit", dict(origin=HBF, destination=AIRPORT, when=local("18:00").isoformat(),
                                                               until="19:00")))
    assert short["page"] == dict(offset=0, shown=8, total=8, more=0)  # one route search of eight, no next page
    # a lookup without until is not paged; an offset sent with it changes nothing
    plain = asyncio.run(service.query("local", "transit", dict(origin=HBF, destination=AIRPORT, when=local("18:00").isoformat(),
                                                               offset=0)))
    assert "page" not in plain and plain["evidence"]["value"]
