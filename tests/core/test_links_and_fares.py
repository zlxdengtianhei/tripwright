"""query(kind="links") and the `fare` web check (2026-12-12). Links are built offline: no provider is called, nothing is
stored, no Transitous route search is spent. A fare (a price found for given dates) is current for 12 hours, then the
repository marks it expired and a new reading is recorded apart; a fare from a connected tool fetches no page."""
from __future__ import annotations

import asyncio
import time
from datetime import datetime, timedelta

import pytest

from test_a3_anchor_deadline import anchored_plan
from test_a5_latest_and_evidence import make, query  # noqa: F401  (make is a fixture)
from tripwright.query import QueryRouter

ROUND = dict(legs=[{"from": "ARN", "to": "TRN", "date": "2026-12-13"}, {"from": "TRN", "to": "ARN", "date": "2026-12-22"}])
FARE = dict(url="https://www.kiwi.com/u/example-booking", quote="Stockholm Arlanda → Turin, 13 Dec, 1 stop: 1 234 SEK",
            claim="ARN to TRN on 13 December from 1 234 SEK with one stop", type="fare", read_from="connector")


class Untouchable:
    """A provider or page reader that fails the test if the service touches it; only closing it at the end is allowed."""

    async def aclose(self):
        pass

    def __getattr__(self, name):
        raise AssertionError(f"the service used {name!r}; links and connector fares must not reach the network")


def offline(store):
    return QueryRouter(store, transit=Untouchable(), weather=Untouchable(), geocode=Untouchable(), mode="live", pages=Untouchable())


def saved(service, text):
    return asyncio.run(service.query("alice", "saved", dict(text=text)))["evidence"]["value"]


def at(monkeypatch, moment: str):
    monkeypatch.setenv("TRIPWRIGHT_NOW", moment)
    monkeypatch.setenv("TRIPWRIGHT_NOW_SET_AT", str(time.time()))


def test_links_are_built_offline_store_nothing_and_say_how_to_record_a_price(make, monkeypatch):
    monkeypatch.delenv("TRIPWRIGHT_SKYSCANNER_PARTNER_ID", raising=False)
    service = make(anchored_plan(), router=offline)
    before = service.store.all("evidence", "alice")
    result = query(service, "links", **ROUND, currency="SEK", place="Torino", checkin="2026-12-13", checkout="2026-12-22")
    assert (result["status"], result["kind"]) == ("links", "links")
    assert [(row["site"], row["view"], row["format"]) for row in result["links"]] == [
        ("skyscanner", "day", "documented"), ("skyscanner", "month", "documented"), ("google-flights", "day", "observed"),
        ("booking", "search", "observed")]
    assert result["links"][0]["url"] == ("https://skyscanner.net/g/referrals/v1/flights/day-view/?origin=arn&destination=trn"
                                         "&outboundDate=2026-12-13&inboundDate=2026-12-22&adultsv2=1&currency=SEK")
    assert result["links"][3]["url"] == ("https://www.booking.com/searchresults.html?ss=Torino&checkin=2026-12-13"
                                         "&checkout=2026-12-22&group_adults=1&no_rooms=1&group_children=0&selected_currency=SEK")
    assert 'type=\\"fare\\"' not in result["notice"] and 'type="fare"' in result["notice"] and "12 hours" in result["notice"]
    assert result["summary"].startswith("比价链接") and "Skyscanner 整月价格" in result["summary"]
    assert service.store.all("evidence", "alice") == before


def test_the_deployments_skyscanner_partner_id_is_added_only_when_set(make, monkeypatch):
    service = make(anchored_plan(), router=offline)
    monkeypatch.setenv("TRIPWRIGHT_SKYSCANNER_PARTNER_ID", "2850210")
    urls = [row["url"] for row in query(service, "links", **ROUND)["links"] if row["site"] == "skyscanner"]
    assert urls and all(url.endswith("&mediaPartnerId=2850210") for url in urls)
    monkeypatch.delenv("TRIPWRIGHT_SKYSCANNER_PARTNER_ID")
    assert not any("mediaPartnerId" in row["url"] for row in query(service, "links", **ROUND)["links"])


def test_bad_link_arguments_are_named(make):
    service = make(anchored_plan(), router=offline)
    with pytest.raises(ValueError, match=r"Invalid query arguments: A flight link needs an IATA airport or city code \(e.g. ARN\), got 'Stockholm'"):
        query(service, "links", legs=[{"from": "Stockholm", "to": "TRN", "date": "2026-12-13"}])
    with pytest.raises(ValueError, match=r"arguments.legs.0.to"):
        query(service, "links", legs=[{"from": "ARN", "date": "2026-12-13"}])
    with pytest.raises(ValueError, match="Give legs"):
        query(service, "links")


def test_a_fare_is_current_for_12_hours_then_expired_and_a_new_reading_is_recorded_apart(make, monkeypatch):
    service = make(anchored_plan(), router=offline)
    at(monkeypatch, "2026-12-12T08:00:00+01:00")
    first = query(service, "web_evidence", **FARE)
    evidence = first["evidence"]
    assert datetime.fromisoformat(evidence["valid_until"]) - datetime.fromisoformat(evidence["fetched_at"]) == timedelta(hours=12)
    [fresh] = [value for value in saved(service, "1 234 SEK") if value.get("id") == evidence["id"]]
    assert fresh["expired"] is False
    at(monkeypatch, "2026-12-12T19:59:00+01:00")
    assert query(service, "web_evidence", **FARE)["reused"] is True  # within 12 hours: the same reading
    at(monkeypatch, "2026-12-12T20:01:00+01:00")
    [old] = [value for value in saved(service, "1 234 SEK") if value.get("id") == evidence["id"]]
    assert old["expired"] is True and "已过期，要重查" in old["source"]
    again = query(service, "web_evidence", **FARE)
    assert "reused" not in again and again["evidence"]["id"] != evidence["id"]


def test_a_fare_from_a_connected_tool_fetches_no_page_and_counts_as_checked(make):
    service = make(anchored_plan(), router=offline)  # the page reader fails the test if it is used
    result = query(service, "web_evidence", **FARE)
    assert (result["status"], result["quote_found"], result["counts_as_checked"]) == ("sourced", "unchecked", True)
    assert result["evidence"]["read_from"] == "connector" and result["evidence"]["source"] == "www.kiwi.com"
    assert result["evidence"]["notes"] == ["Read from a connected tool's answer; there is no page for the service to fetch."]
    [found] = [value for value in saved(service, "1 234 SEK") if value.get("id") == result["evidence"]["id"]]
    assert "由连接的工具查到" in found["source"]


def test_a_fare_read_on_a_page_is_recorded_without_the_service_fetching_that_page(make):
    service = make(anchored_plan(), router=offline)  # the page reader fails the test if it is used
    page = dict(FARE, url="https://www.skyscanner.net/transport/flights/arn/trn/261213/", read_from="page")
    result = query(service, "web_evidence", **page)
    assert (result["quote_found"], result["counts_as_checked"]) == ("unchecked", True)
    assert result["evidence"]["notes"] == ["A fare is read on a results page built for one search; the service does not fetch it."]
