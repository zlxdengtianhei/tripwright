"""A recorded fare keeps a link that opens the seller's page (2026-12-15).

In a replay, 9 of 21 ground fares recorded from Virail had links that did not open: Awin tracking links cut short,
an Omio token copied wrong, Omio links Virail never gave. The links below are the ones Virail returned and hosts
recorded there (invented 2027 trips; two are cut further by hand). Offline."""
from __future__ import annotations

import asyncio
import json
from pathlib import Path

import pytest

from tripwright import booking_links
from tripwright.service import Tripwright
from tripwright.storage import Store

LINKS = json.loads((Path(__file__).parents[1] / "fixtures" / "virail_booking_urls.json").read_text(encoding="utf-8"))
FLIXBUS_SALZBURG_VENICE = ("https://shop.global.flixbus.com/search?departureCity=1554&departureStation=22638&arrivalCity=2155"
                           "&arrivalStation=3758&rideDate=12.05.2027&adult=1")


@pytest.fixture
def service(tmp_path):
    made = Tripwright(Store(tmp_path / "links.sqlite3"))
    yield made
    made.jobs.stop()


def fare(url: str, **more) -> dict:
    return dict(dict(type="fare", read_from="connector", url=url, quote="price 24.99 EUR",
                     claim="Bus Salzburg → Venice 2027-05-12, 1 adult"), **more)


def record(service, arguments: dict) -> dict:
    return asyncio.run(service.query("alice", "web_evidence", arguments))


def test_a_whole_awin_link_is_stored_as_the_flixbus_page_inside_it():
    kept = booking_links.kept(LINKS["awin_whole"])
    assert kept.startswith("https://shop.global.flixbus.com/search?departureCity=1394&")
    assert "arrivalCity=94&" in kept and "rideDate=09.04.2027" in kept


@pytest.mark.parametrize("name", ["awin_trimmed_target_whole", "awin_trimmed_with_uid"])
def test_an_awin_link_trimmed_after_its_page_still_gives_the_page(name):
    kept = booking_links.kept(LINKS[name])
    assert kept.startswith("https://shop.global.flixbus.com/search?")
    assert all(part in kept for part in ("departureCity=", "arrivalCity=", "rideDate="))


def test_the_stored_fare_has_the_flixbus_page_and_the_answer_cites_it(service):
    result = record(service, fare(LINKS["awin_trimmed_target_whole"]))
    assert result["status"] == "sourced" and result["evidence"]["url"] == FLIXBUS_SALZBURG_VENICE
    assert result["evidence"]["source"] == "shop.global.flixbus.com" and FLIXBUS_SALZBURG_VENICE in result["cite"]


def test_an_awin_link_cut_in_its_date_is_refused_with_the_page_to_record(service):
    with pytest.raises(ValueError) as refused:
        record(service, fare(LINKS["awin_cut_in_date"], date="2027-05-12"))
    said = str(refused.value)
    assert "lacks rideDate (DD.MM.YYYY)" in said and "cut when copied" in said
    # the page to record instead, with the cities from the link and the date the host gave
    assert "https://shop.global.flixbus.com/search?departureCity=1554&arrivalCity=2155&rideDate=12.05.2027" in said
    assert 'query(kind="links")' in said


def test_an_awin_link_without_its_target_is_refused():
    with pytest.raises(booking_links.Unusable, match="without its target"):
        booking_links.kept(LINKS["awin_without_target"])


def test_a_whole_omio_link_is_kept_as_given(service):
    assert booking_links.kept(LINKS["omio_impact_whole"]) == LINKS["omio_impact_whole"]
    assert record(service, fare(LINKS["omio_impact_whole"]))["evidence"]["url"] == LINKS["omio_impact_whole"]


@pytest.mark.parametrize("name", ["omio_impact_token_cut", "omio_impact_without_target", "omio_impact_made_up",
                                  "omio_links_made_up"])
def test_a_cut_or_made_up_omio_link_is_refused(service, name):
    with pytest.raises(ValueError, match="is an Omio link whose token is cut, garbled or not one the fare tool gave"):
        record(service, fare(LINKS[name]))


@pytest.mark.parametrize("name", ["kombo", "tictactrip", "partner_bahn", "flixbus_page", "omio_home"])
def test_other_links_are_stored_as_given(service, name):
    assert record(service, fare(LINKS[name]))["evidence"]["url"] == LINKS[name]


@pytest.mark.parametrize("url", [
    "https://www.kiwi.com/en/booking?token=invented-2027-token", "https://www.trivago.com/en-US/oar/hotel-invented?search=2027"])
def test_flight_and_stay_links_are_stored_as_given(service, url):
    assert record(service, fare(url))["evidence"]["url"] == url


def test_a_normal_answer_says_nothing_new(service):
    # the same answer as for any link: no word about the rewrite
    plain = record(service, fare(LINKS["flixbus_page"]))
    rewritten = record(service, fare(LINKS["awin_whole"], claim="Bus Vienna → Munich 2027-04-09, 1 adult"))
    assert set(plain) == set(rewritten)
    assert "Awin" not in json.dumps(rewritten) and "ued" not in rewritten["summary"]


def test_only_fares_are_read(service):
    # a standing price keeps whatever link it was given
    arguments = dict(fare(LINKS["awin_cut_in_date"]), type="price", claim="Entrance fee, 2027")
    assert record(service, arguments)["evidence"]["url"] == LINKS["awin_cut_in_date"]
