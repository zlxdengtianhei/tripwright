"""PR #48 (Route A + verify denoising): service-side opening-hours & price verification without relaxing gates.

Covers D-89:
  1. Alpha (auto-binding): unbound opening_hours (and price) web_evidence whose quote is on the page and whose place
     matches a planned block binds automatically on propose and commit, respecting each block's date.
  2. Beta (verbatim excerpt adoption): paraphrased/reformatted opening_hours quotes (e.g. 9.00 vs 9:00, Mo-So vs
     Mon-Sun) adopt the page's verbatim hours_excerpt when every claimed clock time is present, weekday pairings do not
     contradict, and the excerpt covers the target date (also fixing pr46-review item 3: sparse season row vs dense
     holiday exception).
  3. Gamma (service self-fetch): background deep_check fetches official URLs carried on unverified places (0 ms added
     to propose, preserving R-23), extracts opening hours (binding them if covering the block's date) and ticket prices,
     and records explicit unavailable reasons for HTTP 429/4xx, JS-only pages, or missing/mismatched-date hours.
  4. Denoise (C half): lodging/check-in blocks, tentative/placeholder venues, and no-place blocks stay out of
     tell_user.verify without relaxing evidence_status, brought_in, or _verifier_gate.

All fixtures use an invented 2027 Graz trip and example.org pages only.
"""
from __future__ import annotations

import asyncio
import time

import httpx
import pytest

from tripwright.providers import pages
from tripwright.providers.pages import PageReader, hours_excerpt, page_text
from tripwright.query import QueryRouter
from tripwright.service import Tripwright
from tripwright.storage import Store

BOULDER = "https://felsblock.example.org/oeffnungszeiten"
BOULDER_PRICES = "https://felsblock.example.org/preisliste"
CABLE = "https://hangbahn.example.org/en/operating-hours"
CABLE_PRICES = "https://hangbahn.example.org/en/prices"
CABLE_PARKING_ONLY = "https://hangbahn.example.org/en/parking-prices"
RATE_LIMITED = "https://gipfelbahn.example.org/en/hours"
JS_ONLY = "https://spa-venue.example.org/hours"
SUMMER_ONLY = "https://sommerlift.example.org/hours"
NO_HOURS = "https://info-only.example.org/about"
SPARSE_VS_DENSE = "https://bergbahn.example.org/hours"
DENSE_ONLY = "https://feiertag.example.org/hours"
WEEKEND_SPLIT = "https://halle-split.example.org/hours"
CLOSED_MONDAY = "https://museum-graz.example.org/hours"
PARKING_ONLY = "https://parkplatz.example.org/gebuehren"
MIXED_PARKING = "https://gemischt.example.org/infos"
TIMETABLE_BARE = "https://gipfel-timetable.example.org/en/timetable"
MON_ONLY = "https://echtbad.example.org/zeiten"
SEASON_WRONG = "https://season-wrong.example.org/zeiten"
EXC_ONLY = "https://exc-only.example.org/zeiten"
MULTI_ROWS = "https://multi-rows.example.org/zeiten"

PAGES = {
    BOULDER: (
        200, "text/html",
        "<html><body><h1>Felsblock Boulderhalle</h1>"
        "<p>Klettern ist jeden Tag von 9.00 bis 23.00 Uhr möglich.</p>"
        "<a href='/preisliste'>Preise</a></body></html>",
    ),
    BOULDER_PRICES: (
        200, "text/html",
        "<html><body><h1>Felsblock Preise</h1>"
        "<p>Einzeleintritt Erwachsene: Tageseintritt 17,00 EUR. Leihschuhe 4,20 EUR.</p>"
        "<a href='/oeffnungszeiten'>Öffnungszeiten</a></body></html>",
    ),
    CABLE: (
        200, "text/html",
        "<html><body><h1>Hangbahn Hours of Operation</h1>"
        "<p>Maintenance from November 2 to December 25, 2026. On December 24, 2026 the cable car runs from 9:00 a.m. "
        "to 12:00 p.m.; the last round trip that day is at 11:30 a.m., provided maintenance is done.</p>"
        "<table><tr><th>Season</th><th>Hours</th><th>Last ascent</th><th>Last descent</th></tr>"
        "<tr><td>January 1 – February 28</td><td>9:00 a.m. – 4:00 p.m.</td><td>3:30 p.m.</td><td>4:00 p.m.</td></tr>"
        "<tr><td>March 1 – April 30</td><td>8:30 a.m. – 5:00 p.m.</td><td>4:30 p.m.</td><td>5:00 p.m.</td></tr>"
        "</table><a href='/en/prices'>Prices</a></body></html>",
    ),
    CABLE_PRICES: (
        200, "text/html",
        "<html><body><h1>Hangbahn Tickets &amp; Prices</h1>"
        "<p>Parking fees: Motorhomes pay 4 EUR from 7:00-19:00 and 25 EUR from 19:00-7:00. "
        "Buses pay 20 EUR from 7:00-19:00.</p>"
        "<table><tr><th>Ticket</th><th>Return</th><th>One way</th></tr>"
        "<tr><td>Adults</td><td>34 EUR</td><td>22 EUR</td></tr></table>"
        "<a href='/en/operating-hours'>Operating Hours</a></body></html>",
    ),
    CABLE_PARKING_ONLY: (
        200, "text/html",
        "<html><body><h1>Tickets &amp; Parking</h1>"
        "<p>Parkgebühren: Für Wohnmobile gelten 4 € von 7:00–19:00 Uhr und 25 € von 19:00–7:00 Uhr.</p>"
        "<p>Erwachsene Berg- und Talfahrt 34 €.</p></body></html>",
    ),
    RATE_LIMITED: (429, "text/plain", "Too Many Requests"),
    JS_ONLY: (
        200, "text/html",
        "<html><head><script src='/app.js'></script></head>"
        "<body><div id='root'></div><noscript>Please enable JavaScript to view this site.</noscript></body></html>",
    ),
    SUMMER_ONLY: (
        200, "text/html",
        "<html><body><h1>Sommerlift Operating Hours</h1>"
        "<p>Summer season: May 1 – October 31, daily 08:30 – 17:30.</p></body></html>",
    ),
    NO_HOURS: (
        200, "text/html",
        "<html><body><h1>About Us</h1>"
        "<p>Founded in 1961 in Graz. Adult ticket 17.00 EUR. Weather 2027-02-15 06:00 - Graz.</p></body></html>",
    ),
    # PR #46 verdict item 3 shape: sparse season row + dense holiday exception sharing both clock times
    SPARSE_VS_DENSE: (
        200, "text/html",
        "<html><body><h1>Bergbahn Operating Hours</h1>"
        "<p>Season table: January 1 – February 28 regular winter operations for upper and lower cable car sections "
        "with scheduled half-hourly departures and weather checks at summit: first ascent 9:00 a.m. and regular "
        "continuous operation until final valley descent at 4:00 p.m.</p>"
        "<p>Special holiday notice: On December 24, 2026 special departures at 9:00 a.m. and 4:00 p.m. only.</p>"
        "</body></html>",
    ),
    DENSE_ONLY: (
        200, "text/html",
        "<html><body><h1>Feiertag Notice</h1>"
        "<p>Special holiday notice: On December 24, 2026 special departures at 9:00 a.m. and 4:00 p.m. only.</p>"
        "</body></html>",
    ),
    WEEKEND_SPLIT: (
        200, "text/html",
        "<html><body><h1>Halle Split Öffnungszeiten</h1>"
        "<p>Mo – Fr 08:00 – 23:00</p><p>Sa – So 10:00 – 20:00</p></body></html>",
    ),
    CLOSED_MONDAY: (
        200, "text/html",
        "<html><body><h1>Museum Graz</h1>"
        "<p>Opening hours: Tue – Sun 09:00 – 18:00. Closed Mondays.</p></body></html>",
    ),
    PARKING_ONLY: (
        200, "text/html",
        "<html><body><h1>Parkplatz Südbahn</h1>"
        "<p>Parkgebühren: Für Autos gelten 7:00 – 19:00 Uhr.</p>"
        "<p>Tagestarif 6 EUR, Nachttarif 12 EUR.</p></body></html>",
    ),
    MIXED_PARKING: (
        200, "text/html",
        "<html><body><h1>Gemischt</h1>"
        "<p>Parkgebühren: 7:00 – 19:00 Uhr, 4 EUR.</p>"
        "<p>Hallenbad täglich 9:00 – 21:00 Uhr.</p></body></html>",
    ),
    TIMETABLE_BARE: (
        200, "text/plain",
        "Gipfelbahn Mon-Fri Sat, Sun + holidays 09:00 - 16:45 09:00 - 16:45 Winter season 20.11.2026 - 25.04.2027",
    ),
    MON_ONLY: (
        200, "text/html",
        "<html><body><h1>Echtbad</h1><p>Mo 9:00 – 18:00 Uhr.</p></body></html>",
    ),
    SEASON_WRONG: (
        200, "text/html",
        "<html><body><h1>Berg2</h1>"
        "<p>Sommersaison 1.6. – 30.9.: täglich 9.00 – 16.00 Uhr.</p></body></html>",
    ),
    EXC_ONLY: (
        200, "text/html",
        "<html><body><h1>Berg</h1>"
        "<p>Heiligabend am 24.12.: 9.00 – 16.00 Uhr.</p>"
        "<p>Sommersaison Juni–August: täglich 8.00 – 18.00 Uhr.</p></body></html>",
    ),
    MULTI_ROWS: (
        200, "text/html",
        "<html><body><h1>Schneealm</h1>"
        "<p>Parkgebühren: 9.00 – 16.00 Uhr, 5 EUR.</p>"
        "<p>Heiligabend am 24.12.: 9.00 – 16.00 Uhr.</p>"
        "<p>Wintersaison 1.12. – 31.3.: täglich 9.00 – 16.00 Uhr.</p></body></html>",
    ),
}


def _reader(pages: dict, *, calls: list[str] | None = None) -> tuple[PageReader, httpx.AsyncClient]:
    async def handle(request: httpx.Request) -> httpx.Response:
        url = str(request.url)
        if calls is not None:
            calls.append(url)
        status, ctype, body = pages.get(url, (404, "text/plain", "not found"))
        return httpx.Response(status, headers={"content-type": ctype}, text=body)

    client = httpx.AsyncClient(transport=httpx.MockTransport(handle))
    return PageReader(client=client, check_address=False), client


def _plan(*, boulder_extra: dict | None = None, cable_extra: dict | None = None,
          extra_places: list[dict] | None = None, extra_day1_blocks: list[dict] | None = None,
          extra_day2_blocks: list[dict] | None = None) -> dict:
    boulder = dict(
        id="felsblock", name="Felsblock Boulderhalle", name_local="Felsblock Boulderhalle Graz",
        area="Graz", kind="climbing", coords=[47.0700, 15.4200], **(boulder_extra or {}),
    )
    cable = dict(
        id="hangbahn", name="Hangbahn", name_local="Hangbahn Graz",
        area="Graz", kind="cable_car", coords=[47.0800, 15.3800], **(cable_extra or {}),
    )
    day1_blocks = [
        dict(id="d1-boulder", start="15:00", end="18:00", kind="visit", place="felsblock", text="Bouldern"),
        *(extra_day1_blocks or []),
    ]
    day2_blocks = [
        dict(id="d2-cable", start="10:00", end="14:00", kind="visit", place="hangbahn", text="Hangbahn hinauf"),
        *(extra_day2_blocks or []),
    ]
    return dict(
        id="2027-02-graz", title="Graz 2027", start="2027-02-15", end="2027-02-16", timezone="Europe/Vienna",
        areas=["Graz"], people=[dict(id="p1", name="Kim")],
        places=[boulder, cable, *(extra_places or [])],
        days=[
            dict(date="2027-02-15", title="Tag 1", area="Graz",
                 plans=[dict(name="Main", tracks=[dict(subject=["p1"], blocks=day1_blocks)])]),
            dict(date="2027-02-16", title="Tag 2", area="Graz",
                 plans=[dict(name="Main", tracks=[dict(subject=["p1"], blocks=day2_blocks)])]),
        ],
    )


@pytest.fixture
def env(tmp_path, monkeypatch):
    monkeypatch.setenv("TRIPWRIGHT_NOW", "2027-02-01T10:00:00+01:00")
    monkeypatch.setenv("TRIPWRIGHT_NOW_SET_AT", str(time.time()))
    fetched: list[str] = []
    reader, client = _reader(PAGES, calls=fetched)
    store = Store(tmp_path / "routea48.sqlite3")
    service = Tripwright(store, query_router=QueryRouter(store, pages=reader))
    yield service, fetched
    service.jobs.stop()
    asyncio.run(client.aclose())
    store.close()


def web(service: Tripwright, **arguments) -> dict:
    return asyncio.run(service.query("alice", "web_evidence", arguments))


def host_commit(service: Tripwright, draft_id: str, **kwargs) -> dict:
    return service.commit("alice", draft_id, ask_first=service.asks_first("alice"), **kwargs)


# 1. Alpha: auto-binding unbound opening_hours & price evidence ------------------------------------------------------

def test_alpha_unbound_hours_with_place_or_hours_source_autobinds_on_propose(env):
    trip, _ = env
    trip.turn("alice", "2027-02-15 到 16 去格拉茨，必去 Felsblock 抱石和 Hangbahn 缆车。", "t1", scenario="plan")
    # 1) Recorded without target, with place name
    r1 = web(trip, type="opening_hours", read_from="page", url=BOULDER, place="Felsblock Boulderhalle",
             quote="Klettern ist jeden Tag von 9.00 bis 23.00 Uhr möglich", claim="Felsblock daily 9-23")
    assert r1["status"] == "sourced" and r1["quote_found"] is True
    # 2) Recorded without target AND without place, linked later via place.hours_source.evidence_id
    r2 = web(trip, type="opening_hours", read_from="page", url=CABLE,
             quote="January 1 – February 28 9:00 a.m. – 4:00 p.m.", claim="Hangbahn winter hours")
    assert r2["status"] == "sourced" and r2["quote_found"] is True

    t2 = trip.turn("alice", "按这个方案存好。", "t2", scenario="plan")
    plan = _plan(cable_extra=dict(hours_source=dict(url=CABLE, evidence_id=r2["evidence"]["id"])))
    draft = trip.propose("alice", ctx_id=t2["ctx_id"], base_version=0, plan=plan, idempotency_key="p1")
    hours = {c["id"]: c["status"] for c in draft["checks"]["checks"] if c["id"].endswith(":opening_hours")}
    assert hours == {
        "evidence:2027-02-15:d1-boulder:opening_hours": "passed",
        "evidence:2027-02-16:d2-cable:opening_hours": "passed",
    }
    assert "tell_user" not in draft
    version = host_commit(trip, draft["draft_id"])
    assert version["number"] == 1 and version["accept_unverified"] is False


def test_alpha_unbound_hours_recorded_after_propose_autobinds_on_commit(env):
    trip, _ = env
    t1 = trip.turn("alice", "排格拉茨两天，去 Felsblock 和 Hangbahn。", "t1", scenario="plan")
    draft = trip.propose("alice", ctx_id=t1["ctx_id"], base_version=0, plan=_plan(), idempotency_key="p1")
    assert len(draft["tell_user"]["verify"]) == 2

    # Host records official hours WITHOUT target after propose
    assert web(trip, type="opening_hours", read_from="page", url=BOULDER, place="Felsblock Boulderhalle",
               quote="Klettern ist jeden Tag von 9.00 bis 23.00 Uhr möglich", claim="Felsblock hours")["status"] == "sourced"
    assert web(trip, type="opening_hours", read_from="page", url=CABLE, place="Hangbahn",
               quote="January 1 – February 28 9:00 a.m. – 4:00 p.m.", claim="Hangbahn hours")["status"] == "sourced"

    # Commit without accept_unverified succeeds because commit runs auto-binding before checks
    version = host_commit(trip, draft["draft_id"])
    assert version["number"] == 1 and version["accept_unverified"] is False
    hours = {c["id"]: c["status"] for c in version["checks"]["checks"] if c["id"].endswith(":opening_hours")}
    assert hours == {
        "evidence:2027-02-15:d1-boulder:opening_hours": "passed",
        "evidence:2027-02-16:d2-cable:opening_hours": "passed",
    }


def test_alpha_unbound_price_with_place_binds_place_id(env):
    trip, _ = env
    t1 = trip.turn("alice", "查一下 Felsblock 票价并排进计划。", "t1", scenario="plan")
    rec = web(trip, type="price", read_from="page", url=BOULDER_PRICES, place="Felsblock Boulderhalle",
              quote="Tageseintritt 17,00 EUR", claim="Felsblock adult day pass 17 EUR")
    assert rec["status"] == "sourced" and rec["quote_found"] is True
    trip.propose("alice", ctx_id=t1["ctx_id"], base_version=0, plan=_plan(), idempotency_key="p1")
    bound_prices = [
        e for e in trip.store.all("evidence", "alice")
        if e.get("type") == "price" and e.get("place_id") == "felsblock" and "price" in (e.get("facts") or [])
    ]
    assert bound_prices


def test_alpha_negative_ambiguous_city_place_does_not_autobind(env):
    trip, _ = env
    t1 = trip.turn("alice", "排格拉茨两天。", "t1", scenario="plan")
    # "Graz" matches BOTH felsblock and hangbahn -> ambiguous city, must NOT auto-bind to either
    rec = web(trip, type="opening_hours", read_from="page", url=BOULDER, place="Graz",
              quote="Klettern ist jeden Tag von 9.00 bis 23.00 Uhr möglich", claim="Graz climbing")
    assert rec["status"] == "sourced"
    draft = trip.propose("alice", ctx_id=t1["ctx_id"], base_version=0, plan=_plan(), idempotency_key="p1")
    unv = {c["id"] for c in draft["checks"]["unverified"]}
    assert "evidence:2027-02-15:d1-boulder:opening_hours" in unv
    assert "evidence:2027-02-16:d2-cable:opening_hours" in unv


# 2. Beta: paraphrased / reformatted quotes + PR #46 verdict item 3 --------------------------------------------------

SUNDAY_CLOSED = "Not open on Sundays. Open 9.00 to 22.00"


@pytest.mark.parametrize("quote, text", [
    ("Sundays: 09:00-17:00", "Except Sundays: 09:00-17:00"),
    ("Sundays: 09:00-17:00", "Not open on Sundays: 09:00-17:00"),
    ("Sonntag: 09:00-17:00", "Außer Sonntag: 09:00-17:00"),
    ("Sundays: 09:00-17:00", "Except Sundays: 09:00 - 17:00"),
    ("Sundays: 09:00-17:00", "Except Sundays: 09:00-17:00; Closed Sundays: 09:00-17:00"),
    ("Sundays: 09:00-17:00", "Except Sundays:\n09:00-17:00"),
])
def test_hours_quote_cannot_drop_a_leading_exception(quote, text):
    assert not pages.quote_on(quote, text)


@pytest.mark.parametrize("word", ["keinen", "keinem", "keiner", "keines"])
def test_hours_table_cannot_skip_inflected_negation(word):
    assert not pages.quote_on("Sonntag: 9.00 bis 22.00", f"Am Sonntag {word} Betrieb. Mo-Sa: 9.00 bis 22.00")


@pytest.mark.parametrize("end", ["\n", "\r\n", "\r"])
def test_hours_table_starts_a_new_clause_on_a_new_line(end):
    text = f"Not open on Sundays{end}Climbing: Bistro: Mo - Sa: 9.00 to 22.00"
    assert pages.quote_on("Climbing: Mo - Sa: 9.00 to 22.00", text)


@pytest.mark.parametrize("quote, text", [
    ("Closed on Sundays: 09:00-17:00", "Closed on Sundays: 09:00-17:00"),
    ("Sundays", "Except Sundays"),
    ("Open 9.00 to 22.00", SUNDAY_CLOSED),
    ("9.00 to 22.00", SUNDAY_CLOSED),
    ("Open 09:00-17:00", "Open 09:00-17:00 (closed Sundays)"),
    ("Open 09:00-17:00", "Not Open 09:00-17:00\nOpen 09:00-17:00"),
    ("Mo - Fr 08:00 - 23:00", "Mo - Fr\n08:00 - 23:00"),
    ("Mo-Fr 08:00-23:00", "Closed Sundays\nMo - Fr\n08:00 - 23:00"),
])
def test_hours_controls_preserve_honest_quotes(quote, text):
    assert pages.quote_on(quote, text)


def test_hours_controls_do_not_join_sunday_to_the_next_line():
    assert not pages.quote_on("Sundays: 9.00 to 22.00", "Not open on Sundays\nOpen 9.00 to 22.00")


@pytest.mark.parametrize("text", [
    "Sundays: closed", "Sonntags: geschlossen", "Nicht geöffnet am Sonntag", "Nicht geoeffnet an Sonntag",
    "Except Sundays", "Außer Sonntag", "Ausser Sonntag", "Fermé le Sunday", "Fermées les Sundays",
    "Sauf Sunday", "Sunday: chiuso", "Sunday: stängd", "Sunday: cerrado", "Sunday: gesloten",
])
def test_hours_recognize_closed_weekdays(text):
    assert pages._extract_weekdays(text) == (set(), {6})


@pytest.mark.parametrize("text", [SUNDAY_CLOSED, "Except Sundays: 09:00-17:00"])
def test_hours_segments_exclude_closed_sundays(text):
    assert not pages.valid_hours_segments(text, "2027-04-11")


@pytest.mark.parametrize("quote, day", [("Sundays: 9:00-22:00", None), ("Open 9:00-22:00", "2027-04-11")])
def test_hours_adoption_explains_the_weekday_conflict(quote, day):
    ok, reason = pages.can_adopt_hours_excerpt(quote, SUNDAY_CLOSED, target_date=day)
    assert not ok and "closed" in reason


@pytest.mark.parametrize("text, quote, day, expected", [
    (SUNDAY_CLOSED, "Sundays: 9.00 to 22.00", None, False),
    (SUNDAY_CLOSED, "Sundays: 9.00 to 22.00", "2027-04-11", False),
    ("Except Sundays: 09:00-17:00", "Sundays: 09:00-17:00", "2027-04-11", False),
    (SUNDAY_CLOSED, "Open 9.00 to 22.00", "2027-04-10", True),
])
def test_hours_web_evidence_respects_closures(env, monkeypatch, text, quote, day, expected):
    trip, fetched = env
    monkeypatch.setitem(PAGES, BOULDER, (200, "text/plain", text))
    trip.turn("alice", "Check the climbing hall hours.", "t1", scenario="plan")
    result = web(trip, type="opening_hours", read_from="page", url=BOULDER, place="Felsblock",
                 quote=quote, claim=quote, **({"date": day} if day else {}))
    assert BOULDER in fetched
    assert result["status"] == ("sourced" if expected else "unverified")
    assert result["counts_as_checked"] is expected


def test_beta_paraphrased_hours_adopts_verbatim_page_excerpt_and_commits_plainly(env):
    trip, _ = env
    t1 = trip.turn("alice", "排格拉茨两天。", "t1", scenario="plan")
    draft = trip.propose("alice", ctx_id=t1["ctx_id"], base_version=0, plan=_plan(), idempotency_key="p1")
    calls = {c["arguments"]["target"]["block_id"]: c["arguments"] for c in draft["tell_user"]["verify"]}

    # Paraphrased English against German page (9:00-23:00 vs 9.00 bis 23.00 Uhr)
    b = web(trip, **dict(calls["d1-boulder"], url=BOULDER, quote="Mon-Sun 9:00-23:00"))
    assert b["status"] == "sourced" and b["quote_found"] is True and b.get("excerpt_adopted") is True
    assert "9.00 bis 23.00" in b["evidence"]["quote"]

    # Reformatted season hours against table page (Jan 1 - Feb 28 for 2027-02-16)
    c = web(trip, **dict(calls["d2-cable"], url=CABLE,
                         quote="9:00 a.m. – 4:00 p.m.; last ascent 3:30 p.m. (Jan 1 – Feb 28)"))
    assert c["status"] == "sourced" and c["quote_found"] is True and c.get("excerpt_adopted") is True
    assert "January 1 – February 28" in c["evidence"]["quote"]
    assert "December 24" not in c["evidence"]["quote"]

    version = host_commit(trip, draft["draft_id"])
    assert version["number"] == 1 and version["accept_unverified"] is False


def test_beta_pr46_verdict_3_sparse_season_row_beats_dense_holiday_exception(env):
    trip, _ = env
    # Direct excerpt test: sparse Jan-Feb row must beat dense Dec 24 exception when target_date is 2027-02-16
    excerpt = hours_excerpt(page_text(PAGES[SPARSE_VS_DENSE][2], "text/html"), "9:00 a.m. – 4:00 p.m.", target_date="2027-02-16")
    assert excerpt is not None and "January 1 – February 28" in excerpt and "December 24" not in excerpt

    # End-to-end: on DENSE_ONLY (only Dec 24 holiday on the page), 2027-02-16 MUST stay unverified
    t1 = trip.turn("alice", "排格拉茨两天。", "t1", scenario="plan")
    draft = trip.propose("alice", ctx_id=t1["ctx_id"], base_version=0, plan=_plan(), idempotency_key="p1")
    calls = {c["arguments"]["target"]["block_id"]: c["arguments"] for c in draft["tell_user"]["verify"]}
    bad = web(trip, **dict(calls["d2-cable"], url=DENSE_ONLY, quote="9:00 a.m. – 4:00 p.m."))
    assert bad["status"] == "unverified" and bad["quote_found"] is False and not bad["evidence"]["facts"]


# 3. Gamma: service self-fetch in deep_check (hours, price, and unavailable reasons) ---------------------------------

def test_gamma_deep_check_fetches_official_urls_binds_hours_extracts_price_and_keeps_propose_fast(env):
    trip, fetched = env
    t1 = trip.turn("alice", "安排格拉茨两天，两个景点都有官网链接。", "t1", scenario="plan")
    # boulder has links=[BOULDER] (links to /preisliste); cable has price.source=CABLE_PRICES (with parking noise + link to /en/operating-hours)
    plan = _plan(
        boulder_extra=dict(links=[BOULDER]),
        cable_extra=dict(price=dict(amount=34, currency="EUR", source=CABLE_PRICES)),
    )
    draft = trip.propose("alice", ctx_id=t1["ctx_id"], base_version=0, plan=plan, idempotency_key="p1")
    # R-23 latency guard: propose itself MUST NOT perform network page fetches
    assert fetched == []
    assert draft.get("auto_check") and draft["auto_check"]["job_id"] == draft["job_id"]

    # Background deep_check runs and fetches pages
    assert trip.jobs.run_once("alice") is True
    assert BOULDER in fetched and CABLE_PRICES in fetched and CABLE in fetched

    res = trip.result("alice", draft["job_id"])
    assert res["status"] == "completed" and res["result"]["verdict"] == "passed"
    pack = trip.state("alice", view="pack", draft_id=draft["draft_id"])
    page_checks = pack.get("page_checks") or []
    by_block = {item["target"]["block_id"]: item for item in page_checks if item.get("fact") == "opening_hours"}
    assert by_block["d1-boulder"]["status"] == "sourced" and "9.00 bis 23.00" in by_block["d1-boulder"]["quote"]
    assert by_block["d2-cable"]["status"] == "sourced" and "January 1 – February 28" in by_block["d2-cable"]["quote"]
    # Must NOT have mistaken parking hours 7:00-19:00 for cable car opening hours!
    assert "7:00" not in by_block["d2-cable"]["quote"]
    # Ticket prices extracted too
    assert "17,00 EUR" in (by_block["d1-boulder"].get("price_excerpt") or "")
    assert "34 EUR" in (by_block["d2-cable"].get("price_excerpt") or "")

    # Plain commit without accept_unverified succeeds now that deep_check bound both blocks
    version = host_commit(trip, draft["draft_id"])
    assert version["number"] == 1 and version["accept_unverified"] is False
    hours = {c["id"]: c["status"] for c in version["checks"]["checks"] if c["id"].endswith(":opening_hours")}
    assert hours == {
        "evidence:2027-02-15:d1-boulder:opening_hours": "passed",
        "evidence:2027-02-16:d2-cable:opening_hours": "passed",
    }


def test_gamma_unavailable_429_js_wrong_season_parking_only_and_ota_links_never_pass(env):
    trip, fetched = env
    t1 = trip.turn("alice", "安排包含多个不可读官网的行程。", "t1", scenario="plan")
    plan = dict(
        id="2027-02-graz", title="Graz 2027", start="2027-02-15", end="2027-02-16", timezone="Europe/Vienna",
        areas=["Graz"], people=[dict(id="p1", name="Kim")],
        places=[
            dict(id="p-429", name="Gipfelbahn", name_local="Gipfelbahn", area="Graz", kind="cable_car",
                 links=[RATE_LIMITED]),
            dict(id="p-js", name="SPA Venue", name_local="SPA Venue", area="Graz", kind="museum",
                 links=[JS_ONLY]),
            dict(id="p-summer", name="Sommerlift", name_local="Sommerlift", area="Graz", kind="cable_car",
                 links=[SUMMER_ONLY]),
            dict(id="p-parking", name="Parkbahn", name_local="Parkbahn", area="Graz", kind="cable_car",
                 links=[CABLE_PARKING_ONLY]),
            dict(id="p-ota", name="OTA Place", name_local="OTA Place", area="Graz", kind="sight",
                 links=["https://www.booking.com/attraction/at/example.html", "https://www.skyscanner.net/x"]),
        ],
        days=[
            dict(date="2027-02-15", title="Tag 1", area="Graz", plans=[dict(name="Main", tracks=[dict(subject=["p1"], blocks=[
                dict(id="b-429", start="09:00", end="11:00", kind="visit", place="p-429", text="Gipfelbahn"),
                dict(id="b-js", start="12:00", end="14:00", kind="visit", place="p-js", text="SPA Venue"),
                dict(id="b-summer", start="15:00", end="17:00", kind="visit", place="p-summer", text="Sommerlift"),
            ])])]),
            dict(date="2027-02-16", title="Tag 2", area="Graz", plans=[dict(name="Main", tracks=[dict(subject=["p1"], blocks=[
                dict(id="b-parking", start="09:00", end="11:00", kind="visit", place="p-parking", text="Parkbahn"),
                dict(id="b-ota", start="12:00", end="14:00", kind="visit", place="p-ota", text="OTA Place"),
            ])])]),
        ],
    )
    draft = trip.propose("alice", ctx_id=t1["ctx_id"], base_version=0, plan=plan, idempotency_key="p-unavail")
    assert trip.jobs.run_once("alice") is True
    # OTA/aggregator links must never be fetched
    assert not any("booking.com" in u or "skyscanner.net" in u for u in fetched)

    res = trip.result("alice", draft["job_id"])
    assert res["status"] == "completed" and res["result"]["verdict"] == "incomplete"
    pack = trip.state("alice", view="pack", draft_id=draft["draft_id"])
    notes = {n["target"]["block_id"]: n for n in (pack.get("page_checks") or []) if n.get("fact") == "opening_hours"}
    assert notes["b-429"]["status"] == "unavailable" and "429" in notes["b-429"]["reason"]
    assert notes["b-js"]["status"] == "unavailable" and "script" in notes["b-js"]["reason"].lower()
    assert notes["b-summer"]["status"] == "unavailable"
    assert notes["b-parking"]["status"] == "unavailable"
    # None of the 5 blocks may pass; plain commit MUST still be refused
    with pytest.raises(ValueError, match="Not saved yet"):
        host_commit(trip, draft["draft_id"])


# 4. Denoise (C half): hotel check-in, tentative/placeholder, no-place excluded from tell_user.verify ----------------

def test_denoise_filters_lodging_placeholder_and_no_place_from_verify_without_relaxing_gate(env):
    trip, _ = env
    t1 = trip.turn("alice", "安排格拉茨两天，含酒店入住、待定雪场和晚饭。", "t1", scenario="plan")
    plan = _plan(
        extra_places=[
            dict(id="hotel-berg", name="Hotel Berg", name_local="Hotel Berg Graz", area="Graz", kind="lodging"),
            dict(id="ski-tbd", name="初学者雪场（待定）", name_local="初学者雪场（待定）", area="Graz", kind="activity"),
            dict(id="ski-choice", name="雪场（A 或 B）", name_local="雪场（A 或 B）", area="Graz", kind="activity"),
        ],
        extra_day1_blocks=[
            dict(id="d1-checkin", start="14:00", end="14:30", kind="visit", place="hotel-berg", text="入住 Hotel Berg"),
            dict(id="d1-dinner", start="19:00", end="20:30", kind="meal", text="老城附近晚饭"),
        ],
        extra_day2_blocks=[
            dict(id="d2-ski-tbd", start="14:30", end="16:30", kind="visit", place="ski-tbd", text="单板初学"),
            dict(id="d2-ski-choice", start="16:45", end="18:00", kind="visit", place="ski-choice", text="单板练习"),
        ],
    )
    draft = trip.propose("alice", ctx_id=t1["ctx_id"], base_version=0, plan=plan, idempotency_key="p-denoise")
    verify_blocks = {v["arguments"]["target"]["block_id"] for v in draft["tell_user"]["verify"]}
    assert verify_blocks == {"d1-boulder", "d2-cable"}

    # Gate is NOT relaxed: all 6 opening_hours checks are still in checks.unverified
    unv_ids = {c["id"] for c in draft["checks"]["unverified"]}
    for bid, dt in [("d1-checkin", "2027-02-15"), ("d1-dinner", "2027-02-15"),
                    ("d2-ski-tbd", "2027-02-16"), ("d2-ski-choice", "2027-02-16")]:
        assert f"evidence:{dt}:{bid}:opening_hours" in unv_ids

    # Even after verifying the 2 real venues, plain commit without accept_unverified is STILL refused
    for call in draft["tell_user"]["verify"]:
        bid = call["arguments"]["target"]["block_id"]
        if bid == "d1-boulder":
            assert web(trip, **dict(call["arguments"], url=BOULDER, quote="Klettern ist jeden Tag von 9.00 bis 23.00 Uhr möglich"))["status"] == "sourced"
        else:
            assert web(trip, **dict(call["arguments"], url=CABLE, quote="January 1 – February 28 9:00 a.m. – 4:00 p.m."))["status"] == "sourced"
    with pytest.raises(ValueError, match="Not saved yet"):
        host_commit(trip, draft["draft_id"])


# 5. Negative counterexamples: fake quote, no hours on page, date/season/weekday mismatch ----------------------------

def test_negatives_fake_quote_no_hours_weekday_swap_and_date_mismatch_never_verify(env):
    trip, _ = env
    # 2027-02-15 is Monday, 2027-02-16 is Tuesday
    t1 = trip.turn("alice", "排格拉茨两天。", "t1", scenario="plan")
    draft = trip.propose("alice", ctx_id=t1["ctx_id"], base_version=0, plan=_plan(), idempotency_key="p-neg")
    calls = {c["arguments"]["target"]["block_id"]: c["arguments"] for c in draft["tell_user"]["verify"]}

    # 1) Fabricated closing time not on page (23:30 vs 23:00)
    r_fake = web(trip, **dict(calls["d1-boulder"], url=BOULDER, quote="Open daily 09:00-23:30"))
    assert r_fake["status"] == "unverified" and r_fake["quote_found"] is False

    # 2) Page has NO opening hours (only price 17.00 EUR and weather timestamp 06:00)
    r_no_hrs = web(trip, **dict(calls["d1-boulder"], url=NO_HOURS, quote="Open 06:00-17:00"))
    assert r_no_hrs["status"] == "unverified" and r_no_hrs["quote_found"] is False

    # 3) Weekday/weekend time swap on WEEKEND_SPLIT (Mo-Fr is 08:00-23:00, NOT 10:00-20:00)
    r_swap = web(trip, **dict(calls["d1-boulder"], url=WEEKEND_SPLIT, quote="Mo-Fr 10:00-20:00"))
    assert r_swap["status"] == "unverified" and r_swap["quote_found"] is False

    # 4) Verbatim quote on page, but covers WRONG season (March 1 - April 30 for block on 2027-02-16)
    r_season = web(trip, **dict(calls["d2-cable"], url=CABLE, quote="March 1 – April 30 8:30 a.m. – 5:00 p.m."))
    assert r_season["status"] == "unverified" and r_season["quote_found"] is False

    # 5) Verbatim quote on page, but covers WRONG weekday (Closed Mondays on Monday 2027-02-15)
    r_mon = web(trip, **dict(calls["d1-boulder"], url=CLOSED_MONDAY,
                             quote="Opening hours: Tue – Sun 09:00 – 18:00. Closed Mondays."))
    assert r_mon["status"] == "unverified" and r_mon["quote_found"] is False

    # 6) Verbatim quote on page for weekend only on Tuesday 2027-02-16
    r_wknd = web(trip, **dict(calls["d2-cable"], url=WEEKEND_SPLIT, quote="Sa – So 10:00 – 20:00"))
    assert r_wknd["status"] == "unverified" and r_wknd["quote_found"] is False

    # 7) Unbound wrong-season quote MUST NOT auto-bind on commit either
    r_unbound_wrong = web(trip, type="opening_hours", read_from="page", url=CABLE, place="Hangbahn",
                          quote="March 1 – April 30 8:30 a.m. – 5:00 p.m.", claim="Hangbahn spring hours")
    assert r_unbound_wrong["status"] == "sourced"  # valid as a general page quote, just wrong date for Feb 16
    with pytest.raises(ValueError, match="Not saved yet"):
        host_commit(trip, draft["draft_id"])


# 6. Addendum 1 (D-91 & PR #46 R8): ticket price self-fetch even when hours already verified, & fare/price check ----

def test_gamma_fetches_ticket_price_even_when_opening_hours_already_verified_and_place_has_no_links(env):
    """D-91: host already verified opening_hours via web_evidence (leaving place.links/hours_source empty)
    and omitted ticket prices -> deep_check reuses the verified opening_hours URL, follows the same-origin
    price link, and records verified type='price' evidence."""
    trip, fetched = env
    t1 = trip.turn("alice", "排格拉茨两天。", "t1", scenario="plan")
    # Host pre-records unbound opening_hours for BOTH places without putting URLs on plan.places
    assert web(trip, type="opening_hours", read_from="page", url=BOULDER, place="Felsblock Boulderhalle",
               quote="Klettern ist jeden Tag von 9.00 bis 23.00 Uhr möglich", claim="boulder hours")["status"] == "sourced"
    assert web(trip, type="opening_hours", read_from="page", url=CABLE, place="Hangbahn",
               quote="January 1 – February 28 9:00 a.m. – 4:00 p.m.", claim="cable hours")["status"] == "sourced"
    fetched.clear()

    draft = trip.propose("alice", ctx_id=t1["ctx_id"], base_version=0, plan=_plan(), idempotency_key="p-d91")
    # Both opening_hours already auto-bound, so tell_user is empty, yet auto_check queues price fetch for both!
    assert "tell_user" not in draft
    assert fetched == []
    assert draft.get("auto_check") and {p["place_id"] for p in draft["auto_check"]["places"]} == {"felsblock", "hangbahn"}
    assert all(p["facts"] == ["price"] for p in draft["auto_check"]["places"])

    assert trip.jobs.run_once("alice") is True
    assert BOULDER_PRICES in fetched and CABLE_PRICES in fetched

    pack = trip.state("alice", view="pack", draft_id=draft["draft_id"])
    price_notes = {n["target"]["place_id"]: n for n in (pack.get("page_checks") or []) if n.get("fact") == "price"}
    assert price_notes["felsblock"]["status"] == "sourced" and "17,00 EUR" in price_notes["felsblock"]["quote"]
    assert price_notes["hangbahn"]["status"] == "sourced" and "34 EUR" in price_notes["hangbahn"]["quote"]
    stored_prices = {e["place_id"] for e in trip.store.all("evidence", "alice") if e.get("type") == "price" and e.get("place_id")}
    assert stored_prices == {"felsblock", "hangbahn"}


def test_r8_static_venue_fare_and_price_verify_quote_adopt_paraphrase_and_block_fabrication(env):
    """PR #46 verdict R8: venue ticket prices recorded as type='fare' (or type='price') on a static non-OTA
    page are fetched & checked; paraphrased real prices adopt verbatim page excerpts, fabricated or JS-hidden
    prices are NOT counted as checked, while OTA fare results URLs (Skyscanner) stay unfetched."""
    trip, fetched = env

    # 1. Static venue price recorded as type='fare' with paraphrased real price -> fetched & verified via adoption
    ok_fare = web(trip, type="fare", read_from="page", url=CABLE_PRICES, place="Hangbahn",
                  quote="Adults return 34 EUR", claim="Hangbahn adult return 34 EUR")
    assert ok_fare["status"] == "sourced" and ok_fare["quote_found"] is True and ok_fare.get("excerpt_adopted") is True
    assert "34 EUR" in ok_fare["evidence"]["quote"]

    # 2. Static venue price recorded as type='fare' with FABRICATED price -> rejected (quote_found=False, unverified)!
    fake_fare = web(trip, type="fare", read_from="page", url=CABLE_PRICES, place="Hangbahn",
                    quote="Adults return 99 EUR", claim="Hangbahn adult return 99 EUR")
    assert fake_fare["status"] == "unverified" and fake_fare["quote_found"] is False and fake_fare["counts_as_checked"] is False
    assert fake_fare.get("page_excerpt") and "34 EUR" in fake_fare["page_excerpt"]

    # 3. Static JS-only ticket page recorded as type='fare' -> rejected (quote_found=False, NOT silently counted checked!)
    js_fare = web(trip, type="fare", read_from="page", url=JS_ONLY, place="SPA Venue",
                  quote="All-Inclusive Ticket 19,20 EUR", claim="SPA ticket 19.20 EUR")
    assert js_fare["status"] == "unverified" and js_fare["quote_found"] is False and js_fare["counts_as_checked"] is False

    # 4. Paraphrased type='price' adopts verbatim excerpt; wrong currency (CHF vs EUR) is rejected!
    ok_price = web(trip, type="price", read_from="page", url=BOULDER_PRICES, place="Felsblock Boulderhalle",
                   quote="Day Entry adult €17.00", claim="Felsblock day entry 17 EUR")
    assert ok_price["status"] == "sourced" and ok_price["quote_found"] is True and ok_price.get("excerpt_adopted") is True
    bad_cur = web(trip, type="price", read_from="page", url=BOULDER_PRICES, place="Felsblock Boulderhalle",
                  quote="Day Entry adult CHF 17.00", claim="Felsblock day entry 17 CHF")
    assert bad_cur["status"] == "unverified" and bad_cur["quote_found"] is False

    # 5. OTA/search-results fare URL (Skyscanner) MUST still never be fetched
    fetched.clear()
    ota_fare = web(trip, type="fare", read_from="page",
                   url="https://www.skyscanner.net/transport/flights/lhr/vie/270215/",
                   quote="LHR-VIE 140 EUR", claim="Flight LHR-VIE 140 EUR")
    assert ota_fare["status"] == "sourced" and ota_fare["quote_found"] == "unchecked" and fetched == []


def test_gamma_price_unavailable_reported_explicitly_on_js_only_or_priceless_page(env):
    """D-88 6 + D-91: when opening_hours is verified or fetched, a JS-only or priceless price page produces an
    explicit fact='price', status='unavailable' note with reason."""
    trip, _ = env
    t1 = trip.turn("alice", "排格拉茨一天。", "t1", scenario="plan")
    plan = _plan()
    plan["days"] = plan["days"][:1]
    plan["places"] = [dict(plan["places"][0], links=[CLOSED_MONDAY])]  # has hours text only, NO prices and NO price link
    # Change day 1 to Tuesday 2027-02-16 so CLOSED_MONDAY is open
    plan["days"][0]["date"] = "2027-02-16"
    draft = trip.propose("alice", ctx_id=t1["ctx_id"], base_version=0, plan=plan, idempotency_key="p-noprice")
    assert trip.jobs.run_once("alice") is True
    pack = trip.state("alice", view="pack", draft_id=draft["draft_id"])
    price_notes = [n for n in (pack.get("page_checks") or []) if n.get("fact") == "price"]
    assert len(price_notes) == 1
    assert price_notes[0]["status"] == "unavailable" and "no readable ticket price" in price_notes[0]["reason"].lower()


def test_real_data_edge_cases_parenthesized_weekdays_footer_parking_and_block_text_tentative(env):
    """Regression tests for real 48-cell edge cases:
    1) Parenthesized weekdays after times ('08:00-23:00 (Mo-Fr), 10:00-20:00 (Sa-So)') adopt cleanly;
    2) Footer nav word 'Parking' does not suppress hours extraction;
    3) '待定' in block.text on a real named venue (when only the day is tentative) is NOT denoised away."""
    from tripwright.providers.pages import can_adopt_hours_excerpt, extract_page_hours, hours_excerpt

    # 1. Parenthesized weekdays after times
    page_txt = "Opening hours Fluela Mo – Fr 08:00 – 23:00 Sa – So 10:00 – 20:00 Spezielle Öffnungszeiten Do, 24. Dezember 2026 geschlossen"
    ex = hours_excerpt(page_txt, "Fluela 08:00–23:00 (Mo–Fr), 10:00–20:00 (Sa–So)", target_date="2027-03-05")
    assert ex is not None and "24. Dezember" not in ex
    ok, why = can_adopt_hours_excerpt("Fluela 08:00–23:00 (Mo–Fr), 10:00–20:00 (Sa–So)", ex, target_date="2027-03-05")
    assert ok is True, why

    # 2. Footer nav link 'Parking' does not suppress opening hours extraction
    footer_txt = "Opening Times Mo - So: 9.00 - 22.00 Holiday Christmas 24. & 31. 12.: 9.00 - 14.00 Uhr Imprint Prices Parking Safety"
    ex2 = extract_page_hours(footer_txt, target_date="2027-02-15", place_name="Felsblock")
    assert ex2 is not None and "9.00 - 22.00" in ex2 and "Christmas" not in ex2

    # 3. '待定' inside block.text on a concrete named venue must NOT drop it from tell_user.verify
    trip, _ = env
    t1 = trip.turn("alice", "安排格拉茨两天。", "t1", scenario="plan")
    plan = _plan()
    plan["days"][1]["plans"][0]["tracks"][0]["blocks"][0]["text"] = "Hangbahn 缆车（15日或16日待定）"
    draft = trip.propose("alice", ctx_id=t1["ctx_id"], base_version=0, plan=plan, idempotency_key="p-block-tbd")
    verify_blocks = {v["arguments"]["target"]["block_id"] for v in draft["tell_user"]["verify"]}
    assert "d2-cable" in verify_blocks


# 7. PR #49 review round-2 regressions (A1 unified opening-hours gate & A4 port restriction) ----------------------

def test_a1_parking_hours_never_verify_or_autobind_via_alpha_or_beta(env):
    """PR #49 review A1 (probes P2, P2b, P3): noise veto, hours-context gate, and explicit time-range gate
    apply identically across Alpha, Beta, and Gamma. Parking fee hours never verify or auto-bind."""
    from tripwright.providers.pages import can_adopt_hours_excerpt, hours_text_covers_date

    park_sent = "Parkgebühren: Für Autos gelten 7:00 – 19:00 Uhr."
    park_plain = page_text(PAGES[PARKING_ONLY][2], "text/html")

    # Function-level checks (single gate)
    assert hours_text_covers_date(park_sent, "2027-02-15") is False
    assert hours_text_covers_date("Parking fees 4 EUR 7:00-19:00", "2027-02-15") is False
    assert hours_text_covers_date("7:00 – 19:00 Uhr", "2027-02-15") is False
    assert hours_text_covers_date("Mo 9:00-18:00", "2027-02-15") is True   # Monday
    assert hours_text_covers_date("Mo 9:00-18:00", "2027-02-16") is False  # Tuesday
    assert hours_text_covers_date("Sa – So 10:00 – 20:00", "2027-02-16") is False
    assert hours_text_covers_date("daily 9:00-18:00", "2027-02-16") is True
    assert hours_excerpt(park_plain, "open daily 7:00-19:00", target_date="2027-02-15") is None
    assert can_adopt_hours_excerpt("daily 7:00 – 19:00", park_plain, target_date="2027-02-15")[0] is False

    # End-to-end P2 (Alpha): verbatim parking sentence without target must NOT verify or auto-bind
    trip, _ = env
    t1 = trip.turn("alice", "排格拉茨两天。", "t1", scenario="plan")
    r_park = web(trip, type="opening_hours", read_from="page", url=PARKING_ONLY,
                 place="Hangbahn", quote=park_sent, claim="Hangbahn hours")
    assert r_park["status"] == "unverified" and r_park["quote_found"] is False and r_park["counts_as_checked"] is False

    # Slicing just "7:00 – 19:00 Uhr" out of a parking-only or mixed page must ALSO be rejected
    r_slice1 = web(trip, type="opening_hours", read_from="page", url=PARKING_ONLY,
                   place="Hangbahn", quote="7:00 – 19:00 Uhr", claim="Hangbahn hours slice")
    assert r_slice1["status"] == "unverified" and r_slice1["quote_found"] is False
    r_slice2 = web(trip, type="opening_hours", read_from="page", url=MIXED_PARKING,
                   place="Hangbahn", quote="7:00 – 19:00 Uhr", claim="Hangbahn mixed parking slice")
    assert r_slice2["status"] == "unverified" and r_slice2["quote_found"] is False

    # Defense in depth: even if a pre-existing store record carried the parking quote with quote_found=True,
    # Alpha (bind_unbound_web_evidence) MUST still refuse to bind it.
    from tripwright.evidence import web_record
    seeded = web_record(
        dict(type="opening_hours", read_from="page", url=PARKING_ONLY, place="Hangbahn",
             quote=park_sent, claim="Seeded parking hours"),
        quote_found=True, check="Seeded for defense-in-depth check.",
    )
    trip.store.put("evidence", "alice", seeded, insert=True)

    draft = trip.propose("alice", ctx_id=t1["ctx_id"], base_version=0, plan=_plan(), idempotency_key="p-park")
    hours = {c["id"]: c["status"] for c in draft["checks"]["checks"] if c["id"].endswith(":opening_hours")}
    assert hours["evidence:2027-02-16:d2-cable:opening_hours"] == "unverified"
    with pytest.raises(ValueError, match="Not saved yet"):
        host_commit(trip, draft["draft_id"])

    # End-to-end P2b (Beta): paraphrased parking hours with target must NOT adopt excerpt
    calls = {c["arguments"]["target"]["block_id"]: c["arguments"] for c in draft["tell_user"]["verify"]}
    r_beta = web(trip, **dict(calls["d2-cable"], url=PARKING_ONLY, quote="open daily 7:00-19:00"))
    assert r_beta["status"] == "unverified" and r_beta["quote_found"] is False
    assert not r_beta.get("excerpt_adopted") and r_beta["evidence"]["facts"] == []


def test_a1_bare_single_clock_quote_never_verifies_and_weekday_binds_only_matching_day(env):
    """PR #49 review A1 (fix46-T-01-primed-r2 bare '09:00' regression + probe P4 multi-day weekday check):
    a bare single clock time without an explicit time range never counts as covering a date or verified hours,
    while a weekday-scoped hours quote ('Mo 9:00 – 18:00 Uhr.') binds only on Monday and leaves Tuesday unverified."""
    from tripwright.providers.pages import hours_text_covers_date

    assert hours_text_covers_date("09:00", "2027-02-16") is False
    assert hours_text_covers_date("9:00 a.m.", "2027-02-16") is False

    trip, _ = env
    t1 = trip.turn("alice", "排格拉茨两天。", "t1", scenario="plan")
    draft = trip.propose("alice", ctx_id=t1["ctx_id"], base_version=0, plan=_plan(), idempotency_key="p-bare")
    calls = {c["arguments"]["target"]["block_id"]: c["arguments"] for c in draft["tell_user"]["verify"]}

    # Targeted bare "09:00" (exact shape of fix46-T-01-primed-r2) must NOT verify, and returns usable page_excerpt
    r_bare = web(trip, **dict(calls["d2-cable"], url=TIMETABLE_BARE, quote="09:00"))
    assert r_bare["status"] == "unverified" and r_bare["quote_found"] is False and r_bare["counts_as_checked"] is False
    assert r_bare["evidence"]["facts"] == []
    assert r_bare.get("page_excerpt") and "09:00 - 16:45" in r_bare["page_excerpt"]

    # Unbound bare "09:00" must NOT verify or auto-bind either
    r_bare_u = web(trip, type="opening_hours", read_from="page", url=TIMETABLE_BARE,
                   place="Hangbahn", quote="09:00", claim="Hangbahn opens 09:00")
    assert r_bare_u["status"] == "unverified" and r_bare_u["quote_found"] is False
    with pytest.raises(ValueError, match="Not saved yet"):
        host_commit(trip, draft["draft_id"])

    # Probe P4: weekday-only quote ("Mo 9:00 – 18:00 Uhr.") auto-binds on Monday 2027-02-15, NOT Tuesday 2027-02-16
    r_mon = web(trip, type="opening_hours", read_from="page", url=MON_ONLY,
                place="Felsblock Boulderhalle", quote="Mo 9:00 – 18:00 Uhr.", claim="Felsblock Monday hours")
    assert r_mon["status"] == "sourced" and r_mon["quote_found"] is True
    plan_2d = _plan(extra_day2_blocks=[
        dict(id="d2-boulder", start="15:00", end="17:00", kind="visit", place="felsblock", text="Bouldern Tag 2"),
    ])
    draft2 = trip.propose("alice", ctx_id=t1["ctx_id"], base_version=0, plan=plan_2d, idempotency_key="p-p4")
    hours2 = {c["id"]: c["status"] for c in draft2["checks"]["checks"] if c["id"].endswith(":opening_hours")}
    assert hours2["evidence:2027-02-15:d1-boulder:opening_hours"] == "passed"
    assert hours2["evidence:2027-02-16:d2-boulder:opening_hours"] == "unverified"


def test_a4_public_url_and_page_reader_only_allow_ports_80_and_443_including_redirects(env):
    """PR #49 review A4: public_url and PageReader.fetch allow only default ports 80 and 443,
    refusing non-standard ports (e.g. :8080, :22, :8443, :0) both directly and across every redirect hop."""
    from tripwright.providers.pages import PageUnavailable, public_url

    assert public_url("http://example.org/hours") == ("example.org", 80)
    assert public_url("https://example.org/hours") == ("example.org", 443)
    assert public_url("http://example.org:80/hours") == ("example.org", 80)
    assert public_url("https://example.org:443/hours") == ("example.org", 443)

    for bad_url in (
        "http://1.1.1.1:8080/",
        "http://example.org:22/",
        "https://example.org:8443/hours",
        "http://example.org:0/hours",
        "http://example.org:99999/hours",
    ):
        with pytest.raises(ValueError):
            public_url(bad_url)

    # Direct fetch to non-80/443 port refused BEFORE any network request leaves the transport
    sent: list[str] = []

    async def handle(request: httpx.Request) -> httpx.Response:
        url = str(request.url)
        sent.append(url)
        if url == "https://example.org/redir-8080":
            return httpx.Response(302, headers={"location": "http://1.1.1.1:8080/secret"})
        if url == "https://example.org/redir-8443":
            return httpx.Response(302, headers={"location": "https://example.org:8443/secret"})
        return httpx.Response(200, headers={"content-type": "text/html"}, text="<p>ok</p>")

    async def run_fetches():
        client = httpx.AsyncClient(transport=httpx.MockTransport(handle))
        reader = PageReader(client=client, check_address=False)
        try:
            for bad in ("http://1.1.1.1:8080/x", "https://example.org:8443/x"):
                with pytest.raises(PageUnavailable, match="80 and 443"):
                    await reader.fetch(bad)
            assert sent == []

            for hop in ("https://example.org/redir-8080", "https://example.org/redir-8443"):
                with pytest.raises(PageUnavailable, match="80 and 443"):
                    await reader.fetch(hop)
            assert sent == ["https://example.org/redir-8080", "https://example.org/redir-8443"]
        finally:
            await client.aclose()

    asyncio.run(run_fetches())

    # web_evidence also rejects non-80/443 URL at argument validation
    trip, _ = env
    with pytest.raises(ValueError, match="80 and 443"):
        web(trip, type="opening_hours", read_from="page", url="http://1.1.1.1:8080/hours",
            quote="Open daily 09:00-18:00", claim="Bad port")


# 8. PR #49 review round-3 regressions (A1 yearless numeric seasons & single-day holiday exceptions) -------------

def test_a1_yearless_numeric_season_ranges_block_wrong_season_and_handle_year_wrap(env):
    """PR #49 review round-2 A1 (probes2_j SEASON_WRONG + year-wrap Winter 1.12. – 31.3.):
    yearless numeric date ranges like '1.6. – 30.9.' and '1.12. – 31.3.' are extracted with None years so
    wrong-season rows never verify or expand for another season, while year-wrapping winter spans cover Dec–Mar."""
    from tripwright.providers.pages import hours_text_covers_date, validate_verbatim_hours_quote

    summer = "Sommersaison 1.6. – 30.9.: täglich 9.00 – 16.00 Uhr."
    winter = "Winter 1.12. – 31.3.: täglich 9.00 – 16.00 Uhr."
    assert hours_text_covers_date(summer, "2027-02-15") is False
    assert hours_text_covers_date(summer, "2027-07-10") is True
    assert hours_text_covers_date(winter, "2027-02-15") is True
    assert hours_text_covers_date(winter, "2027-12-20") is True
    assert hours_text_covers_date(winter, "2027-07-10") is False

    # Existing year-qualified and month-name spans keep exact behavior
    assert hours_text_covers_date("Sommersaison 1.6.2027 – 30.9.2027: täglich 9.00 – 16.00 Uhr.", "2027-02-15") is False
    assert hours_text_covers_date("Sommersaison 1.6.2027 – 30.9.2027: täglich 9.00 – 16.00 Uhr.", "2027-07-10") is True
    assert hours_text_covers_date("Sommersaison Juni–August: täglich 8.00 – 18.00 Uhr.", "2027-02-15") is False
    assert hours_text_covers_date("Sommersaison Juni–August: täglich 8.00 – 18.00 Uhr.", "2027-07-10") is True

    # End-to-end SEASON_WRONG: bare quote '9.00 – 16.00 Uhr' for winter 2027-02-15 MUST NOT adopt summer row
    trip, _ = env
    t1 = trip.turn("alice", "排格拉茨两天。", "t1", scenario="plan")
    draft = trip.propose("alice", ctx_id=t1["ctx_id"], base_version=0, plan=_plan(), idempotency_key="p-sw")
    calls = {c["arguments"]["target"]["block_id"]: c["arguments"] for c in draft["tell_user"]["verify"]}

    bad = web(trip, **dict(calls["d1-boulder"], url=SEASON_WRONG, quote="9.00 – 16.00 Uhr"))
    assert bad["status"] == "unverified" and bad["quote_found"] is False and bad["counts_as_checked"] is False
    assert not bad.get("excerpt_adopted") and bad["evidence"]["facts"] == []
    with pytest.raises(ValueError, match="Not saved yet"):
        host_commit(trip, draft["draft_id"])

    # Multi-row page: picks clean winter row for Feb 15, rejects July 10
    multi_txt = page_text(PAGES[MULTI_ROWS][2], "text/html")
    ok_feb, exp_feb, _ = validate_verbatim_hours_quote("9.00 – 16.00 Uhr", multi_txt, target_date="2027-02-15")
    assert ok_feb is True and exp_feb and "Wintersaison 1.12. – 31.3." in exp_feb and "Parkgebühren" not in exp_feb
    ok_jul, _, _ = validate_verbatim_hours_quote("9.00 – 16.00 Uhr", multi_txt, target_date="2027-07-10")
    assert ok_jul is False


def test_a1_single_day_numeric_exception_verifies_only_that_exact_day(env):
    """PR #49 review round-2 A10/A11: single-day numeric dates ('am 24.12.' / '24.12.:') extract as single-day
    spans and count as opening-hours context, verifying ONLY on that exact date while refusing all other dates."""
    from tripwright.providers.pages import hours_text_covers_date, validate_verbatim_hours_quote

    exc_sent = "Heiligabend am 24.12.: 9.00 – 16.00 Uhr."
    assert hours_text_covers_date(exc_sent, "2026-12-24") is True
    assert hours_text_covers_date(exc_sent, "2027-02-15") is False
    assert hours_text_covers_date("Silvester 31.12.: 9.00 – 14.00 Uhr.", "2026-12-31") is True
    assert hours_text_covers_date("Silvester 31.12.: 9.00 – 14.00 Uhr.", "2027-02-15") is False

    # Bare range on EXC_ONLY: verified on 2026-12-24, rejected on 2027-02-15
    exc_txt = page_text(PAGES[EXC_ONLY][2], "text/html")
    ok_dec, exp_dec, _ = validate_verbatim_hours_quote("9.00 – 16.00 Uhr", exc_txt, target_date="2026-12-24")
    assert ok_dec is True and exp_dec and "24.12." in exp_dec
    ok_feb, _, _ = validate_verbatim_hours_quote("9.00 – 16.00 Uhr", exc_txt, target_date="2027-02-15")
    assert ok_feb is False

    # End-to-end: EXC_ONLY with 2026-12-24 block passes, while 2027-02-15 block stays unverified
    trip, _ = env
    t1 = trip.turn("alice", "排平安夜一天。", "t1", scenario="plan")
    dec_plan = _plan()
    dec_plan.update(start="2026-12-24", end="2026-12-24", days=[dict(dec_plan["days"][0], date="2026-12-24")])
    draft_dec = trip.propose("alice", ctx_id=t1["ctx_id"], base_version=0, plan=dec_plan, idempotency_key="p-dec24")
    c_dec = draft_dec["tell_user"]["verify"][0]["arguments"]
    r_dec = web(trip, **dict(c_dec, url=EXC_ONLY, quote=exc_sent))
    assert r_dec["status"] == "sourced" and r_dec["quote_found"] is True and r_dec["evidence"]["facts"] == ["opening_hours"]

    # Wrong date (Feb 15) MUST still reject both Heiligabend am 24.12. and DENSE_ONLY Dec-24 notice (P5)
    t2 = trip.turn("alice", "改到二月十五。", "t2", scenario="plan")
    draft_feb = trip.propose("alice", ctx_id=t2["ctx_id"], base_version=0, plan=_plan(), idempotency_key="p-feb15")
    c_feb = {c["arguments"]["target"]["block_id"]: c["arguments"] for c in draft_feb["tell_user"]["verify"]}["d1-boulder"]
    r_wrong = web(trip, **dict(c_feb, url=EXC_ONLY, quote=exc_sent))
    assert r_wrong["status"] == "unverified" and r_wrong["quote_found"] is False and r_wrong["evidence"]["facts"] == []
    r_p5 = web(trip, **dict(c_feb, url=DENSE_ONLY,
                            quote="On December 24, 2026 special departures at 9:00 a.m. and 4:00 p.m. only."))
    assert r_p5["status"] == "unverified" and r_p5["quote_found"] is False and r_p5["evidence"]["facts"] == []
