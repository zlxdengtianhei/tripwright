"""PR #46 (fix46): a host that has read the official pages gets its must-go opening hours counted at commit, and is
told when accept_unverified is not needed.

What the 33rd replay set showed (fix45 arm, 12 real-host runs): propose said "commit with accept_unverified" before
"verify first", and hosts committed straight away; hours recorded before a plan existed (no target) counted for no
block and the reply did not say so; a quote miss got an excerpt from a holiday sentence instead of the season table;
and a plan with nothing unverified outside was still committed with accept_unverified, since no receipt said either way.

All fixtures use an invented 2027 Graz trip and example.org pages only.
"""
from __future__ import annotations

import asyncio
import time

import httpx
import pytest

from tripwright.providers.pages import PageReader, hours_excerpt
from tripwright.query import UNBOUND_HOURS, QueryRouter
from tripwright.service import Tripwright
from tripwright.storage import Store

BOULDER = "https://felsblock.example.org/oeffnungszeiten"
CABLE = "https://hangbahn.example.org/en/operating-hours"
PAGES = {
    BOULDER: (200, "text/html",
              "<html><body><h1>Felsblock Boulderhalle</h1><p>Bouldern ist jeden Tag von 9.00 bis 23.00 Uhr möglich.</p>"
              "</body></html>"),
    # a one-day exception first, the season table after it: the shape of the page that misled the excerpt
    CABLE: (200, "text/html",
            "<html><body><h1>Hangbahn Hours of Operation</h1>"
            "<p>Maintenance from November 2 to December 25, 2026. On December 24, 2026 the cable car runs from 9:00 a.m. "
            "to 12:00 p.m.; the last round trip that day is at 11:30 a.m., provided the maintenance work is done and the "
            "cable car has reopened before then.</p>"
            "<table><tr><th>Season</th><th>Hours</th><th>Last ascent</th><th>Last descent</th></tr>"
            "<tr><td>January 1 – February 28</td><td>9:00 a.m. – 4:00 p.m.</td><td>3:30 p.m.</td><td>4:00 p.m.</td></tr>"
            "<tr><td>March 1 – April 30</td><td>8:30 a.m. – 5:00 p.m.</td><td>4:30 p.m.</td><td>5:00 p.m.</td></tr>"
            "</table></body></html>"),
}


def _reader(pages: dict) -> tuple[PageReader, httpx.AsyncClient]:
    async def handle(request: httpx.Request) -> httpx.Response:
        status, ctype, body = pages.get(str(request.url), (404, "text/plain", "not found"))
        return httpx.Response(status, headers={"content-type": ctype}, text=body)

    client = httpx.AsyncClient(transport=httpx.MockTransport(handle))
    return PageReader(client=client, check_address=False), client


def _plan(*, flight: bool = False, empty: bool = False) -> dict:
    blocks = [
        dict(id="d1-boulder", start="15:00", end="18:00", kind="visit", place="felsblock", text="Bouldern"),
    ]
    day2 = [dict(id="d2-cable", start="10:00", end="14:00", kind="visit", place="hangbahn", text="Hangbahn hinauf")]
    if flight:
        blocks.insert(0, dict(id="d1-flight", start="07:00", end="09:00", kind="travel", certainty="fixed",
                              text="Flug nach Graz"))
    return dict(
        id="2027-02-graz", title="Graz 2027", start="2027-02-15", end="2027-02-16", timezone="Europe/Vienna",
        areas=["Graz"], people=[dict(id="p1", name="Kim")],
        places=[
            dict(id="felsblock", name="Felsblock Boulderhalle", name_local="Felsblock Boulderhalle Graz", area="Graz",
                 kind="climbing", coords=[47.0700, 15.4200]),
            dict(id="hangbahn", name="Hangbahn", name_local="Hangbahn Graz", area="Graz", kind="cable_car",
                 coords=[47.0800, 15.3800]),
        ],
        days=[dict(date="2027-02-15", title="Ankunft", area="Graz",
                   plans=[] if empty else [dict(name="Main", tracks=[dict(subject=["p1"], blocks=blocks)])]),
              dict(date="2027-02-16", title="Hangbahn", area="Graz",
                   plans=[] if empty else [dict(name="Main", tracks=[dict(subject=["p1"], blocks=day2)])])],
    )


@pytest.fixture
def trip(tmp_path, monkeypatch):
    monkeypatch.setenv("TRIPWRIGHT_NOW", "2027-02-01T10:00:00+01:00")
    monkeypatch.setenv("TRIPWRIGHT_NOW_SET_AT", str(time.time()))
    reader, client = _reader(PAGES)
    store = Store(tmp_path / "fix46.sqlite3")
    service = Tripwright(store, query_router=QueryRouter(store, pages=reader))
    yield service
    service.jobs.stop()
    asyncio.run(client.aclose())
    store.close()


def web(service: Tripwright, **arguments) -> dict:
    return asyncio.run(service.query("alice", "web_evidence", arguments))


def host_commit(service: Tripwright, draft_id: str, **kwargs) -> dict:
    """As the MCP adapter calls it: ask_first follows the user's save mode."""
    return service.commit("alice", draft_id, ask_first=service.asks_first("alice"), **kwargs)


# 1. The real host order, end to end -------------------------------------------------------------------------------

def test_e2e_hours_read_before_the_plan_then_verified_after_propose_commit_without_accept_unverified(trip):
    """Turn 1 records an official hours page with no plan yet; propose leads with verify; the host records each
    block with propose's target (one quote miss, retried from page_excerpt) and commits without accept_unverified."""
    trip.turn("alice", "2027 年 2 月 15 日到 16 日去格拉茨：一定要去 Felsblock 抱石，还想坐 Hangbahn 缆车。营业时间要核。", "t1",
              scenario="plan")
    early = web(trip, type="opening_hours", read_from="page", url=BOULDER,
                quote="Bouldern ist jeden Tag von 9.00 bis 23.00 Uhr möglich", claim="Felsblock opening hours")
    assert early["status"] == "sourced" and early["evidence"]["facts"] == []
    # the reply says the record counts for no block yet, and how to make it count
    assert early["notice"] == UNBOUND_HOURS and "tell_user.verify" in early["notice"]

    t2 = trip.turn("alice", "可以，就按这个方案存好。", "t2", scenario="plan")
    draft = trip.propose("alice", ctx_id=t2["ctx_id"], base_version=0, plan=_plan(), idempotency_key="p1")
    how = draft["tell_user"]["how"]
    assert how.startswith("这次改动新带来 2 条没核的事实。先核再存：这 2 条营业时间都照 verify 逐条记官网证据")
    # verify comes first; accept_unverified=true only as the fallback, after it
    assert how.index("verify") < how.index("accept_unverified=true") and "不必带 accept_unverified" in how
    assert "commit" not in draft  # unverified outside facts: no "commit plainly" line

    calls = {call["arguments"]["target"]["block_id"]: call for call in draft["tell_user"]["verify"]}
    boulder = dict(calls["d1-boulder"]["arguments"], url=BOULDER, quote="Bouldern ist jeden Tag von 9.00 bis 23.00 Uhr möglich")
    assert web(trip, **boulder)["status"] == "sourced"

    cable = dict(calls["d2-cable"]["arguments"], url=CABLE, quote="9:00 a.m. – 4:00 p.m.; last ascent 3:30 p.m. (Jan 1 – Feb 28)")
    missed = web(trip, **cable)
    assert missed["status"] == "unverified" and missed["quote_found"] is False
    # the excerpt is the season row the host needs, not the December holiday sentence
    assert "January 1 – February 28 9:00 a.m. – 4:00 p.m." in missed["page_excerpt"]
    assert "December 24" not in missed["page_excerpt"]
    again = web(trip, **dict(cable, quote="January 1 – February 28 9:00 a.m. – 4:00 p.m."))
    assert again["status"] == "sourced" and again["evidence"]["facts"] == ["opening_hours"]

    version = host_commit(trip, draft["draft_id"])
    assert version["number"] == 1 and version["accept_unverified"] is False
    hours = {check["id"]: check["status"] for check in version["checks"]["checks"] if check["id"].endswith(":opening_hours")}
    assert hours == {"evidence:2027-02-15:d1-boulder:opening_hours": "passed",
                     "evidence:2027-02-16:d2-cable:opening_hours": "passed"}


# 2. propose's steps -----------------------------------------------------------------------------------------------

def test_propose_with_an_unverifiable_flight_says_verify_the_hours_then_commit_with_accept_unverified(trip):
    t = trip.turn("alice", "排格拉茨两天，含固定航班", "t", scenario="plan")
    draft = trip.propose("alice", ctx_id=t["ctx_id"], base_version=0, plan=_plan(flight=True), idempotency_key="p")
    how = draft["tell_user"]["how"]
    assert how.startswith("这次改动新带来 3 条没核的事实。先核再存：其中 2 条营业时间照 verify 逐条记官网证据")
    assert "记完再 commit(draft_id, accept_unverified=true)：其余 1 条目前无工具可核，带着未核存下" in how
    assert how.index("verify") < how.index("accept_unverified=true")
    for call in draft["tell_user"]["verify"]:
        block = call["arguments"]["target"]["block_id"]
        url, quote = ((BOULDER, "Bouldern ist jeden Tag von 9.00 bis 23.00 Uhr möglich") if block == "d1-boulder"
                      else (CABLE, "January 1 – February 28 9:00 a.m. – 4:00 p.m."))
        assert web(trip, **dict(call["arguments"], url=url, quote=quote))["status"] == "sourced"
    # the flight still needs accept_unverified (the gate is unchanged), and only the flight is named
    with pytest.raises(ValueError) as refused:
        host_commit(trip, draft["draft_id"])
    assert "d1-flight" in str(refused.value) and "opening_hours" not in str(refused.value)
    version = host_commit(trip, draft["draft_id"], accept_unverified=True)
    assert all(check["status"] == "passed" for check in version["checks"]["checks"] if check["id"].endswith(":opening_hours"))


def test_propose_in_english_leads_with_verify_too(trip):
    t = trip.turn("alice", "Plan two days in Graz: bouldering at Felsblock and the Hangbahn cable car.", "t", scenario="plan")
    draft = trip.propose("alice", ctx_id=t["ctx_id"], base_version=0, plan=_plan(), idempotency_key="p")
    how = draft["tell_user"]["how"]
    assert how.startswith("This change brings in 2 unverified fact(s). Verify first: record all 2 opening_hours item(s) via verify")
    assert "then commit(draft_id) without accept_unverified" in how and how.index("verify") < how.index("accept_unverified=true")


def test_a_draft_with_no_unverified_outside_fact_says_commit_without_accept_unverified(trip):
    """The 33rd set's two habit runs: a plan of empty days, only plan checks open, committed with accept_unverified."""
    t = trip.turn("alice", "先把格拉茨这两天的框架存下来", "t", scenario="plan")
    draft = trip.propose("alice", ctx_id=t["ctx_id"], base_version=0, plan=_plan(empty=True), idempotency_key="p")
    assert draft["status"] == "proposed" and "tell_user" not in draft
    assert any(check["id"].startswith("empty-day:") for check in draft["checks"]["unverified"])
    assert draft["commit"] == (f"这份草稿没新带来要核的外部事实（营业时间、时刻、天气、票、硬节点）：commit(draft_id='{draft['draft_id']}')，"
                               "不带 accept_unverified；只有核对员报 incomplete 时，照 result 回执的 report.next 带上。"
                               "计划里写着“没核”的（如票价）照常在回答里说。")
    version = host_commit(trip, draft["draft_id"])
    assert version["number"] == 1 and version["accept_unverified"] is False


def test_the_commit_line_is_english_in_an_english_conversation_and_absent_when_facts_are_brought_in(trip):
    t = trip.turn("alice", "Save the frame of the two Graz days for now.", "t", scenario="plan")
    draft = trip.propose("alice", ctx_id=t["ctx_id"], base_version=0, plan=_plan(empty=True), idempotency_key="p")
    assert draft["commit"].startswith("This draft brings in no unverified outside fact") and draft["draft_id"] in draft["commit"]
    t2 = trip.turn("alice", "Now add the bouldering and the cable car.", "t2", scenario="plan")
    filled = trip.propose("alice", ctx_id=t2["ctx_id"], base_version=0, plan=_plan(), idempotency_key="p2")
    assert "commit" not in filled and filled["tell_user"]["verify"]


# 3. The reply to an hours record without a target -----------------------------------------------------------------

def test_unbound_hours_notice_only_for_an_hours_quote_found_on_the_page_with_no_target(trip):
    trip.turn("alice", "格拉茨抱石馆几点开？", "t", scenario="plan")
    found = web(trip, type="opening_hours", read_from="page", url=BOULDER,
                quote="Bouldern ist jeden Tag von 9.00 bis 23.00 Uhr möglich", claim="hours")
    assert found["notice"] == UNBOUND_HOURS
    # the same page and quote again: the stored record comes back with the same advice
    reused = web(trip, type="opening_hours", read_from="page", url=BOULDER,
                 quote="Bouldern ist jeden Tag von 9.00 bis 23.00 Uhr möglich", claim="hours")
    assert reused.get("reused") is True and reused["notice"] == UNBOUND_HOURS
    # a miss keeps the excerpt advice; an unchecked quote and other types keep "Recorded only"
    miss = web(trip, type="opening_hours", read_from="page", url=BOULDER, quote="Open daily 9-23", claim="hours")
    assert "page_excerpt" in miss["notice"]
    unchecked = web(trip, type="opening_hours", read_from="page", url=BOULDER, quote="täglich 9.00 bis 23.00",
                    claim="hours", check_quote=False)
    assert unchecked["notice"].startswith("Recorded only")
    price = web(trip, type="price", read_from="page", url=BOULDER, quote="Felsblock Boulderhalle", claim="entry")
    assert price["quote_found"] is True and price["notice"].startswith("Recorded only")
    # a price whose quote sits inside the stored hours quote comes back as that record (stored_web, unchanged here);
    # the advice is about hours, so it is not given to a price request
    inside = web(trip, type="price", read_from="page", url=BOULDER, quote="Bouldern ist jeden Tag", claim="entry")
    assert inside.get("reused") is True and inside["notice"] != UNBOUND_HOURS


# 4. The excerpt -------------------------------------------------------------------------------------------------

def test_hours_excerpt_takes_the_window_with_most_of_the_quote_times():
    text = ("Maintenance until December 25. On December 24 open from 9:00 a.m. to 12:00 p.m. only, last ride 11:30 a.m., "
            "if the work is finished in time and the line has been tested and approved by the authority. " * 2
            + "Annual overview: January 1 – February 28 9:00 a.m. – 4:00 p.m., last ascent 3:30 p.m.; "
            "March 1 – April 30 8:30 a.m. – 5:00 p.m.")
    excerpt = hours_excerpt(text, "9:00 a.m. – 4:00 p.m., last ascent 3:30 p.m.")
    assert "January 1 – February 28 9:00 a.m. – 4:00 p.m." in excerpt
    # 09:00 and 9.00 are one time: a German page answers an English-style quote
    german = "Kassa ab 8.30 Uhr. " + "Info und Anfahrt, Parkplätze und Bus. " * 6 + "Klettern täglich 9.00 bis 22.00 Uhr."
    assert "9.00 bis 22.00" in hours_excerpt(german, "Climbing daily 09:00-22:00")
    # nothing in common: the first time on the page, as before
    assert hours_excerpt("Open 10:00 to 18:00. Closed Mondays.", "no times here").startswith("Open 10:00 to 18:00")
