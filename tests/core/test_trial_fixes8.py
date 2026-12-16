"""PR #44 (trial-fixes8): opening-hours web_evidence binding, trip-aware place resolution,
and turn hints for venue checks and commit-based page generation.

All fixtures and examples use invented 2027 Salzburg / Innsbruck / Oslo trips only.
"""
from __future__ import annotations

import asyncio
import json
import time
from copy import deepcopy
from datetime import datetime, timedelta, timezone

import httpx
import pytest

from tripwright import fares
from tripwright.adapters.mcp import create_server
from tripwright.agents import server_instructions
from tripwright.checks import check_plan
from tripwright.providers.base import Place, Sourced
from tripwright.providers.nominatim import NominatimProvider
from tripwright.providers.openmeteo import OpenMeteoProvider
from tripwright.providers.pages import PageReader
from tripwright.query import QueryRouter
from tripwright.service import AFTER_OPEN, OPEN_FIRST, SAY_BEFORE_SAVE, Tripwright
from tripwright.storage import Store


def _is_subsequence(needle: str, haystack: str) -> bool:
    it = iter(haystack)
    return all(ch in it for ch in needle)


def _salzburg_plan(*, gym_coords: list[float] | None = (47.8095, 13.0550)) -> dict:
    gym = dict(
        id="nordwand-gym",
        name="Nordwand Climbing Gym",
        name_local="Nordwand Kletterzentrum, Bergstraße 5, Salzburg",
        aliases=["NW Boulder"],
        area="salzburg",
        kind="climbing",
    )
    if gym_coords is not None:
        gym["coords"] = list(gym_coords)
    return dict(
        id="2027-04-salzburg",
        title="Salzburg Spring 2027",
        start="2027-04-10",
        end="2027-04-12",
        timezone="Europe/Vienna",
        areas=["salzburg"],
        people=[dict(id="p1", name="Alex")],
        places=[
            gym,
            dict(
                id="salzburg-hotel",
                name="Hotel Salzach",
                name_local="Hotel Salzach, Ufergasse 2, Salzburg",
                area="salzburg",
                kind="stay",
                coords=[47.8000, 13.0440],
            ),
            dict(
                id="alpine-museum",
                name="Alpine Museum",
                name_local="Alpenmuseum Salzburg",
                area="salzburg",
                kind="museum",
                coords=[47.7985, 13.0470],
            ),
        ],
        days=[
            dict(
                date="2027-04-10",
                title="Climbing & Museum",
                area="salzburg",
                plans=[
                    dict(
                        name="Main",
                        tracks=[
                            dict(
                                subject=["p1"],
                                blocks=[
                                    dict(
                                        id="d1-gym",
                                        start="10:00",
                                        end="12:00",
                                        kind="visit",
                                        place="nordwand-gym",
                                    ),
                                    dict(
                                        id="d1-museum",
                                        start="14:00",
                                        end="16:00",
                                        kind="visit",
                                        place="alpine-museum",
                                        transfer_minutes=20,
                                    ),
                                    dict(
                                        id="d1-gym-eve",
                                        start="18:00",
                                        end="20:00",
                                        kind="visit",
                                        place="nordwand-gym",
                                        transfer_minutes=20,
                                    ),
                                ],
                            )
                        ],
                    )
                ],
            ),
            dict(
                date="2027-04-11",
                title="Second Climbing Day",
                area="salzburg",
                plans=[
                    dict(
                        name="Main",
                        tracks=[
                            dict(
                                subject=["p1"],
                                blocks=[
                                    dict(
                                        id="d2-gym",
                                        start="10:00",
                                        end="12:00",
                                        kind="visit",
                                        place="nordwand-gym",
                                    ),
                                ],
                            )
                        ],
                    )
                ],
            ),
        ],
    )


def _single_gym_plan() -> dict:
    """Minimal plan whose only external verification obligation is d1-gym's opening_hours."""
    return dict(
        id="2027-04-salzburg",
        title="Salzburg Day 2027",
        start="2027-04-10",
        end="2027-04-11",
        timezone="Europe/Vienna",
        areas=["salzburg"],
        people=[dict(id="p1", name="Alex")],
        places=[
            dict(
                id="nordwand-gym",
                name="Nordwand Climbing Gym",
                name_local="Nordwand Kletterzentrum, Bergstraße 5, Salzburg",
                area="salzburg",
                kind="climbing",
                coords=[47.8095, 13.0550],
            ),
            dict(
                id="alpine-museum",
                name="Alpine Museum",
                name_local="Alpenmuseum Salzburg",
                area="salzburg",
                kind="museum",
                coords=[47.7985, 13.0470],
            ),
        ],
        days=[
            dict(
                date="2027-04-10",
                title="Gym Day",
                area="salzburg",
                plans=[
                    dict(
                        name="Main",
                        tracks=[
                            dict(
                                subject=["p1"],
                                blocks=[
                                    dict(
                                        id="d1-gym",
                                        start="10:00",
                                        end="12:00",
                                        kind="visit",
                                        place="nordwand-gym",
                                    ),
                                ],
                            )
                        ],
                    )
                ],
            )
        ],
    )


def _page_reader(pages: dict[str, tuple[int, str, str]]) -> tuple[PageReader, httpx.AsyncClient]:
    async def handle(request: httpx.Request) -> httpx.Response:
        status, ctype, body = pages.get(str(request.url), (404, "text/plain", "not found"))
        return httpx.Response(status, headers={"content-type": ctype}, text=body)

    client = httpx.AsyncClient(transport=httpx.MockTransport(handle))
    return PageReader(client=client, check_address=False), client


class StubGeocode:
    def __init__(self, responses: dict[str, list[Place]]):
        self.responses = {k.casefold(): v for k, v in responses.items()}
        self.calls: list[str] = []

    async def search(self, text: str, *, limit: int = 5):
        self.calls.append(text)
        stamp = datetime(2027, 4, 1, 10, 0, tzinfo=timezone.utc)
        hits = self.responses.get(text.strip().casefold(), [])
        return Sourced(list(hits)[:limit], "stub-geocode", stamp, stamp + timedelta(days=7))


class StubWeather:
    def __init__(self):
        self.calls: list[tuple[Place, str]] = []

    async def day(self, place: Place, date: str):
        self.calls.append((place, date))
        stamp = datetime(2027, 4, 1, 10, 0, tzinfo=timezone.utc)
        return Sourced(
            {"date": date, "place": place.name, "latitude": place.lat, "longitude": place.lon,
             "hourly": [{"time": f"{date}T10:00", "temp_c": 12}]},
            "stub-weather", stamp, stamp + timedelta(hours=6),
        )


# ======================================================================================
# Item 1: Official-page opening hours via web_evidence bind to the planned block
# ======================================================================================

def test_item1_repro_web_evidence_opening_hours_binds_and_passes_commit(tmp_path, monkeypatch):
    monkeypatch.setenv("TRIPWRIGHT_NOW", "2027-04-08T10:00:00+02:00")
    monkeypatch.setenv("TRIPWRIGHT_NOW_SET_AT", str(time.time()))
    reader, client = _page_reader({
        "https://nordwand.example.org/hours": (
            200, "text/html",
            "<html><body><h1>Nordwand Kletterzentrum</h1><p>Open Tue-Sun 09:00-21:00.</p></body></html>",
        ),
    })
    store = Store(tmp_path / "item1.sqlite3")
    service = Tripwright(store, query_router=QueryRouter(store, pages=reader))
    try:
        plan = _single_gym_plan()
        t0 = service.turn("alice", "Plan Salzburg climbing day.", "t0", scenario="plan")
        draft0 = service.propose("alice", ctx_id=t0["ctx_id"], base_version=0, plan=plan, idempotency_key="d0")
        assert any(c["id"] == "evidence:2027-04-10:d1-gym:opening_hours" for c in draft0["checks"]["unverified"])

        # Bind official-page opening hours to the draft's block via target
        ev_res = asyncio.run(service.query("alice", "web_evidence", dict(
            url="https://nordwand.example.org/hours",
            quote="Open Tue-Sun 09:00-21:00.",
            claim="Nordwand Kletterzentrum is open 09:00-21:00 on 2027-04-10",
            type="opening_hours",
            read_from="page",
            target=dict(block_id="d1-gym", date="2027-04-10", fact="opening_hours",
                        place_id="nordwand-gym", draft_id=draft0["draft_id"]),
        )))
        assert ev_res["status"] == "sourced"
        assert ev_res["quote_found"] is True and ev_res["counts_as_checked"] is True
        ev = ev_res["evidence"]
        assert ev["facts"] == ["opening_hours"]
        assert ev["place_id"] == "nordwand-gym" and ev["date"] == "2027-04-10"
        assert ev["binding"]["block_id"] == "d1-gym"

        # Attach evidence ID to the block and commit WITHOUT accept_unverified
        verified_plan = deepcopy(plan)
        verified_plan["days"][0]["plans"][0]["tracks"][0]["blocks"][0]["evidence_ids"] = [ev["id"]]
        draft1 = service.propose("alice", ctx_id=t0["ctx_id"], base_version=0, plan=verified_plan, idempotency_key="d1")
        oh_check = next(c for c in draft1["checks"]["checks"] if c["id"] == "evidence:2027-04-10:d1-gym:opening_hours")
        assert oh_check["status"] == "passed"
        assert not any(c["id"].endswith(":opening_hours") for c in draft1["checks"]["unverified"])

        version = service.commit("alice", draft1["draft_id"], "c1", accept_unverified=False, ask_first=True)
        assert version["number"] == 1
        assert version["accept_unverified"] is False
        assert next(c for c in version["checks"]["checks"] if c["id"] == "evidence:2027-04-10:d1-gym:opening_hours")["status"] == "passed"

        # Also works directly against a committed plan (no draft_id) and recheck preserves it
        ev_res2 = asyncio.run(service.query("alice", "web_evidence", dict(
            url="https://nordwand.example.org/hours",
            quote="Open Tue-Sun 09:00-21:00.",
            claim="Nordwand Kletterzentrum open on 2027-04-10",
            type="opening_hours",
            target=dict(block_id="d1-gym", date="2027-04-10", fact="opening_hours"),
        )))
        assert ev_res2["reused"] is True and ev_res2["evidence"]["id"] == ev["id"]

        _, notes = asyncio.run(service.query_router.recheck("alice", version["plan"]))
        assert any(n.get("fact") == "opening_hours" and n["status"] == "sourced" for n in notes)
    finally:
        service.jobs.stop()
        asyncio.run(client.aclose())
        store.close()


def test_item1_snippet_missing_quote_and_connector_do_not_verify(tmp_path, monkeypatch):
    monkeypatch.setenv("TRIPWRIGHT_NOW", "2027-04-08T10:00:00+02:00")
    monkeypatch.setenv("TRIPWRIGHT_NOW_SET_AT", str(time.time()))
    reader, client = _page_reader({
        "https://nordwand.example.org/hours": (
            200, "text/html",
            "<html><body><p>Welcome to Nordwand Kletterzentrum.</p></body></html>",
        ),
        "https://nordwand.example.org/hours.pdf": (200, "application/pdf", "%PDF-1.4"),
    })
    store = Store(tmp_path / "item1_gates.sqlite3")
    service = Tripwright(store, query_router=QueryRouter(store, pages=reader))
    try:
        plan = _single_gym_plan()
        t0 = service.turn("alice", "Plan gym.", "t0", scenario="plan")
        d0 = service.propose("alice", ctx_id=t0["ctx_id"], base_version=0, plan=plan, idempotency_key="d0")
        target = dict(block_id="d1-gym", date="2027-04-10", fact="opening_hours", draft_id=d0["draft_id"])

        # 1. search_snippet -> unverified, commit refused
        snip = asyncio.run(service.query("alice", "web_evidence", dict(
            url="https://nordwand.example.org/hours", quote="Open 09:00-21:00",
            claim="Open 09:00-21:00", type="opening_hours", read_from="search_snippet", target=target,
        )))
        assert snip["status"] == "unverified" and snip["counts_as_checked"] is False
        assert snip["evidence"]["facts"] == []
        p_snip = deepcopy(plan)
        p_snip["days"][0]["plans"][0]["tracks"][0]["blocks"][0]["evidence_ids"] = [snip["evidence"]["id"]]
        d_snip = service.propose("alice", ctx_id=t0["ctx_id"], base_version=0, plan=p_snip, idempotency_key="d-snip")
        with pytest.raises(ValueError, match="remain unverified"):
            service.commit("alice", d_snip["draft_id"], "c-snip", accept_unverified=False)

        # 2. Server fetched page and quote NOT found -> unverified, commit refused
        miss = asyncio.run(service.query("alice", "web_evidence", dict(
            url="https://nordwand.example.org/hours", quote="Open 09:00-21:00",
            claim="Open 09:00-21:00", type="opening_hours", read_from="page", target=target,
        )))
        assert miss["status"] == "unverified" and miss["quote_found"] is False and miss["counts_as_checked"] is False
        assert miss["evidence"]["facts"] == []
        p_miss = deepcopy(plan)
        p_miss["days"][0]["plans"][0]["tracks"][0]["blocks"][0]["evidence_ids"] = [miss["evidence"]["id"]]
        d_miss = service.propose("alice", ctx_id=t0["ctx_id"], base_version=0, plan=p_miss, idempotency_key="d-miss")
        with pytest.raises(ValueError, match="remain unverified"):
            service.commit("alice", d_miss["draft_id"], "c-miss", accept_unverified=False)

        # 3. read_from="connector" -> does not verify opening_hours target
        conn = asyncio.run(service.query("alice", "web_evidence", dict(
            url="https://aggregator.example.org/gym", quote="Open 09:00-21:00",
            claim="Open 09:00-21:00", type="opening_hours", read_from="connector", target=target,
        )))
        assert conn["status"] == "unverified" and conn["evidence"]["facts"] == []

        # 4. Unreadable PDF page (PageUnavailable -> quote_found="unchecked", counts_as_checked=True) -> passes
        pdf = asyncio.run(service.query("alice", "web_evidence", dict(
            url="https://nordwand.example.org/hours.pdf", quote="Tue-Sun 09:00-21:00",
            claim="Open 09:00-21:00", type="opening_hours", read_from="page", target=target,
        )))
        assert pdf["status"] == "sourced" and pdf["quote_found"] == "unchecked"
        assert pdf["evidence"]["facts"] == ["opening_hours"]
    finally:
        service.jobs.stop()
        asyncio.run(client.aclose())
        store.close()


def test_item1_wrong_place_wrong_day_moved_block_expired_and_dedupe(tmp_path, monkeypatch):
    monkeypatch.setenv("TRIPWRIGHT_NOW", "2027-04-08T10:00:00+02:00")
    monkeypatch.setenv("TRIPWRIGHT_NOW_SET_AT", str(time.time()))
    reader, client = _page_reader({
        "https://nordwand.example.org/hours": (
            200, "text/html",
            "<html><body><p>Open daily 09:00-21:00.</p></body></html>",
        ),
    })
    store = Store(tmp_path / "item1_scope.sqlite3")
    service = Tripwright(store, query_router=QueryRouter(store, pages=reader))
    try:
        plan = _salzburg_plan()
        t0 = service.turn("alice", "Seed trip", "t0", scenario="plan")
        d0 = service.propose("alice", ctx_id=t0["ctx_id"], base_version=0, plan=plan, idempotency_key="d0")
        service.commit("alice", d0["draft_id"], "c0", accept_unverified=True)

        # Unbound web_evidence first, then targeted web_evidence on same page+quote MUST NOT reuse unbound record
        unbound = asyncio.run(service.query("alice", "web_evidence", dict(
            url="https://nordwand.example.org/hours", quote="Open daily 09:00-21:00.",
            claim="Open 09:00-21:00", type="opening_hours",
        )))
        assert unbound["evidence"]["facts"] == [] and unbound["evidence"]["place_id"] is None

        bound_d1 = asyncio.run(service.query("alice", "web_evidence", dict(
            url="https://nordwand.example.org/hours", quote="Open daily 09:00-21:00.",
            claim="Open 09:00-21:00 on 2027-04-10", type="opening_hours",
            target=dict(block_id="d1-gym", date="2027-04-10", fact="opening_hours"),
        )))
        assert bound_d1.get("reused") is not True
        assert bound_d1["evidence"]["id"] != unbound["evidence"]["id"]
        assert bound_d1["evidence"]["facts"] == ["opening_hours"]

        ev_id = bound_d1["evidence"]["id"]

        # Bound to d1-gym on 2027-04-10: passes ONLY d1-gym on 2027-04-10
        cand = deepcopy(service.state("alice")["plan"])
        blocks_d1 = cand["days"][0]["plans"][0]["tracks"][0]["blocks"]
        blocks_d2 = cand["days"][1]["plans"][0]["tracks"][0]["blocks"]
        blocks_d1[0]["evidence_ids"] = [ev_id]  # d1-gym (matching)
        blocks_d1[1]["evidence_ids"] = [ev_id]  # d1-museum (wrong place)
        blocks_d1[2]["evidence_ids"] = [ev_id]  # d1-gym-eve (same place & day, different block/time)
        blocks_d2[0]["evidence_ids"] = [ev_id]  # d2-gym (same place, wrong day)

        report = check_plan(service.store, "alice", cand, at="2027-04-08T12:00:00+02:00")
        by_id = {c["id"]: c["status"] for c in report["checks"]}
        assert by_id["evidence:2027-04-10:d1-gym:opening_hours"] == "passed"
        assert by_id["evidence:2027-04-10:d1-museum:opening_hours"] == "unverified"
        assert by_id["evidence:2027-04-10:d1-gym-eve:opening_hours"] == "unverified"
        assert by_id["evidence:2027-04-11:d2-gym:opening_hours"] == "unverified"

        # Same URL+quote for a DIFFERENT block (d2-gym on 2027-04-11) creates its own bound record
        # and is then recognized automatically without manually changing d2-gym's evidence_ids
        bound_d2 = asyncio.run(service.query("alice", "web_evidence", dict(
            url="https://nordwand.example.org/hours", quote="Open daily 09:00-21:00.",
            claim="Open 09:00-21:00 on 2027-04-11", type="opening_hours",
            target=dict(block_id="d2-gym", date="2027-04-11", fact="opening_hours"),
        )))
        assert bound_d2.get("reused") is not True
        assert bound_d2["evidence"]["id"] != bound_d1["evidence"]["id"]
        report_after_d2 = check_plan(service.store, "alice", cand, at="2027-04-08T12:00:00+02:00")
        by_id_after_d2 = {c["id"]: c["status"] for c in report_after_d2["checks"]}
        assert by_id_after_d2["evidence:2027-04-11:d2-gym:opening_hours"] == "passed"
        assert by_id_after_d2["evidence:2027-04-10:d1-museum:opening_hours"] == "unverified"
        assert by_id_after_d2["evidence:2027-04-10:d1-gym-eve:opening_hours"] == "unverified"

        # Moving d1-gym's time invalidates binding
        moved = deepcopy(cand)
        moved["days"][0]["plans"][0]["tracks"][0]["blocks"][0]["start"] = "21:30"
        moved["days"][0]["plans"][0]["tracks"][0]["blocks"][0]["end"] = "23:00"
        moved_report = check_plan(service.store, "alice", moved, at="2027-04-08T12:00:00+02:00")
        assert next(c for c in moved_report["checks"] if c["id"] == "evidence:2027-04-10:d1-gym:opening_hours")["status"] == "unverified"

        # Expired evidence (> 168 hours) fails check
        expired_report = check_plan(service.store, "alice", cand, at="2027-04-16T10:00:00+02:00")
        assert next(c for c in expired_report["checks"] if c["id"] == "evidence:2027-04-10:d1-gym:opening_hours")["status"] == "unverified"

        # Invalid target combinations refused
        for bad_args in (
            dict(url="https://nordwand.example.org/hours", quote="q", claim="c", type="rule",
                 target=dict(block_id="d1-gym", date="2027-04-10", fact="opening_hours")),
            dict(url="https://nordwand.example.org/hours", quote="q", claim="c", type="opening_hours",
                 target=dict(block_id="d1-gym", date="2027-04-10", fact="weather")),
            dict(url="https://nordwand.example.org/hours", quote="q", claim="c", type="opening_hours",
                 target=dict(block_id="d1-gym", date="2027-04-10", fact="opening_hours", place_id="alpine-museum")),
            dict(url="https://nordwand.example.org/hours", quote="q", claim="c", type="opening_hours",
                 date="2027-04-11", target=dict(block_id="d1-gym", date="2027-04-10", fact="opening_hours")),
            dict(url="https://nordwand.example.org/hours", quote="q", claim="c", type="opening_hours",
                 target=dict(anchor_id="a1", date="2027-04-10", fact="opening_hours")),
            dict(quote="q", claim="c", type="opening_hours",
                 target=dict(block_id="d1-gym", date="2027-04-10", fact="opening_hours")),
        ):
            with pytest.raises(ValueError):
                asyncio.run(service.query("alice", "web_evidence", bad_args))

        # Original query(kind="opening", target=...) still reports unverified without provider
        opening_res = asyncio.run(service.query("alice", "opening", dict(
            target=dict(block_id="d1-gym", date="2027-04-10", fact="opening_hours"),
        )))
        assert opening_res["status"] == "unverified"
        assert "No opening-hours provider" in opening_res["reason"]
    finally:
        service.jobs.stop()
        asyncio.run(client.aclose())
        store.close()


# ======================================================================================
# Item 2: Trip-aware place resolution & far-from-trip guard for opening and weather
# ======================================================================================

def test_item2_repro_stored_place_name_and_short_form_skip_geocoding(tmp_path, monkeypatch):
    monkeypatch.setenv("TRIPWRIGHT_NOW", "2027-04-08T10:00:00+02:00")
    monkeypatch.setenv("TRIPWRIGHT_NOW_SET_AT", str(time.time()))
    geo = StubGeocode({
        "nordwand": [Place("Nordwand Gear Shop, Austin, Texas, United States", 30.2672, -97.7431, "us-1")],
        "nw boulder": [Place("NW Boulder Store, Portland, Oregon, United States", 45.5152, -122.6784, "us-2")],
        "salzburg": [Place("Salzburg, Austria", 47.8095, 13.0550, "at-1")],
    })
    weather = StubWeather()
    store = Store(tmp_path / "item2_stored.sqlite3")
    service = Tripwright(store, query_router=QueryRouter(store, weather=weather, geocode=geo))
    try:
        t0 = service.turn("alice", "Create Salzburg trip", "t0", scenario="plan")
        d0 = service.propose("alice", ctx_id=t0["ctx_id"], base_version=0, plan=_salzburg_plan(), idempotency_key="d0")
        service.commit("alice", d0["draft_id"], "c0", accept_unverified=True)

        # Stored place by full name, short form, alias, unique token, ID -> 0 geocode calls!
        for query_name in ("Nordwand Climbing Gym", "Nordwand", "NW Boulder", "Kletterzentrum", "nordwand-gym"):
            res_o = asyncio.run(service.query("alice", "opening", dict(place=query_name)))
            assert res_o["status"] == "unverified"
            assert "resolved_place" not in res_o, (query_name, res_o)
            res_w = asyncio.run(service.query("alice", "weather", dict(place=query_name, date="2027-04-10")))
            assert res_w["status"] == "sourced"
            assert "resolved_place" not in res_w, (query_name, res_w)
            assert res_w["evidence"]["value"]["latitude"] == pytest.approx(47.8095)
            assert res_w["evidence"]["value"]["longitude"] == pytest.approx(13.0550)
        assert geo.calls == []

        # Trip area name ("Salzburg") is NOT hijacked by a venue whose address mentions Salzburg
        res_city = asyncio.run(service.query("alice", "weather", dict(place="Salzburg", date="2027-04-10")))
        assert res_city["status"] == "sourced"
        assert res_city["resolved_place"]["name"] == "Salzburg, Austria"
        assert geo.calls == ["Salzburg"]

        # Bare generic noun ("Hotel", "Museum") is NOT hijacked by a stored place
        res_gen = asyncio.run(service.query("alice", "opening", dict(place="Museum")))
        assert "Museum" in res_gen["reason"] and "Museum" in geo.calls

        # Stored place WITHOUT coords matched by short form expands to its full stored name before geocoding
        plan_no_coords = _salzburg_plan(gym_coords=None)
        geo.responses["Nordwand Kletterzentrum, Bergstraße 5, Salzburg".casefold()] = [
            Place("Nordwand Kletterzentrum, Bergstraße 5, Salzburg, Austria", 47.8095, 13.0550, "at-gym"),
        ]
        t_nc = service.turn("alice", "Update without gym coords", "t-nc", scenario="plan")
        d_nc = service.propose("alice", ctx_id=t_nc["ctx_id"], base_version=1, plan=plan_no_coords, idempotency_key="d-nc")
        service.commit("alice", d_nc["draft_id"], "c-nc", accept_unverified=True)
        res_nc = asyncio.run(service.query("alice", "opening", dict(place="Nordwand")))
        assert res_nc["resolved_place"]["name"].startswith("Nordwand Kletterzentrum, Bergstraße 5, Salzburg")
        assert not res_nc.get("far_from_trip")

        # Ambiguous short form matching TWO stored places must NOT silently guess
        plan2 = deepcopy(_salzburg_plan())
        plan2["places"].append(dict(
            id="nordwand-south", name="Nordwand South Hall", name_local="Nordwand Süd",
            area="salzburg", kind="climbing", coords=[47.7850, 13.0600],
        ))
        t1 = service.turn("alice", "Add second Nordwand hall", "t1", scenario="plan")
        d1 = service.propose("alice", ctx_id=t1["ctx_id"], base_version=2, plan=plan2, idempotency_key="d1")
        service.commit("alice", d1["draft_id"], "c1", accept_unverified=True)
        res_ambig = asyncio.run(service.query("alice", "opening", dict(place="Nordwand")))
        assert res_ambig.get("ambiguous") is True
        assert "Austin" in res_ambig["resolved_place"]["name"]
        assert res_ambig.get("far_from_trip") is True
    finally:
        service.jobs.stop()
        store.close()


def test_item2_repro_far_from_trip_not_certain_and_near_preferred(tmp_path, monkeypatch):
    monkeypatch.setenv("TRIPWRIGHT_NOW", "2027-04-08T10:00:00+02:00")
    monkeypatch.setenv("TRIPWRIGHT_NOW_SET_AT", str(time.time()))
    geo = StubGeocode({
        "apex shop": [
            Place("Apex Shop, Austin, Texas, United States", 30.2672, -97.7431, "us-9"),
        ],
        "cliff house": [
            Place("Cliff House, San Francisco, California, United States", 37.7786, -122.5139, "us-10"),
            Place("Cliff House Café, Salzburg, Austria", 47.8050, 13.0500, "at-10"),
        ],
    })
    weather = StubWeather()
    store = Store(tmp_path / "item2_far.sqlite3")
    service = Tripwright(store, query_router=QueryRouter(store, weather=weather, geocode=geo))
    try:
        t0 = service.turn("alice", "创建萨尔茨堡行程", "t0", scenario="plan")
        d0 = service.propose("alice", ctx_id=t0["ctx_id"], base_version=0, plan=_salzburg_plan(), idempotency_key="d0")
        service.commit("alice", d0["draft_id"], "c0", accept_unverified=True)

        # Single hit on another continent -> NOT treated as certain, lists used place + candidates
        res_o = asyncio.run(service.query("alice", "opening", dict(place="Apex Shop")))
        assert res_o["status"] == "unverified"
        assert res_o["ambiguous"] is True and res_o["far_from_trip"] is True
        assert res_o["distance_from_trip_km"] > 300
        assert "Austin" in res_o["resolved_place"]["name"]
        assert len(res_o["candidates"]) == 1 and "Austin" in res_o["candidates"][0]["name"]
        assert "Austin" in res_o["summary"] and "公里" in res_o["summary"]

        # Weather shares the same path and does NOT mark far-away resolution as certain ("sourced")
        res_w = asyncio.run(service.query("alice", "weather", dict(place="Apex Shop", date="2027-04-10")))
        assert res_w["status"] == "unverified"
        assert res_w["ambiguous"] is True and res_w["far_from_trip"] is True
        assert len(res_w["candidates"]) == 1
        assert "Austin" in res_w["summary"] and res_w["reason"]

        # English wording
        service.turn("alice", "Check Apex Shop hours", "t-en", scenario="status")
        res_en = asyncio.run(service.query("alice", "opening", dict(place="Apex Shop")))
        assert res_en["ambiguous"] is True and res_en["far_from_trip"] is True
        assert "Austin" in res_en["summary"] and "km" in res_en["summary"] and "Candidates" in res_en["summary"]

        # Mixed far + near hits: near hit preferred first, BOTH listed in candidates
        res_mix = asyncio.run(service.query("alice", "opening", dict(place="Cliff House")))
        assert res_mix["ambiguous"] is True and not res_mix.get("far_from_trip")
        assert "Salzburg" in res_mix["resolved_place"]["name"]
        assert len(res_mix["candidates"]) == 2
        assert "Salzburg" in res_mix["candidates"][0]["name"] and "San Francisco" in res_mix["candidates"][1]["name"]

        # Explicit {name, lat, lon} still works unchanged without geocoding or far_from_trip
        calls_before = len(geo.calls)
        res_explicit = asyncio.run(service.query("alice", "weather", dict(
            place=dict(name="Austin Point", lat=30.2672, lon=-97.7431), date="2027-04-10",
        )))
        assert res_explicit["status"] == "sourced"
        assert "resolved_place" not in res_explicit and "far_from_trip" not in res_explicit
        assert len(geo.calls) == calls_before
    finally:
        service.jobs.stop()
        store.close()


def test_item2_no_trip_behavior_unchanged_and_live_nominatim_viewbox(tmp_path, monkeypatch):
    monkeypatch.setenv("TRIPWRIGHT_NOW", "2027-04-08T10:00:00+02:00")
    monkeypatch.setenv("TRIPWRIGHT_NOW_SET_AT", str(time.time()))
    nom_requests: list[httpx.Request] = []

    async def handle(request: httpx.Request) -> httpx.Response:
        nom_requests.append(request)
        vb = request.url.params.get("viewbox")
        q = request.url.params["q"].casefold()
        if q == "peak club":
            if vb:
                return httpx.Response(200, json=[{
                    "place_id": 701, "osm_type": "node", "osm_id": 7010,
                    "display_name": "Peak Club, Salzburg, Austria", "lat": "47.8040", "lon": "13.0510",
                }])
            return httpx.Response(200, json=[{
                "place_id": 702, "osm_type": "node", "osm_id": 7020,
                "display_name": "Peak Club, Denver, Colorado, United States", "lat": "39.7392", "lon": "-104.9903",
            }])
        return httpx.Response(200, json=[])

    async def run():
        async with httpx.AsyncClient(transport=httpx.MockTransport(handle)) as client:
            nom = NominatimProvider(client=client, clock=lambda: datetime(2027, 4, 8, 8, 0, tzinfo=timezone.utc))
            assert nom.min_interval >= 1.0 and nom.gate.free == 1
            nom.min_interval = 0
            store = Store(tmp_path / "item2_live.sqlite3")
            service = Tripwright(store, query_router=QueryRouter(store, weather=StubWeather(), geocode=nom, mode="live"))
            try:
                # Without a trip: NO viewbox, single hit is certain ("sourced" for weather)
                r_no_trip = await service.query("alice", "weather", dict(place="Peak Club", date="2027-04-10"))
                assert r_no_trip["status"] == "sourced"
                assert "far_from_trip" not in r_no_trip and "ambiguous" not in r_no_trip
                assert "Denver" in r_no_trip["resolved_place"]["name"]
                assert "viewbox" not in nom_requests[0].url.params
                assert nom_requests[0].headers["user-agent"].startswith("tripwright/")

                # Commit Salzburg trip -> Nominatim receives viewbox around Salzburg (without bounded=1) and distinct cache key
                t0 = service.turn("alice", "Create Salzburg trip", "t0", scenario="plan")
                d0 = service.propose("alice", ctx_id=t0["ctx_id"], base_version=0, plan=_salzburg_plan(), idempotency_key="d0")
                service.commit("alice", d0["draft_id"], "c0", accept_unverified=True)

                r_with_trip = await service.query("alice", "opening", dict(place="Peak Club"))
                assert "Salzburg" in r_with_trip["resolved_place"]["name"]
                assert not r_with_trip.get("far_from_trip")
                assert len(nom_requests) == 2
                assert "viewbox" in nom_requests[1].url.params
                assert "bounded" not in nom_requests[1].url.params
                # Repeat with same trip hits cache (no 3rd request)
                await service.query("alice", "opening", dict(place="peak club"))
                assert len(nom_requests) == 2
            finally:
                service.jobs.stop()
                store.close()

    asyncio.run(run())


# ======================================================================================
# Item 3: Turn prompt for verifying planned venues' opening hours & ticket prices
# ======================================================================================

def test_item3_repro_plan_turn_prompts_official_venue_hours_and_prices_zh_and_en(tmp_path, monkeypatch):
    store = Store(tmp_path / "item3.sqlite3")
    service = Tripwright(store)
    try:
        for scen in ("plan", "replan", "compare"):
            zh = service.turn("alice", "帮我安排三天萨尔茨堡攀岩和缆车行程", scenario=scen)
            zh_text = zh["next"] + "\n" + (zh.get("after_first_part") or "")
            assert "官网" in zh_text and "web_evidence" in zh_text and "没核" in zh_text
            assert "营业时间" in zh_text and ("票价" in zh_text or "门票" in zh_text)
            assert _is_subsequence(OPEN_FIRST["zh"], zh["next"])
            assert _is_subsequence(SAY_BEFORE_SAVE["zh"], zh["after_first_part"])
            assert len(zh["next"]) <= 600

            en = service.turn("alice", "Plan a 3-day Salzburg climbing and cable car trip", scenario=scen)
            en_text = en["next"] + "\n" + (en.get("after_first_part") or "")
            assert "official" in en_text.lower() and "web_evidence" in en_text and "unchecked" in en_text.lower()
            assert "hours" in en_text.lower() and "price" in en_text.lower()
            assert _is_subsequence(OPEN_FIRST["en"], en["next"])
            assert _is_subsequence(SAY_BEFORE_SAVE["en"], en["after_first_part"])
            assert len(en["next"]) <= 1100

        # One-message flow (TRIPWRIGHT_REPLY_FLOW=one) places hint in next without losing SAY_BEFORE_SAVE
        monkeypatch.setenv("TRIPWRIGHT_REPLY_FLOW", "one")
        one_zh = service.turn("alice", "帮我安排三天萨尔茨堡攀岩行程", scenario="plan")
        assert "after_first_part" not in one_zh
        assert "官网" in one_zh["next"] and "web_evidence" in one_zh["next"]
        assert _is_subsequence(SAY_BEFORE_SAVE["zh"], one_zh["next"])
        one_en = service.turn("alice", "Plan a Salzburg climbing trip", scenario="plan")
        assert "official" in one_en["next"].lower() and "web_evidence" in one_en["next"]
        assert _is_subsequence(SAY_BEFORE_SAVE["en"], one_en["next"])
        monkeypatch.delenv("TRIPWRIGHT_REPLY_FLOW", raising=False)

        # Non-planning scenarios (quick / status / system) do not get the planning venue hint
        for scen in ("quick", "status", "system"):
            q = service.turn("alice", "看看现在的计划。", scenario=scen)
            assert "缆车" not in q["next"] and "缆车" not in (q.get("after_first_part") or "")
    finally:
        service.jobs.stop()
        store.close()


# ======================================================================================
# Item 4: Turn prompt when user asks for webpage / page / link
# ======================================================================================

def test_item4_repro_page_request_prompts_commit_not_other_tool_zh_and_en(tmp_path, monkeypatch):
    store = Store(tmp_path / "item4.sqlite3")
    service = Tripwright(store)
    try:
        for msg in ("帮我生成一个行程网页", "给我这个行程的页面", "把行程链接发给我"):
            zh = service.turn("alice", msg, scenario="plan")
            for field in (zh["next"], zh["after_first_part"]):
                assert "commit" in field and "trips/<id>/" in field
                assert "公开仓" in field and "公开" in field
                assert "不用别的发页工具" in field
            assert _is_subsequence(OPEN_FIRST["zh"], zh["next"])
            assert _is_subsequence(SAY_BEFORE_SAVE["zh"], zh["after_first_part"])
            assert len(zh["next"]) <= 600

        for msg in ("Make a web page for this trip", "Can I get a shareable link?", "Publish this trip"):
            en = service.turn("alice", msg, scenario="plan")
            for field in (en["next"], en["after_first_part"]):
                assert "commit" in field and "trips/<id>/" in field
                assert "public repo" in field.lower() and "public" in field.lower()
                assert "another page tool" in field.lower()
            assert _is_subsequence(OPEN_FIRST["en"], en["next"])
            assert _is_subsequence(SAY_BEFORE_SAVE["en"], en["after_first_part"])
            assert len(en["next"]) <= 1100

        # Price + webpage together still keeps fares.POINTER at end of next and head of after_first_part
        both_zh = service.turn("alice", "帮我查巴黎住两晚多少钱并生成一个行程网页", scenario="plan")
        assert both_zh["next"].endswith(fares.POINTER["zh"])
        assert both_zh["after_first_part"].startswith(AFTER_OPEN["zh"] + fares.POINTER["zh"])
        assert "trips/<id>/" in both_zh["next"] and "trips/<id>/" in both_zh["after_first_part"]

        # One-message flow (TRIPWRIGHT_REPLY_FLOW=one) places webpage hint in next
        monkeypatch.setenv("TRIPWRIGHT_REPLY_FLOW", "one")
        one_page = service.turn("alice", "Make a web page for this trip", scenario="status")
        assert "trips/<id>/" in one_page["next"] and "another page tool" in one_page["next"].lower()
        assert _is_subsequence(SAY_BEFORE_SAVE["en"], one_page["next"])
        monkeypatch.delenv("TRIPWRIGHT_REPLY_FLOW", raising=False)

        # Booking/fare pages & links do NOT falsely trigger the webpage hint
        for neg in ("把这些订票页面留下来我看一下", "给我比价链接", "Is there a Vio link?", "Give me booking links for Paris"):
            res = service.turn("alice", neg, scenario="plan")
            assert "trips/<id>/" not in res["next"] and "trips/<id>/" not in (res.get("after_first_part") or ""), neg
    finally:
        service.jobs.stop()
        store.close()


def test_mcp_size_caps_and_opening_hours_target_schema(tmp_path):
    store = Store(tmp_path / "caps.sqlite3")
    service = Tripwright(store)
    try:
        server = create_server(service, local_user="local", manage_jobs=False)
        assert len(server.instructions) <= 2048 and server.instructions == server_instructions()
        raw_tools = asyncio.run(server.list_tools())
        doc = json.dumps({"tools": [t.model_dump(by_alias=True, exclude_none=True) for t in raw_tools]}, ensure_ascii=False).encode()
        assert len(doc) <= 20_000
        tools = {t.name: t.model_dump(by_alias=True, exclude_none=True) for t in raw_tools}
        assert len(tools["query"]["description"]) <= 1200
        qargs_desc = tools["query"]["inputSchema"]["properties"]["arguments"]["description"]
        assert "opening_hours" in qargs_desc and "target" in qargs_desc
    finally:
        service.jobs.stop()
        store.close()
