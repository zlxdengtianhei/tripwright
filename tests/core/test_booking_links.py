"""A recorded fare keeps a link that opens the seller's page (2026-12-15).

In a replay, 9 of 21 ground fares recorded from Virail had links that did not open: Awin tracking links cut short,
an Omio token copied wrong, Omio links Virail never gave. The links below are the ones Virail returned and hosts
recorded there (invented 2027 trips; two are cut further by hand). Offline."""
from __future__ import annotations

import asyncio
import base64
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


# --- second review (2026-12-15): probes that must hold, and the loop from `links` back into a recorded fare ----------

AWIN = "https://www.awin1.com/cread.php?awinmid=112620&awinaffid=758101&ued="
PAGE = "shop.global.flixbus.com/search?departureCity=1394&arrivalCity=94&rideDate=09.04.2027"


def awin(target: str) -> str:
    from urllib.parse import quote
    return AWIN + quote(target, safe="")


def token(payload: dict, *, header: dict | None = None, signature: str = "s" * 43) -> str:
    def part(value: dict) -> str:
        return base64.urlsafe_b64encode(json.dumps(value).encode()).decode().rstrip("=")
    return f"{part(header or {'alg': 'HS256', 'typ': 'JWT'})}.{part(payload)}.{signature}"


TRIP = dict(departureDate="2027-04-09", departurePosition=368586, arrivalPosition=376946)


@pytest.mark.parametrize("target", [f"javascript://{PAGE}", f"javascript://{PAGE}#%0Aalert(1)", f"data://{PAGE}",
                                    f"ftp://{PAGE}", f"//{PAGE}", f"http://{PAGE}", f"https://evil.example@{PAGE}",
                                    f"https://shop.global.flixbus.com:9999/search?departureCity=1394&arrivalCity=94"
                                    f"&rideDate=09.04.2027", f"https://evilflixbus.com/search?departureCity=1394"
                                    f"&arrivalCity=94&rideDate=09.04.2027"])
def test_only_an_https_flixbus_page_is_taken_out_of_an_awin_link(service, target):
    # anything else keeps the Awin link as given: no other scheme, user part, port or site reaches the record
    stored = record(service, fare(awin(target)))["evidence"]["url"]
    assert stored == awin(target) and stored.startswith("https://www.awin1.com/")


def test_a_rewritten_address_is_checked_like_a_given_one(service, monkeypatch):
    # whatever a rewriter returns, a non-http address is refused, not stored
    monkeypatch.setattr(booking_links, "kept", lambda url, day=None: f"javascript://{PAGE}")
    with pytest.raises(ValueError, match="must be an http or https address with a host"):
        record(service, fare(LINKS["flixbus_page"]))


def test_capital_letters_and_a_trailing_dot_do_not_skip_the_reading(service):
    upper = "HTTPS://WWW.AWIN1.COM" + LINKS["awin_whole"][len("https://www.awin1.com"):]
    assert record(service, fare(upper))["evidence"]["url"].startswith("https://shop.global.flixbus.com/search?")
    for cut in (LINKS["awin_without_target"].replace("https://", "HTTPS://"),
                LINKS["awin_without_target"].replace("www.awin1.com", "www.awin1.com."),
                LINKS["omio_impact_token_cut"].replace("omio.sjv.io", "omio.sjv.io.")):
        with pytest.raises(ValueError, match="Invalid query arguments: arguments.url is an"):
            record(service, fare(cut))


def test_a_site_that_only_contains_omio_in_its_name_is_not_read_as_omio(service):
    url = "https://omio.com.example.org/links/anything"
    assert record(service, fare(url))["evidence"]["url"] == url


def test_a_bad_date_is_not_put_into_the_suggested_page(service):
    with pytest.raises(ValueError) as refused:
        record(service, fare(LINKS["awin_cut_in_date"], date="2027-02-31"))
    assert "rideDate=<DD.MM.YYYY>" in str(refused.value) and "31.02.2027" not in str(refused.value)


def test_omios_own_search_widget_link_is_stored(service):
    url = ("https://www.omio.com/links/626fa8a9-f982-43d0-ace9-9a13f6b14612?departurePosTerm=Paris&arrivalPosTerm=Lyon"
           "&departureDate=2027-05-10&currency=EUR")
    for read_from in ("connector", "page"):
        assert record(service, fare(url, read_from=read_from))["evidence"]["url"] == url


@pytest.mark.parametrize("ride", ["31.02.2027", "29.02.2027", "2027-04-09", "9.4.2027"])
def test_a_flixbus_page_without_a_real_date_is_refused(ride):
    with pytest.raises(booking_links.Unusable, match="lacks rideDate"):
        booking_links.kept(awin(f"https://shop.global.flixbus.com/search?departureCity=1&arrivalCity=2&rideDate={ride}"))
    assert "rideDate=29.02.2028" in booking_links.kept(
        awin("https://shop.global.flixbus.com/search?departureCity=1&arrivalCity=2&rideDate=29.02.2028"))


@pytest.mark.parametrize("bad", [
    dict(signature="s" * 42), dict(signature="s" * 44), dict(payload=dict(TRIP, departureDate="2027-02-31")),
    dict(payload=dict(TRIP, departurePosition="")), dict(payload=dict(TRIP, arrivalPosition=None)),
    dict(header="not-json")])
def test_an_omio_token_that_is_not_whole_is_refused(bad):
    payload = bad.get("payload", TRIP)
    made = token(payload, signature=bad.get("signature", "s" * 43))
    if bad.get("header"):
        made = "bm90LWpzb24" + made[made.index("."):]
    assert booking_links.kept(f"https://www.omio.com/links/{token(TRIP)}") == f"https://www.omio.com/links/{token(TRIP)}"
    with pytest.raises(booking_links.Unusable):
        booking_links.kept(f"https://www.omio.com/links/{made}")


def test_every_link_the_service_gives_can_be_recorded(service):
    # the loop: each prefilled page of `links` (flights, Omio and FlixBus for a ground leg, stays) is a fare record
    result = asyncio.run(service.query("alice", "links", dict(
        legs=[dict(**{"from": "London", "to": "Paris", "date": "2027-05-08"}),
              dict(**{"from": "Paris", "to": "Lyon", "date": "2027-05-10", "by": "ground"})],
        place="Lyon", checkin="2027-05-10", checkout="2027-05-12")))
    sites = {row["site"] for row in result["links"]}
    assert {"skyscanner", "google-flights", "omio", "flixbus", "booking", "airbnb"} <= sites
    for row in result["links"]:
        for read_from in ("connector", "page"):
            stored = record(service, fare(row["url"], read_from=read_from, claim=f"{row['site']} 2027-05-10 {read_from}"))
            assert stored["evidence"]["url"] == row["url"], row["site"]
