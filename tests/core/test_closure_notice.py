"""A page that says “closed” is a checked fact of its own.

From two real-host runs: the operator's page said the cable car was closed for the whole month, the quote was on the page, and
the service filed it as “quote not found on the page” because a closure has no opening times; the one fact that changed the
plan was the one reported as unchecked."""
import asyncio

import pytest

from tripwright.genui.bridge import handle_turn
from tripwright.query import QueryRouter
from tripwright.service import Tripwright
from tripwright.storage import Store

from test_trial_fixes9 import _page_reader

CLOSED = "From January 7 through the rest of the month, we will be closed due to a major maintenance project."
URL = "https://cable.example/opening-hours"


@pytest.fixture
def service(tmp_path):
    reader, _ = _page_reader({URL: (200, "text/html", f"<html><body><h1>Cloud Cable</h1><p>{CLOSED}</p><p>Open daily 09:00-21:00 in summer.</p></body></html>")})
    store = Store(tmp_path / "closed.sqlite3")
    made = Tripwright(store, query_router=QueryRouter(store, pages=reader))
    yield made
    made.jobs.stop()
    store.close()


def record(service, **more):
    return asyncio.run(service.query("alice", "web_evidence", dict(
        dict(url=URL, quote=CLOSED, claim="云顶缆车 1 月 7 日到月底停运", type="opening_hours", read_from="page"), **more)))


def test_a_closure_on_the_page_counts_as_checked_and_leads_the_second_message(service):
    turn = handle_turn(service, "alice", "1 月 16 日想坐云顶缆车。", "t")
    asyncio.run(service.query("alice", "web_evidence", dict(url=URL, quote="Open daily 09:00-21:00 in summer.", claim="夏季每天 09:00–21:00",
                                                             type="opening_hours", read_from="page")))
    answer = record(service)
    assert answer["status"] == "sourced" and answer["quote_found"] is True and answer["counts_as_checked"]
    work = service.result("alice", turn["second_part"]["job_id"])["result"]
    assert work["must_include"][0].startswith("关闭：云顶缆车 1 月 7 日到月底停运") and "not_read" not in work
    assert record(service)["status"] == "sourced"  # the same page read again


def test_a_closure_never_stands_in_for_opening_hours(service, plan):
    place = next(block for block in plan["days"][0]["plans"][0]["tracks"][0]["blocks"] if block["kind"] == "visit")
    target = dict(block_id=place["id"], date=plan["days"][0]["date"], fact="opening_hours", place_id=place["place"])
    staged = record(service, target=target)
    assert staged["evidence"]["facts"] == [] and "has to move" in staged["notice"]
    turn = handle_turn(service, "alice", "排第一天。", "t")
    draft = service.propose("alice", ctx_id=turn["ctx_id"], base_version=0, plan=plan)
    still = [check["id"] for check in draft["checks"]["unverified"]]
    assert any(place["id"] in entry and entry.endswith("opening_hours") for entry in still)
    bound = record(service, target=dict(target, draft_id=draft["draft_id"]))
    assert bound["evidence"]["facts"] == []


@pytest.mark.parametrize("quote,closed", [
    (CLOSED, True), ("Wegen Revision geschlossen", True), ("Stengt i januar", True), ("年底前暂停营业", True), ("索道本周停运", True),
    ("Closed on Mondays; Tue-Sun 10:00-17:00", False), ("Open daily 10:00-17:00", False), ("No large bags", False), ("", False)])
def test_what_is_a_closure_notice(quote, closed):
    from tripwright.providers.pages import closure_notice

    assert closure_notice(quote) is closed
