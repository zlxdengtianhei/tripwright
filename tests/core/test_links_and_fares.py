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

ROUND = dict(legs=[{"from": "LHR", "to": "JFK", "date": "2027-02-10"}, {"from": "JFK", "to": "LHR", "date": "2027-02-17"}])
FARE = dict(url="https://www.kiwi.com/u/example-booking", quote="London Heathrow → New York, 10 Feb, 1 stop: 1 234 SEK",
            claim="LHR to JFK on 10 February from 1 234 SEK with one stop", type="fare", read_from="connector")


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
    result = query(service, "links", **ROUND, currency="SEK", place="Manhattan", checkin="2027-02-10", checkout="2027-02-17")
    assert (result["status"], result["kind"]) == ("links", "links")
    assert [(row["site"], row["view"], row["format"]) for row in result["links"]] == [
        ("skyscanner", "day", "documented"), ("skyscanner", "month", "documented"), ("google-flights", "day", "observed"),
        ("booking", "search", "observed"), ("airbnb", "search", "observed")]  # Manhattan: no Hostelworld city ID, no link
    assert result["links"][0]["url"] == ("https://skyscanner.net/g/referrals/v1/flights/day-view/?origin=lhr&destination=jfk"
                                         "&outboundDate=2027-02-10&inboundDate=2027-02-17&adultsv2=1&currency=SEK")
    assert result["links"][3]["url"] == ("https://www.booking.com/searchresults.html?ss=Manhattan&checkin=2027-02-10"
                                         "&checkout=2027-02-17&group_adults=1&no_rooms=1&group_children=0&selected_currency=SEK")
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
    with pytest.raises(ValueError, match=r"Invalid query arguments: A flight link needs an IATA airport or city code \(e.g. LHR, LON\) or a city or airport name, got 'Atlantis'"):
        query(service, "links", legs=[{"from": "Atlantis", "to": "JFK", "date": "2027-02-10"}])
    with pytest.raises(ValueError, match=r"arguments.legs.0.to"):
        query(service, "links", legs=[{"from": "LHR", "date": "2027-02-10"}])
    with pytest.raises(ValueError, match="Give legs"):
        query(service, "links")


def test_a_place_written_with_its_code_gives_the_code(make):
    """Hosts write names such as "Newark EWR" and "London (LHR)"; one capital three-letter code in the text is the
    code. Two codes are refused; a bare name is looked up (tests/render/test_flight_places.py) and the response says
    which code it gave."""
    service = make(anchored_plan(), router=offline)
    for written, code in (("Newark EWR", "ewr"), ("London (LHR)", "lhr"), ("EWR – Newark Liberty", "ewr")):
        urls = [row["url"] for row in query(service, "links", legs=[{"from": written, "to": "LHR", "date": "2027-02-20"}])["links"]
                if row["site"] == "skyscanner"]
        assert urls and all(f"origin={code}&" in url for url in urls)
    with pytest.raises(ValueError, match=r"got 'New York EWR JFK'.*one code"):
        query(service, "links", legs=[{"from": "New York EWR JFK", "to": "LHR", "date": "2027-02-20"}])
    named = query(service, "links", legs=[{"from": "London", "to": "JFK", "date": "2027-02-10"}])
    assert named["codes"] == {"London": "LON"}
    assert any("origin=lon&destination=jfk" in row["url"] for row in named["links"])
    with pytest.raises(ValueError, match=r"got 'Lodnon'.*no city or airport of that name.*London, GB \(LON\)"):
        query(service, "links", legs=[{"from": "Lodnon", "to": "JFK", "date": "2027-02-10"}])


def test_too_many_legs_says_to_ask_once_per_search(make):
    service = make(anchored_plan(), router=offline)
    legs = [{"from": "LHR", "to": "JFK", "date": f"2027-02-{day}"} for day in range(10, 18)]
    with pytest.raises(ValueError, match=r"takes 1 to 6 legs, got 8.*once for each search"):
        query(service, "links", legs=legs)


def test_a_fare_is_current_for_12_hours_then_expired_and_a_new_reading_is_recorded_apart(make, monkeypatch):
    service = make(anchored_plan(), router=offline)
    at(monkeypatch, "2026-12-12T08:00:00+01:00")
    first = query(service, "web_evidence", **FARE)
    evidence = first["evidence"]
    assert datetime.fromisoformat(evidence["valid_until"]) - datetime.fromisoformat(evidence["fetched_at"]) == timedelta(hours=12)
    [fresh] = [value for value in saved(service, "1 234 SEK") if value.get("id") == evidence["id"]]
    assert fresh["expired"] is False
    at(monkeypatch, "2026-12-12T08:10:00+01:00")
    assert query(service, "web_evidence", **FARE)["reused"] is True  # within 15-minute reuse window: the same reading
    at(monkeypatch, "2026-12-12T19:59:00+01:00")
    [still_fresh] = [value for value in saved(service, "1 234 SEK") if value.get("id") == evidence["id"]]
    assert still_fresh["expired"] is False  # within 12 hours: still current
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
    page = dict(FARE, url="https://www.skyscanner.net/transport/flights/lhr/jfk/270210/", read_from="page")
    result = query(service, "web_evidence", **page)
    assert (result["quote_found"], result["counts_as_checked"]) == ("unchecked", True)
    assert result["evidence"]["notes"] == ["A fare is read on a results page built for one search; the service does not fetch it."]


def test_ground_legs_and_a_stay_give_omio_flixbus_airbnb_and_hostelworld_offline(make, monkeypatch):
    # 2026-12-12, second batch: invented Paris → Vienna by bus or train, three nights in Vienna
    service = make(anchored_plan(), router=offline)
    before = service.store.all("evidence", "alice")
    result = query(service, "links", legs=[{"from": "巴黎", "to": "Wien", "date": "2027-03-15", "by": "ground"}],
                   place="Vienna", checkin="2027-03-15", checkout="2027-03-18", adults=2)
    assert [(row["site"], row["for"], row["format"]) for row in result["links"]] == [
        ("omio", "ground", "documented"), ("flixbus", "ground", "observed"), ("booking", "stay", "observed"),
        ("airbnb", "stay", "observed"), ("hostelworld", "stay", "observed"), ("vio", "stay", "documented")]
    assert "Omio 当天结果" in result["summary"] and "Hostelworld 搜索结果" in result["summary"] and "Vio 搜索结果" in result["summary"]
    assert result["links"][-1]["url"] == "https://www.vio.com/Hotel/Search?placeId=25007&checkIn=2027-03-15&checkOut=2027-03-18&rooms=2"
    assert all("opened once with an invented search" in row["note"] for row in result["links"] if row["site"] != "booking")
    assert service.store.all("evidence", "alice") == before


def test_a_ground_city_without_an_id_reports_unlinked_instead_of_failing_whole_call(make):
    service = make(anchored_plan(), router=offline)
    unlisted = query(service, "links", legs=[{"from": "Atlantis", "to": "Paris", "date": "2027-03-15", "by": "ground"}])
    assert unlisted["status"] == "links" and unlisted["links"] == []
    assert len(unlisted["unlinked"]) == 1
    assert unlisted["unlinked"][0]["missing"] == ["Atlantis"] and "Atlantis" in unlisted["unlinked"][0]["note"]
    with pytest.raises(ValueError, match="full date"):
        query(service, "links", legs=[{"from": "Paris", "to": "Vienna", "date": "2027-03", "by": "ground"}])
    # Empty or whitespace-only ground endpoints are malformed and must be refused, never swallowed into unlinked.
    for bad_legs in (
        [{"from": "", "to": "Paris", "date": "2027-05-10", "by": "ground"}],
        [{"from": "Paris", "to": "   ", "date": "2027-05-10", "by": "ground"}],
        [
            {"from": "Paris", "to": "Vienna", "date": "2027-05-10", "by": "ground"},
            {"from": "   ", "to": "Berlin", "date": "2027-05-11", "by": "ground"},
        ],
    ):
        with pytest.raises(ValueError, match="non-empty place"):
            query(service, "links", legs=bad_legs)
    with pytest.raises(ValueError, match="by"):
        query(service, "links", legs=[{"from": "Paris", "to": "Vienna", "date": "2027-03-15", "by": "sea"}])
    # a city written in words without by=ground is a flight leg between the two cities' codes (2026-12-12); a name
    # the flight table cannot place is refused, and the refusal names by="ground"
    flight = query(service, "links", legs=[{"from": "Paris", "to": "Vienna", "date": "2027-03-15"}])
    assert flight["codes"] == {"Paris": "PAR", "Vienna": "VIE"}
    with pytest.raises(ValueError, match='by=\\"ground\\"|by="ground"'):
        query(service, "links", legs=[{"from": "Atlantis", "to": "Vienna", "date": "2027-03-15"}])


def test_a_leg_by_bus_or_train_is_a_ground_leg_and_by_flight_an_air_one(make):
    """One replay sent by="bus" and was refused (2026-12-12): the words hosts use for a leg's way are taken."""
    service = make(anchored_plan(), router=offline)
    for by in ("bus", "Train", "coach"):
        rows = query(service, "links", legs=[{"from": "Paris", "to": "Vienna", "date": "2027-03-15", "by": by}])["links"]
        assert {row["site"] for row in rows} == {"omio", "flixbus"}
    rows = query(service, "links", legs=[{"from": "LHR", "to": "JFK", "date": "2027-03-15", "by": "flight"}])["links"]
    assert {row["for"] for row in rows} == {"flight"}
