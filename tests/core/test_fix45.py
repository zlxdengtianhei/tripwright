"""PR #45 (fix45): smoother opening-hours recording, HTML table/column quote verification,
truthful page URLs on commit and state(view='sync'), and residual asks_page misfire fixes.

All fixtures use invented 2027 Salzburg / Graz / Bern trips only.
"""
from __future__ import annotations

import asyncio
import json
import subprocess
import time
from copy import deepcopy
from pathlib import Path

import httpx
import pytest

from tripwright.checks import check_plan
from tripwright.providers.pages import PageReader, quote_on
from tripwright.query import QueryRouter
from tripwright.repo.workspace import init
from tripwright.service import PAGE_HINT, Tripwright
from tripwright.site.publish import connect as connect_share
from tripwright.storage import Store


def _page_reader(pages: dict[str, tuple[int, str, str]]) -> tuple[PageReader, httpx.AsyncClient]:
    async def handle(request: httpx.Request) -> httpx.Response:
        status, ctype, body = pages.get(str(request.url), (404, "text/plain", "not found"))
        return httpx.Response(status, headers={"content-type": ctype}, text=body)

    client = httpx.AsyncClient(transport=httpx.MockTransport(handle))
    return PageReader(client=client, check_address=False), client


def _salzburg_gym_plan(*, start: str = "10:00", end: str = "12:00", with_booking: bool = False) -> dict:
    block = dict(
        id="d1-gym",
        start=start,
        end=end,
        kind="visit",
        place="nordwand-gym",
    )
    bookings = []
    if with_booking:
        bookings = [dict(
            id="bk-rail",
            date="2027-04-10",
            kind="train",
            what="Graz to Salzburg rail",
            subject=["p1"],
            status="to_book",
            why_now="Compare fares",
            where=["https://rail.example.org"],
        )]
    blocks = [block]
    if with_booking:
        blocks = [
            dict(
                id="d1-rail",
                start="07:30",
                end="09:30",
                kind="travel",
                text="Graz to Salzburg",
                booking="bk-rail",
            ),
            block,
        ]
    return dict(
        id="2027-04-salzburg",
        title="Salzburg Climbing 2027",
        start="2027-04-10",
        end="2027-04-11",
        timezone="Europe/Vienna",
        areas=["Salzburg"],
        people=[dict(id="p1", name="Alex")],
        places=[
            dict(
                id="nordwand-gym",
                name="Nordwand Climbing Gym",
                name_local="Nordwand Kletterzentrum, Bergstraße 5, Salzburg",
                aliases=["NW Boulder"],
                area="Salzburg",
                kind="climbing",
                coords=[47.8095, 13.0550],
            ),
            dict(
                id="alpine-museum",
                name="Alpine Museum",
                name_local="Alpenmuseum Salzburg",
                area="Salzburg",
                kind="museum",
                coords=[47.7985, 13.0470],
            ),
        ],
        bookings=bookings,
        days=[
            dict(
                date="2027-04-10",
                title="Climbing Day",
                area="Salzburg",
                plans=[
                    dict(
                        name="Main",
                        tracks=[dict(subject=["p1"], blocks=blocks)],
                    )
                ],
            )
        ],
    )


# ======================================================================================
# 1. Opening-hours walls: place consistency, omitted draft_id, and pre-propose staging
# ======================================================================================

def test_e2e_opening_hours_with_consistent_place_and_omitted_draft_id_commits_cleanly(tmp_path, monkeypatch):
    """Real host sequence: propose (unverified) -> web_evidence(opening_hours) with matching place
    and omitted draft_id -> commit without accept_unverified succeeds."""
    monkeypatch.setenv("TRIPWRIGHT_NOW", "2027-04-08T10:00:00+02:00")
    monkeypatch.setenv("TRIPWRIGHT_NOW_SET_AT", str(time.time()))
    reader, client = _page_reader({
        "https://nordwand.example.org/hours": (
            200, "text/html",
            "<html><body><table><tr><th>Facility</th><th>Mo - Fr</th><th>Sa - So</th></tr>"
            "<tr><td>Climbing</td><td>09:00 - 22:00</td><td>10:00 - 20:00</td></tr></table></body></html>",
        ),
    })
    store = Store(tmp_path / "e2e_place_draft.sqlite3")
    service = Tripwright(store, query_router=QueryRouter(store, pages=reader))
    try:
        t0 = service.turn("alice", "帮我安排 2027-04-10 萨尔茨堡攀岩行程", "t0", scenario="plan")
        d0 = service.propose("alice", ctx_id=t0["ctx_id"], base_version=0, plan=_salzburg_gym_plan(), idempotency_key="d0")
        assert any(c["id"] == "evidence:2027-04-10:d1-gym:opening_hours" for c in d0["checks"]["unverified"])
        # propose tell_user.how tells the host to verify opening_hours first and commit without accept_unverified
        assert "verify" in d0["tell_user"]["how"] and "不必带 accept_unverified" in d0["tell_user"]["how"]

        # Host passes place="Salzburg" (area name) AND omits target.draft_id (matching real r31 failures!)
        ev = asyncio.run(service.query("alice", "web_evidence", dict(
            url="https://nordwand.example.org/hours",
            # the page's own order, words left out (a reordered quote misses: tests/core/test_table_quote_order.py)
            quote="Mo - Fr Sa - So: Climbing: 09:00 - 22:00",
            claim="Nordwand Kletterzentrum open 09:00-22:00 on 2027-04-10",
            type="opening_hours",
            read_from="page",
            place="Salzburg",
            target=dict(block_id="d1-gym", date="2027-04-10", fact="opening_hours", place_id="nordwand-gym"),
        )))
        assert ev["status"] == "sourced"
        assert ev["quote_found"] is True and ev["counts_as_checked"] is True
        assert ev["evidence"]["facts"] == ["opening_hours"]
        assert ev["evidence"]["place_id"] == "nordwand-gym"
        assert "without accept_unverified" in ev["notice"]

        # Commit WITHOUT accept_unverified succeeds directly
        v1 = service.commit("alice", d0["draft_id"], "c0", accept_unverified=False, ask_first=True)
        assert v1["number"] == 1 and v1["accept_unverified"] is False
        oh = next(c for c in v1["checks"]["checks"] if c["id"] == "evidence:2027-04-10:d1-gym:opening_hours")
        assert oh["status"] == "passed"
    finally:
        service.jobs.stop()
        asyncio.run(client.aclose())
        store.close()


def test_opening_hours_inconsistent_place_is_rejected_with_reason(tmp_path, monkeypatch):
    monkeypatch.setenv("TRIPWRIGHT_NOW", "2027-04-08T10:00:00+02:00")
    monkeypatch.setenv("TRIPWRIGHT_NOW_SET_AT", str(time.time()))
    reader, client = _page_reader({
        "https://nordwand.example.org/hours": (
            200, "text/html",
            "<html><body><p>Open daily 09:00-22:00.</p></body></html>",
        ),
    })
    store = Store(tmp_path / "bad_place.sqlite3")
    service = Tripwright(store, query_router=QueryRouter(store, pages=reader))
    try:
        t0 = service.turn("alice", "Plan Salzburg climbing.", "t0", scenario="plan")
        d0 = service.propose("alice", ctx_id=t0["ctx_id"], base_version=0, plan=_salzburg_gym_plan(), idempotency_key="d0")
        target = dict(block_id="d1-gym", date="2027-04-10", fact="opening_hours",
                      place_id="nordwand-gym", draft_id=d0["draft_id"])

        # Another place in the plan or another city must be rejected with an explanation
        for bad_place in ("alpine-museum", "Alpine Museum", "Vienna"):
            with pytest.raises(ValueError, match="does not match target place"):
                asyncio.run(service.query("alice", "web_evidence", dict(
                    url="https://nordwand.example.org/hours",
                    quote="Open daily 09:00-22:00.",
                    claim="Nordwand hours",
                    type="opening_hours",
                    read_from="page",
                    place=bad_place,
                    target=target,
                )))

        # Matching place_id, name, alias, or area all succeed
        for ok_place in ("nordwand-gym", "Nordwand Climbing Gym", "NW Boulder", "Salzburg"):
            res = asyncio.run(service.query("alice", "web_evidence", dict(
                url="https://nordwand.example.org/hours",
                quote="Open daily 09:00-22:00.",
                claim="Nordwand hours",
                type="opening_hours",
                read_from="page",
                place=ok_place,
                target=target,
            )))
            assert res["status"] == "sourced" and res["evidence"]["place_id"] == "nordwand-gym"
    finally:
        service.jobs.stop()
        asyncio.run(client.aclose())
        store.close()


def test_pre_propose_opening_hours_stages_and_binds_without_relaxing_gates(tmp_path, monkeypatch):
    """Recording opening_hours with target BEFORE propose stages it, binds on first matching
    propose so commit passes without accept_unverified, and still invalidates on move/wrong day/place/snippet."""
    monkeypatch.setenv("TRIPWRIGHT_NOW", "2027-04-08T10:00:00+02:00")
    monkeypatch.setenv("TRIPWRIGHT_NOW_SET_AT", str(time.time()))
    reader, client = _page_reader({
        "https://nordwand.example.org/hours": (
            200, "text/html",
            "<html><body><p>Open Tue-Sun 09:00-21:00.</p></body></html>",
        ),
    })
    store = Store(tmp_path / "pre_propose.sqlite3")
    service = Tripwright(store, query_router=QueryRouter(store, pages=reader))
    try:
        t0 = service.turn("alice", "Plan Salzburg climbing on 2027-04-10.", "t0", scenario="plan")

        # Search snippet before propose is stored as unverified and must NOT verify on propose
        snip = asyncio.run(service.query("alice", "web_evidence", dict(
            url="https://nordwand.example.org/hours",
            quote="Open Tue-Sun 09:00-21:00.",
            claim="Nordwand hours from snippet",
            type="opening_hours",
            read_from="search_snippet",
            target=dict(block_id="d1-gym", date="2027-04-10", fact="opening_hours", place_id="nordwand-gym"),
        )))
        assert snip["status"] == "unverified" and snip["evidence"]["facts"] == []

        # Official page read BEFORE propose (no plan or draft yet!) succeeds and stages
        staged = asyncio.run(service.query("alice", "web_evidence", dict(
            url="https://nordwand.example.org/hours",
            quote="Open Tue-Sun 09:00-21:00.",
            claim="Nordwand Kletterzentrum open 09:00-21:00 on 2027-04-10",
            type="opening_hours",
            read_from="page",
            place="Salzburg",
            target=dict(block_id="d1-gym", date="2027-04-10", fact="opening_hours", place_id="nordwand-gym"),
        )))
        assert staged["status"] == "sourced"
        assert staged["evidence"]["pending_binding"] is True
        assert staged["evidence"]["facts"] == ["opening_hours"]

        # Propose containing d1-gym on 2027-04-10 at nordwand-gym automatically binds & passes
        d0 = service.propose("alice", ctx_id=t0["ctx_id"], base_version=0, plan=_salzburg_gym_plan(), idempotency_key="d0")
        oh0 = next(c for c in d0["checks"]["checks"] if c["id"] == "evidence:2027-04-10:d1-gym:opening_hours")
        assert oh0["status"] == "passed"
        assert not d0.get("tell_user")

        v1 = service.commit("alice", d0["draft_id"], "c0", accept_unverified=False, ask_first=True)
        assert v1["number"] == 1 and v1["accept_unverified"] is False

        # Binding is now pinned to 10:00-12:00: moving d1-gym to 19:00-21:00 MUST NOT pass!
        moved = _salzburg_gym_plan(start="19:00", end="21:00")
        moved_report = check_plan(service.store, "alice", moved, at="2027-04-08T12:00:00+02:00")
        oh_moved = next(c for c in moved_report["checks"] if c["id"] == "evidence:2027-04-10:d1-gym:opening_hours")
        assert oh_moved["status"] == "unverified"
    finally:
        service.jobs.stop()
        asyncio.run(client.aclose())
        store.close()


# ======================================================================================
# 2. HTML table/column quote matching & non-verifiable receipt clarity
# ======================================================================================

def test_quote_on_accepts_html_table_column_joins_and_rejects_fakes():
    # Multi-column HTML layout (headers before values, or sibling label/time columns)
    col_page = (
        "Our opening times Climbing: Bistro: Warm kitchen: "
        "Mo - So: 9.00 to 22.00 Mo - So: 9.00 to 23.00"
    )
    assert quote_on("Climbing: Mo - So: 9.00 to 22.00", col_page) is True

    table_page = (
        "Cableway PeakLine Mon-Fri Sat, Sun + holidays "
        "09:00 - 16:45 09:00 - 16:45 Our cable cars run every 15 minutes."
    )
    # The page's own order with words left out counts; moving headers between the values does not (pr45-review R3,
    # tests/core/test_table_quote_order.py).
    assert quote_on("PeakLine: Mon–Fri Sat, Sun + holidays: 09:00 - 16:45 09:00 - 16:45", table_page) is True
    assert quote_on("PeakLine: Mon–Fri 09:00 - 16:45; Sat, Sun + holidays 09:00 - 16:45", table_page) is False

    season_page = (
        "Jahresübersicht Betriebszeiten Letzte Berg- & Talfahrt Letzte Talfahrt "
        "1. Jänner - 28. Februar 9.00 - 16.00 Uhr 15.30 Uhr 16.00 Uhr"
    )
    # Not the page's own words ("und" for "&", the header moved after the dates): not counted (pr45-review R3,
    # tests/core/test_table_quote_order.py); the host gets page_excerpt and copies the page's words instead.
    assert quote_on(
        "1. Jänner – 28. Februar: 9.00 – 16.00 Uhr; letzte Berg- und Talfahrt 15.30 Uhr; letzte Talfahrt 16.00 Uhr",
        season_page,
    ) is False

    # Negative cases MUST stay False (fake hours, reversed hours, translated English summary, JS-missing, prose rule)
    assert quote_on("Climbing: Mo - So: 9.00 to 23:30", col_page) is False
    assert quote_on("PeakLine: Mon–Fri 16:45 - 09:00", table_page) is False
    german_page = "Öffnungszeiten Flüela Mo - Fr 08:00 - 23:00 Sa - So 10:00 - 20:00"
    assert quote_on("Regular hours (both halls): Mon–Fri 08:00–23:00, Sat–Sun 10:00–20:00", german_page) is False
    assert quote_on("The ferry counter opens 40 minutes after departure.", "The ferry counter closes 40 minutes before departure.") is False

    # Excerpt helper surfaces the verbatim hours snippet when a translated quote misses
    from tripwright.providers.pages import hours_excerpt
    excerpt = hours_excerpt(german_page, "Regular hours: Mon-Fri 08:00-23:00")
    assert excerpt is not None and "08:00 - 23:00" in excerpt


def test_web_evidence_quote_miss_on_opening_hours_returns_page_excerpt(tmp_path, monkeypatch):
    monkeypatch.setenv("TRIPWRIGHT_NOW", "2027-04-08T10:00:00+02:00")
    monkeypatch.setenv("TRIPWRIGHT_NOW_SET_AT", str(time.time()))
    reader, client = _page_reader({
        "https://boulder.example.org/hours": (
            200, "text/html",
            "<html><body><h2>Öffnungszeiten</h2><p>Mo - Fr 08:00 - 23:00</p><p>Sa - So 10:00 - 20:00</p></body></html>",
        ),
    })
    store = Store(tmp_path / "excerpt.sqlite3")
    service = Tripwright(store, query_router=QueryRouter(store, pages=reader))
    try:
        # Route A (PR #48 Beta): a paraphrased quote whose clock times and weekdays match the page
        # adopts the page's verbatim excerpt automatically; a quote with a wrong time still misses with page_excerpt.
        res = asyncio.run(service.query("alice", "web_evidence", dict(
            url="https://boulder.example.org/hours",
            quote="Regular hours: Mon-Fri 08:00-23:00, Sat-Sun 10:00-20:00",
            claim="Open Mon-Fri 08:00-23:00",
            type="opening_hours",
            read_from="page",
        )))
        assert res["status"] == "sourced" and res["quote_found"] is True and res.get("excerpt_adopted") is True
        assert "08:00 - 23:00" in (res.get("page_excerpt") or "")
        missed = asyncio.run(service.query("alice", "web_evidence", dict(
            url="https://boulder.example.org/hours",
            quote="Regular hours: Mon-Fri 08:00-23:30",
            claim="Open Mon-Fri 08:00-23:30",
            type="opening_hours",
            read_from="page",
        )))
        assert missed["status"] == "unverified" and missed["quote_found"] is False
        assert "08:00 - 23:00" in (missed.get("page_excerpt") or "")
        assert "page_excerpt" in missed["notice"]
    finally:
        service.jobs.stop()
        asyncio.run(client.aclose())
        store.close()


def test_propose_tell_user_separates_verifiable_and_non_verifiable_facts(tmp_path, monkeypatch):
    monkeypatch.setenv("TRIPWRIGHT_NOW", "2027-04-08T10:00:00+02:00")
    monkeypatch.setenv("TRIPWRIGHT_NOW_SET_AT", str(time.time()))
    store = Store(tmp_path / "mixed_unv.sqlite3")
    service = Tripwright(store)
    try:
        plan = _salzburg_gym_plan()
        # Add a fixed travel block without transit provider -> non-verifiable timetable alongside verifiable opening_hours
        plan["days"][0]["plans"][0]["tracks"][0]["blocks"].insert(0, dict(
            id="d1-flight", start="07:00", end="09:00", kind="travel", certainty="fixed", text="Flight to Salzburg",
        ))
        t0 = service.turn("alice", "安排萨尔茨堡行程，含固定航班", "t0", scenario="plan")
        d0 = service.propose("alice", ctx_id=t0["ctx_id"], base_version=0, plan=plan, idempotency_key="d0")
        how = d0["tell_user"]["how"]
        # 1 opening_hours verifiable + 1 timetable non-verifiable
        assert "1 条营业时间" in how and "1 条目前无工具可核" in how and "带着未核" in how
    finally:
        service.jobs.stop()
        store.close()


def test_ticket_applicability_pending_bookings_not_blocking_and_bought_tickets_verifiable(tmp_path, monkeypatch):
    """Supplement ⑦: to_buy/to_book/lodging bookings do not block commit on ticket_applicability
    (booking-holder explains why), while bought/booked transport/activity tickets require
    official-page web_evidence(type='rule', target.fact='ticket_applicability') with full gates."""
    monkeypatch.setenv("TRIPWRIGHT_NOW", "2027-04-08T10:00:00+02:00")
    monkeypatch.setenv("TRIPWRIGHT_NOW_SET_AT", str(time.time()))
    reader, client = _page_reader({
        "https://nordwand.example.org/hours": (
            200, "text/html",
            "<html><body><p>Open daily 09:00-22:00.</p></body></html>",
        ),
        "https://rail.example.org/pass-rules": (
            200, "text/html",
            "<html><body><p>Valid on all regional and InterCity trains in Austria on the chosen travel date.</p></body></html>",
        ),
        "https://rail.example.org/empty": (
            200, "text/html",
            "<html><body><p>General FAQ.</p></body></html>",
        ),
    })
    store = Store(tmp_path / "ticket_app.sqlite3")
    service = Tripwright(store, query_router=QueryRouter(store, pages=reader))
    try:
        # Part A: to_buy train + booked lodging attached to blocks -> NO ticket_applicability blocker!
        plan = _salzburg_gym_plan(with_booking=True)
        plan["bookings"][0]["status"] = "to_buy"
        plan["places"].append(dict(
            id="hotel-salzach", name="Hotel Salzach", name_local="Hotel Salzach",
            area="Salzburg", kind="lodging",
        ))
        plan["bookings"].append(dict(
            id="bk-hotel", date="2027-04-10", kind="lodging", what="Hotel Salzach 1 night",
            subject=["p1"], status="booked", place="hotel-salzach", where=["Hotel site"],
        ))
        plan["days"][0]["plans"][0]["tracks"][0]["blocks"].append(dict(
            id="d1-checkin", start="15:00", end="15:30", kind="flex", place="hotel-salzach",
            booking="bk-hotel", text="Check in Hotel Salzach",
        ))
        t0 = service.turn("alice", "Plan Salzburg with to_buy train and booked hotel.", "t0", scenario="plan")
        d0 = service.propose("alice", ctx_id=t0["ctx_id"], base_version=0, plan=plan, idempotency_key="d0")
        unv_ids = [c["id"] for c in d0["checks"]["unverified"]]
        assert not any(":ticket_applicability" in cid for cid in unv_ids), unv_ids
        bh_rail = next(c for c in d0["checks"]["checks"] if c["id"] == "booking-holder:d1-rail")
        assert bh_rail["status"] == "passed" and bh_rail["details"]["ticket_applicability"] == "not_required_yet"
        bh_hotel = next(c for c in d0["checks"]["checks"] if c["id"] == "booking-holder:d1-checkin")
        assert bh_hotel["status"] == "passed" and bh_hotel["details"]["ticket_applicability"] == "not_applicable"

        # Verify only the gym opening_hours -> commit WITHOUT accept_unverified succeeds with bookings still attached!
        oh_rec = d0["tell_user"]["verify"][0]
        asyncio.run(service.query("alice", oh_rec["kind"], dict(
            oh_rec["arguments"],
            url="https://nordwand.example.org/hours",
            quote="Open daily 09:00-22:00.",
            claim="Nordwand open 09:00-22:00",
        )))
        v1 = service.commit("alice", d0["draft_id"], "c0", accept_unverified=False, ask_first=True)
        assert v1["number"] == 1 and v1["accept_unverified"] is False

        # Part B: Once the train ticket is status='bought', ticket_applicability IS required and verifiable via web_evidence
        plan_bought = deepcopy(plan)
        plan_bought["bookings"][0]["status"] = "bought"
        t1 = service.turn("alice", "I bought the train ticket.", "t1", scenario="replan")
        d1 = service.propose("alice", ctx_id=t1["ctx_id"], base_version=1, plan=plan_bought, idempotency_key="d1")
        ta_unv = next(c for c in d1["checks"]["unverified"] if c["id"] == "evidence:2027-04-10:d1-rail:ticket_applicability")
        rec = ta_unv["record"]
        assert rec["kind"] == "web_evidence"
        assert rec["arguments"]["type"] == "rule"
        assert rec["arguments"]["target"] == dict(
            block_id="d1-rail", date="2027-04-10", fact="ticket_applicability", draft_id=d1["draft_id"],
        )
        assert any(v["id"] == ta_unv["id"] for v in d1["tell_user"]["verify"])

        # Negative gates: search_snippet and missing quote must NOT pass ticket_applicability
        snip = asyncio.run(service.query("alice", "web_evidence", dict(
            rec["arguments"], read_from="search_snippet",
            url="https://rail.example.org/pass-rules",
            quote="Valid on all regional and InterCity trains in Austria on the chosen travel date.",
            claim="Ticket valid on chosen date",
        )))
        assert snip["status"] == "unverified" and snip["evidence"]["facts"] == []
        miss = asyncio.run(service.query("alice", "web_evidence", dict(
            rec["arguments"],
            url="https://rail.example.org/empty",
            quote="Valid on all regional and InterCity trains in Austria on the chosen travel date.",
            claim="Ticket valid on chosen date",
        )))
        assert miss["status"] == "unverified" and miss["evidence"]["facts"] == []
        with pytest.raises(ValueError, match="remain unverified"):
            service.commit("alice", d1["draft_id"], "c1-fail", accept_unverified=False)

        # Positive: official page quote verifies ticket_applicability and commit succeeds without accept_unverified
        ok = asyncio.run(service.query("alice", "web_evidence", dict(
            rec["arguments"],
            url="https://rail.example.org/pass-rules",
            quote="Valid on all regional and InterCity trains in Austria on the chosen travel date.",
            claim="Ticket valid on regional and InterCity trains on 2027-04-10",
        )))
        assert ok["status"] == "sourced" and ok["evidence"]["facts"] == ["ticket_applicability"]
        v2 = service.commit("alice", d1["draft_id"], "c1-ok", accept_unverified=False, ask_first=True)
        assert v2["number"] == 2 and v2["accept_unverified"] is False
        ta_passed = next(c for c in v2["checks"]["checks"] if c["id"] == "evidence:2027-04-10:d1-rail:ticket_applicability")
        assert ta_passed["status"] == "passed"
    finally:
        service.jobs.stop()
        asyncio.run(client.aclose())
        store.close()


def test_long_propose_keeps_all_ten_verify_calls_intact_and_commits_cleanly(tmp_path, monkeypatch):
    """Supplement ⑥ + ⑧: On a large multi-day trip (10 venues + many ledger items + to_buy booking)
    whose raw propose exceeds 40,000 chars, fit compacts duplicate checks first and keeps ALL 10
    copyable verify calls intact ahead of checks; verifying all 10 lets commit pass without accept_unverified."""
    from tripwright import fit
    from tripwright.adapters.mcp import create_server

    monkeypatch.setenv("TRIPWRIGHT_NOW", "2027-04-08T10:00:00+02:00")
    monkeypatch.setenv("TRIPWRIGHT_NOW_SET_AT", str(time.time()))

    pages = {}
    places = []
    days = []
    for i in range(10):
        pid = f"venue-{i + 1}"
        url = f"https://venue{i + 1}.example.org/hours"
        pages[url] = (200, "text/html", f"<html><body><p>Venue {i + 1}: Mo - So 09:00 - 20:00</p></body></html>")
        places.append(dict(
            id=pid, name=f"Salzburg Venue {i + 1}", name_local=f"Salzburg Ort {i + 1}",
            area="Salzburg", kind="attraction", coords=[47.80 + i * 0.002, 13.05],
        ))
    for d in range(5):
        day_str = f"2027-04-{10 + d:02d}"
        b1 = dict(id=f"d{d + 1}-b1", start="09:30", end="12:00", kind="visit", place=f"venue-{2 * d + 1}")
        b2 = dict(id=f"d{d + 1}-b2", start="14:00", end="17:00", kind="visit", place=f"venue-{2 * d + 2}", transfer_minutes=20)
        days.append(dict(
            date=day_str, title=f"Day {d + 1}", area="Salzburg",
            plans=[dict(name="Main", tracks=[dict(subject=["p1"], blocks=[b1, b2])])],
        ))
    plan = dict(
        id="2027-04-salzburg-ten",
        title="Salzburg Ten Venues 2027",
        start="2027-04-10",
        end="2027-04-14",
        timezone="Europe/Vienna",
        areas=["Salzburg"],
        people=[dict(id="p1", name="Alex")],
        places=places,
        bookings=[dict(
            id="bk-rail-to-buy", date="2027-04-10", kind="train", what="Graz to Salzburg rail",
            subject=["p1"], status="to_buy", why_now="Check advance fares", where=["https://rail.example.org"],
        )],
        days=days,
    )
    plan["days"][0]["plans"][0]["tracks"][0]["blocks"].insert(0, dict(
        id="d1-rail", start="07:00", end="08:45", kind="travel", text="Graz to Salzburg", booking="bk-rail-to-buy",
    ))

    reader, client = _page_reader(pages)
    store = Store(tmp_path / "ten_venues.sqlite3")
    service = Tripwright(store, query_router=QueryRouter(store, pages=reader))
    try:
        # Record 14 hard natural-language requirements so raw propose exceeds 40,000 chars (like real T-01)
        items = [
            dict(
                kind="constraint", key=f"req-{k}", quote=f"要求{k}：行程轻松不赶路，留足休息与换乘时间。",
                text=f"要求{k}：每天保持轻松节奏，留足休息与换乘缓冲，避免连续高强度奔波。",
                subject=["p1"], strength="must", source=dict(event="this", basis="user_explicit"),
            )
            for k in range(14)
        ]
        turn_text = " ".join(it["quote"] for it in items)
        t0 = service.turn("alice", turn_text, "t0", scenario="plan", record=dict(items=items))
        raw_propose = service.propose("alice", ctx_id=t0["ctx_id"], base_version=0, plan=plan, idempotency_key="d0")
        raw_size = fit.size(raw_propose)
        assert raw_size > fit.TEXT_LIMIT, f"Expected bloated propose > 40000 chars, got {raw_size}"

        fitted = fit.fit("propose", raw_propose)
        fitted_size = fit.size(fitted)
        assert fitted_size <= fit.TEXT_LIMIT
        # Stage-1 compaction keeps ALL 10 copyable verify calls intact right ahead of checks!
        verify_list = fitted["tell_user"]["verify"]
        assert len(verify_list) == 10
        fitted_json = json.dumps(fitted, ensure_ascii=False)
        assert fitted_json.index('"verify"') < fitted_json.index('"checks"')
        assert "possible_contradictions" not in fitted["checks"]

        # Follow every single one of the 10 verify calls verbatim (plus place on odd indices)
        for idx, entry in enumerate(verify_list):
            pid = entry["arguments"]["target"]["place_id"]
            num = int(pid.split("-")[1])
            args = dict(
                entry["arguments"],
                url=f"https://venue{num}.example.org/hours",
                quote=f"Venue {num}: Mo - So 09:00 - 20:00",
                claim=f"Venue {num} open daily 09:00-20:00",
            )
            if idx % 2 == 1:
                args["place"] = "Salzburg"
            res = asyncio.run(service.query("alice", entry["kind"], args))
            assert res["status"] == "sourced" and res["evidence"]["facts"] == ["opening_hours"]

        # Commit WITHOUT accept_unverified succeeds cleanly with to_buy booking still attached!
        v1 = service.commit("alice", raw_propose["draft_id"], "c0", accept_unverified=False, ask_first=True)
        assert v1["number"] == 1 and v1["accept_unverified"] is False
        oh_checks = [c for c in v1["checks"]["checks"] if c["id"].endswith(":opening_hours")]
        assert len(oh_checks) == 10 and all(c["status"] == "passed" for c in oh_checks)
    finally:
        service.jobs.stop()
        asyncio.run(client.aclose())
        store.close()


# ======================================================================================
# 3. Web page URLs on commit receipt & state(view='sync') + truthful PAGE_HINT
# ======================================================================================

def test_commit_and_sync_give_github_page_url_when_github_repo_connected(tmp_path, monkeypatch):
    monkeypatch.setenv("TRIPWRIGHT_NOW", "2027-04-08T10:00:00+02:00")
    monkeypatch.setenv("TRIPWRIGHT_NOW_SET_AT", str(time.time()))
    repo_root = tmp_path / "trip-repo"
    repo = init(repo_root, trip="2027-04-salzburg", timezone="Europe/Vienna", branch="main")
    # Configure origin as a port-443 GitHub SSH URL (same form envconfig uses in production)
    repo.git.run("remote", "add", "origin", "ssh://git@ssh.github.com:443/octo-demo/my-trips-private.git")
    store = Store(repo.state_path)
    service = Tripwright(store, repository=repo)
    try:
        t0 = service.turn("local", "帮我存好计划，再生成一个网页给我", "t0", scenario="plan")
        assert "page.url" in t0["next"] and "trips/<id>/" in t0["next"]
        d0 = service.propose("local", ctx_id=t0["ctx_id"], base_version=0, plan=_salzburg_gym_plan(), idempotency_key="d0")
        v1 = service.commit("local", d0["draft_id"], "c0", accept_unverified=True, wait=0)

        expected_url = "https://github.com/octo-demo/my-trips-private/blob/main/trips/2027-04-salzburg/README.md"
        expected_folder = "https://github.com/octo-demo/my-trips-private/tree/main/trips/2027-04-salzburg"

        # Commit receipt directly gives the clickable GitHub trip page URL + login note
        assert v1["page"]["url"] == expected_url
        assert v1["page"]["repo_folder_url"] == expected_folder
        assert v1["page"]["kind"] == "github_repo"
        assert v1["page"]["requires_login"] is True
        assert "登录 GitHub" in v1["page"]["note"]

        # state(view='sync') returns the exact same page URL
        sync = service.state("local", "sync")
        assert sync["page"]["url"] == expected_url
        assert sync["page"]["kind"] == "github_repo"
        assert sync["page"]["requires_login"] is True
    finally:
        service.committer.stop()
        service.jobs.stop()
        store.close()


def test_commit_and_sync_say_no_web_url_for_local_bare_repo_and_single_db(tmp_path, monkeypatch):
    monkeypatch.setenv("TRIPWRIGHT_NOW", "2027-04-08T10:00:00+02:00")
    monkeypatch.setenv("TRIPWRIGHT_NOW_SET_AT", str(time.time()))

    # Case A: Local bare repo (exact setup of replay4 test containers!)
    bare = tmp_path / "trips.git"
    subprocess.run(["git", "init", "-q", "--bare", "-b", "main", str(bare)], check=True)
    repo = init(tmp_path / "local-mirror", trip="2027-04-salzburg", timezone="Europe/Vienna",
                remote=str(bare), branch="main")
    store = Store(repo.state_path)
    service = Tripwright(store, repository=repo)
    try:
        t0 = service.turn("local", "把计划存下来做一个网页", "t0", scenario="plan")
        d0 = service.propose("local", ctx_id=t0["ctx_id"], base_version=0, plan=_salzburg_gym_plan(), idempotency_key="d0")
        v1 = service.commit("local", d0["draft_id"], "c0", accept_unverified=True, wait=5)
        assert v1["page"]["url"] is None
        assert v1["page"]["kind"] == "none"
        assert "没有网页地址" in v1["page"]["note"] and "计划已存" in v1["page"]["note"]
        assert "别的发页工具" in v1["page"]["note"]

        sync = service.state("local", "sync")
        assert sync["page"]["url"] is None
        assert sync["page"]["kind"] == "none"
        assert "没有网页地址" in sync["page"]["note"]
    finally:
        service.committer.stop()
        service.jobs.stop()
        store.close()

    # Case B: Single-database mode (no repo at all), English
    store2 = Store(tmp_path / "single.sqlite3")
    service2 = Tripwright(store2)
    try:
        t1 = service2.turn("alice", "Save the plan and make a web page for this trip", "t1", scenario="plan")
        assert "page.url" in t1["next"]
        d1 = service2.propose("alice", ctx_id=t1["ctx_id"], base_version=0, plan=_salzburg_gym_plan(), idempotency_key="d1")
        v2 = service2.commit("alice", d1["draft_id"], "c1", accept_unverified=True)
        assert v2["page"]["url"] is None
        assert v2["page"]["kind"] == "none"
        assert "No web page URL" in v2["page"]["note"] and "saved" in v2["page"]["note"]

        sync2 = service2.state("alice", "sync")
        assert sync2["page"]["url"] is None and sync2["page"]["kind"] == "none"
    finally:
        service2.jobs.stop()
        store2.close()


def test_public_share_url_surfaces_in_commit_and_sync_when_published(tmp_path, monkeypatch):
    monkeypatch.setenv("TRIPWRIGHT_NOW", "2027-04-08T10:00:00+02:00")
    monkeypatch.setenv("TRIPWRIGHT_NOW_SET_AT", str(time.time()))
    repo = init(tmp_path / "trip-pub", trip="2027-04-salzburg", timezone="Europe/Vienna", branch="main")
    repo.git.run("remote", "add", "origin", "git@github.com:octo-demo/my-trips-private.git")
    repo.git.run("update-ref", "refs/remotes/origin/main", "HEAD")
    pub_bare = tmp_path / "pub.git"
    subprocess.run(["git", "init", "-q", "--bare", "-b", "main", str(pub_bare)], check=True)
    data_dir = tmp_path / "data"
    connect_share(data_dir, str(pub_bare))
    store = Store(repo.state_path)
    service = Tripwright(store, repository=repo)
    service.committer.publisher.data_dir = data_dir
    try:
        t0 = service.turn("local", "存好计划", "t0", scenario="plan")
        d0 = service.propose("local", ctx_id=t0["ctx_id"], base_version=0, plan=_salzburg_gym_plan(), idempotency_key="d0")
        v1 = service.commit("local", d0["draft_id"], "c0", accept_unverified=True, wait=0)
        # Public repo is connected, user has NOT agreed yet -> ask first (share_page), repo page still given
        assert v1["page"]["kind"] == "github_repo"
        assert v1["page"]["public_repo_connected"] is True
        assert "tell_user" in v1 and "share_page" in v1["tell_user"]

        # Simulate a published public page record in store
        store.put("share", "local", dict(
            id="2027-04-salzburg", trip="2027-04-salzburg", status="published",
            url="https://octo-demo.github.io/public-trips/salzburg-ab/", path="salzburg-ab",
            plan_version=v1["id"], ok=True,
        ))
        sync = service.state("local", "sync")
        assert sync["page"]["kind"] == "public_page"
        assert sync["page"]["url"] == "https://octo-demo.github.io/public-trips/salzburg-ab/"
        assert sync["page"]["requires_login"] is False
        assert sync["page"]["repo_page_url"] == "https://github.com/octo-demo/my-trips-private/blob/main/trips/2027-04-salzburg/README.md"
    finally:
        service.committer.stop()
        service.jobs.stop()
        store.close()
