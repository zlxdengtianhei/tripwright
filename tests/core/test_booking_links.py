"""A recorded fare keeps a working link (or drops an unusable one without losing the price) (PR #41 + follow-up).

Virail's bookingUrl is mostly an Awin or Impact tracking link of about 600 characters, and hosts cut, garbled, or
invented them. Whole Awin links unwrap to their https FlixBus page; whole Omio tokens and the service's own prefilled
pages are kept as given; cut, token-incomplete, or made-up links no longer refuse and drop the fare — the fare is
accepted with the service's prefilled search page for that leg and day (or without a link when origin/destination/date
or city IDs are unavailable), and the receipt explains what changed and why. Offline; invented 2027 trips only."""
from __future__ import annotations

import asyncio
import base64
import json
from pathlib import Path

import pytest

from tripwright import booking_links
from tripwright.render import links as render_links
from tripwright.service import Tripwright
from tripwright.storage import Store

LINKS = json.loads((Path(__file__).parents[1] / "fixtures" / "virail_booking_urls.json").read_text(encoding="utf-8"))
FLIXBUS_SALZBURG_VENICE = ("https://shop.global.flixbus.com/search?departureCity=1554&departureStation=22638&arrivalCity=2155"
                           "&arrivalStation=3758&rideDate=12.05.2027&adult=1")


@pytest.fixture
def service(tmp_path, monkeypatch):
    monkeypatch.setenv("TRIPWRIGHT_NOW", "2027-03-01T10:00:00+01:00")
    made = Tripwright(Store(tmp_path / "links.sqlite3"))
    yield made
    made.jobs.stop()


def fare(url: str, **more) -> dict:
    return dict(dict(type="fare", read_from="connector", url=url, quote="price 24.99 EUR",
                     claim="Bus Salzburg → Venice 2027-05-12, 1 adult"), **more)


def record(service, arguments: dict) -> dict:
    return asyncio.run(service.query("alice", "web_evidence", arguments))


# --- PR #41 unchanged behaviors: whole Awin, whole Omio, other links, https check, loop test --------------------------

def test_a_whole_awin_link_is_stored_as_the_flixbus_page_inside_it():
    outcome = booking_links.resolve(LINKS["awin_whole"])
    assert outcome.action == "unwrapped"
    assert outcome.url.startswith("https://shop.global.flixbus.com/search?departureCity=1394&")
    assert "arrivalCity=94&" in outcome.url and "rideDate=09.04.2027" in outcome.url


@pytest.mark.parametrize("name", ["awin_trimmed_target_whole", "awin_trimmed_with_uid"])
def test_an_awin_link_trimmed_after_its_page_still_gives_the_page(name):
    outcome = booking_links.resolve(LINKS[name])
    assert outcome.action == "unwrapped"
    assert outcome.url.startswith("https://shop.global.flixbus.com/search?")
    assert all(part in outcome.url for part in ("departureCity=", "arrivalCity=", "rideDate="))


def test_the_stored_fare_has_the_flixbus_page_and_the_answer_cites_it(service):
    result = record(service, fare(LINKS["awin_trimmed_target_whole"]))
    assert result["status"] == "sourced" and result["evidence"]["url"] == FLIXBUS_SALZBURG_VENICE
    assert result["evidence"]["source"] == "shop.global.flixbus.com" and FLIXBUS_SALZBURG_VENICE in result["cite"]
    assert "link_note" not in result


def test_a_whole_omio_link_is_kept_as_given(service):
    assert booking_links.resolve(LINKS["omio_impact_whole"]).url == LINKS["omio_impact_whole"]
    res = record(service, fare(LINKS["omio_impact_whole"]))
    assert res["evidence"]["url"] == LINKS["omio_impact_whole"] and "link_note" not in res


@pytest.mark.parametrize("name", ["kombo", "tictactrip", "partner_bahn", "flixbus_page", "omio_home"])
def test_other_links_are_stored_as_given(service, name):
    res = record(service, fare(LINKS[name]))
    assert res["evidence"]["url"] == LINKS[name] and "link_note" not in res


@pytest.mark.parametrize("url", [
    "https://www.kiwi.com/en/booking?token=invented-2027-token",
    "https://www.trivago.com/en-US/oar/hotel-invented?search=2027",
])
def test_flight_and_stay_links_are_stored_as_given(service, url):
    res = record(service, fare(url))
    assert res["evidence"]["url"] == url and "link_note" not in res


def test_a_normal_answer_says_nothing_new(service):
    plain = record(service, fare(LINKS["flixbus_page"]))
    rewritten = record(service, fare(LINKS["awin_whole"], claim="Bus Vienna → Munich 2027-04-09, 1 adult"))
    assert set(plain) == set(rewritten)
    assert "Awin" not in json.dumps(rewritten) and "ued" not in rewritten["summary"]


def test_only_fares_are_read(service):
    arguments = dict(fare(LINKS["awin_cut_in_date"]), type="price", claim="Entrance fee, 2027")
    res = record(service, arguments)
    assert res["evidence"]["url"] == LINKS["awin_cut_in_date"] and "link_note" not in res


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


@pytest.mark.parametrize("target", [
    f"javascript://{PAGE}", f"javascript://{PAGE}#%0Aalert(1)", f"data://{PAGE}",
    f"ftp://{PAGE}", f"//{PAGE}", f"http://{PAGE}", f"https://evil.example@{PAGE}",
    f"https://shop.global.flixbus.com:9999/search?departureCity=1394&arrivalCity=94&rideDate=09.04.2027",
    f"https://evilflixbus.com/search?departureCity=1394&arrivalCity=94&rideDate=09.04.2027",
])
def test_only_an_https_flixbus_page_is_taken_out_of_an_awin_link(service, target):
    stored = record(service, fare(awin(target)))["evidence"]["url"]
    assert stored == awin(target) and stored.startswith("https://www.awin1.com/")


def test_a_rewritten_address_is_checked_like_a_given_one(service, monkeypatch):
    monkeypatch.setattr(booking_links, "resolve",
                        lambda url, **kw: booking_links.LinkOutcome(url=f"javascript://{PAGE}", action="unwrapped"))
    with pytest.raises(ValueError, match="must be an http or https address with a host"):
        record(service, fare(LINKS["flixbus_page"]))


def test_non_http_url_is_still_refused(service):
    with pytest.raises(ValueError, match="must be an http or https address with a host"):
        record(service, fare("javascript://shop.global.flixbus.com/search"))


def test_a_site_that_only_contains_omio_in_its_name_is_not_read_as_omio(service):
    url = "https://omio.com.example.org/links/anything"
    res = record(service, fare(url))
    assert res["evidence"]["url"] == url and "link_note" not in res


def test_omios_own_search_widget_link_is_stored(service):
    url = ("https://www.omio.com/links/626fa8a9-f982-43d0-ace9-9a13f6b14612?departurePosTerm=Paris&arrivalPosTerm=Lyon"
           "&departureDate=2027-05-10&currency=EUR")
    for read_from in ("connector", "page"):
        res = record(service, fare(url, read_from=read_from))
        assert res["evidence"]["url"] == url and "link_note" not in res


def test_every_link_the_service_gives_can_be_recorded(service):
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
            assert "link_note" not in stored, row["site"]


# --- PR B follow-up: accept fare, replace bad link with prefilled page, or drop link when unbuildable -----------------

@pytest.mark.parametrize("name", ["awin_cut_in_date", "awin_without_target"])
def test_repro_cut_awin_link_is_accepted_and_replaced_with_prefilled_page(service, name):
    expected = render_links.flixbus_trip("Salzburg", "Venice", "2027-05-12")
    res = record(service, fare(LINKS[name], date="2027-05-12", **{"from": "Salzburg", "to": "Venice"}))
    assert res["status"] == "sourced"
    assert res["evidence"]["url"] == expected
    assert res["evidence"]["source"] == "shop.global.flixbus.com"
    assert expected in res["cite"]
    assert res["link_note"]["action"] == "replaced"
    assert res["link_note"]["url"] == expected and res["link_note"]["reason"]
    assert "预填搜索页" in res["summary"]


@pytest.mark.parametrize("name", ["omio_impact_token_cut", "omio_impact_without_target",
                                  "omio_impact_made_up", "omio_links_made_up"])
def test_repro_cut_or_made_up_omio_link_is_accepted_and_replaced_with_prefilled_page(service, name):
    expected = render_links.omio_trip("Salzburg", "Venice", "2027-05-12")
    # Also works when origin/destination/date come only from `claim` (no structured from/to/date!)
    res = record(service, fare(LINKS[name]))
    assert res["status"] == "sourced"
    assert res["evidence"]["url"] == expected
    assert res["evidence"]["source"] == "www.omio.com"
    assert expected in res["cite"]
    assert res["link_note"]["action"] == "replaced"
    assert res["link_note"]["url"] == expected and res["link_note"]["reason"]
    assert "预填搜索页" in res["summary"]


def test_repro_bad_link_with_chinese_claim_and_station_names_builds_prefilled_page(service):
    expected_zh = render_links.omio_trip("Vienna", "Munich", "2027-04-09")
    res_zh = record(service, fare(LINKS["omio_links_made_up"], claim="火车 维也纳→慕尼黑 2027-04-09，1 人"))
    assert res_zh["status"] == "sourced" and res_zh["evidence"]["url"] == expected_zh

    expected_st = render_links.omio_trip("Paris", "Lyon", "2027-05-10")
    res_st = record(service, fare(LINKS["omio_impact_token_cut"],
                                  claim="TGV Paris Gare de Lyon → Lyon Part-Dieu 2027-05-10, 1 adult"))
    assert res_st["status"] == "sourced" and res_st["evidence"]["url"] == expected_st


def test_awin_bad_link_falls_back_to_omio_when_city_has_no_flixbus_id(service):
    # Galway is in ground_cities.yaml with Omio only (no FlixBus ID)
    expected = render_links.omio_trip("Galway", "Dublin", "2027-06-10")
    assert expected and render_links.flixbus_trip("Galway", "Dublin", "2027-06-10") is None
    res = record(service, fare(LINKS["awin_without_target"], date="2027-06-10",
                               claim="Bus Galway → Dublin 2027-06-10", **{"from": "Galway", "to": "Dublin"}))
    assert res["status"] == "sourced" and res["evidence"]["url"] == expected
    assert res["link_note"]["action"] == "replaced"


def test_capital_letters_and_trailing_dot_still_detected_and_replaced(service):
    upper = "HTTPS://WWW.AWIN1.COM" + LINKS["awin_whole"][len("https://www.awin1.com"):]
    res_ok = record(service, fare(upper))
    assert res_ok["evidence"]["url"].startswith("https://shop.global.flixbus.com/search?")
    assert "link_note" not in res_ok

    expected_bus = render_links.flixbus_trip("Salzburg", "Venice", "2027-05-12")
    expected_omio = render_links.omio_trip("Salzburg", "Venice", "2027-05-12")
    for cut, expected in (
        (LINKS["awin_without_target"].replace("https://", "HTTPS://"), expected_bus),
        (LINKS["awin_without_target"].replace("www.awin1.com", "www.awin1.com."), expected_bus),
        (LINKS["omio_impact_token_cut"].replace("omio.sjv.io", "omio.sjv.io."), expected_omio),
    ):
        res = record(service, fare(cut))
        assert res["status"] == "sourced"
        assert res["evidence"]["url"] == expected
        assert res["link_note"]["action"] == "replaced"


@pytest.mark.parametrize("ride", ["31.02.2027", "29.02.2027", "2027-04-09", "9.4.2027"])
def test_a_flixbus_page_without_a_real_date_is_replaced_not_kept_raw(ride):
    bad_url = awin(f"https://shop.global.flixbus.com/search?departureCity=1&arrivalCity=2&rideDate={ride}")
    outcome = booking_links.resolve(bad_url, origin="Vienna", destination="Munich", day="2027-04-09")
    assert outcome.action == "replaced"
    assert outcome.url == render_links.flixbus_trip("Vienna", "Munich", "2027-04-09")
    good = booking_links.resolve(
        awin("https://shop.global.flixbus.com/search?departureCity=1&arrivalCity=2&rideDate=29.02.2028"))
    assert good.action == "unwrapped" and "rideDate=29.02.2028" in good.url


@pytest.mark.parametrize("bad", [
    dict(signature="s" * 42), dict(signature="s" * 44), dict(payload=dict(TRIP, departureDate="2027-02-31")),
    dict(payload=dict(TRIP, departurePosition="")), dict(payload=dict(TRIP, arrivalPosition=None)),
    dict(header="not-json"),
])
def test_an_omio_token_that_is_not_whole_is_replaced_when_leg_known(bad):
    payload = bad.get("payload", TRIP)
    made = token(payload, signature=bad.get("signature", "s" * 43))
    if bad.get("header"):
        made = "bm90LWpzb24" + made[made.index("."):]
    good_url = f"https://www.omio.com/links/{token(TRIP)}"
    assert booking_links.resolve(good_url).url == good_url
    outcome = booking_links.resolve(f"https://www.omio.com/links/{made}",
                                    origin="Paris", destination="Lyon", day="2027-04-09")
    assert outcome.action == "replaced"
    assert outcome.url == render_links.omio_trip("Paris", "Lyon", "2027-04-09")


def test_repro_bad_link_missing_date_or_route_or_unlisted_city_accepts_fare_without_link(service):
    # 1. Missing date
    no_date = record(service, fare(LINKS["omio_impact_token_cut"], claim="Train Salzburg → Venice, 1 adult"))
    assert no_date["status"] == "sourced"
    assert no_date["evidence"]["url"] is None
    assert no_date["evidence"]["source"] == "omio.com"
    assert "None" not in no_date["cite"] and "omio.com" in no_date["cite"]
    assert no_date["link_note"]["action"] == "dropped"
    assert "不带链接" in no_date["summary"]

    # 2. Missing origin/destination
    no_route = record(service, fare(LINKS["awin_cut_in_date"], date="2027-05-12", claim="Bus 24.99 EUR, 1 adult"))
    assert no_route["status"] == "sourced"
    assert no_route["evidence"]["url"] is None
    assert "None" not in no_route["cite"]
    assert no_route["link_note"]["action"] == "dropped"
    assert "不带链接" in no_route["summary"]

    # 3. Unlisted city (cannot build prefilled ground page)
    unlisted = record(service, fare(LINKS["omio_links_made_up"], date="2027-05-12",
                                    claim="Bus Smallville → Nowhereburg 2027-05-12",
                                    **{"from": "Smallville", "to": "Nowhereburg"}))
    assert unlisted["status"] == "sourced"
    assert unlisted["evidence"]["url"] is None
    assert "None" not in unlisted["cite"]
    assert unlisted["link_note"]["action"] == "dropped"

    # 4. Recording the exact same dropped fare again deduplicates cleanly without crashing
    dup = record(service, fare(LINKS["omio_impact_token_cut"], claim="Train Salzburg → Venice, 1 adult"))
    assert dup["reused"] is True and dup["evidence"]["url"] is None and dup["link_note"]["action"] == "dropped"

    # 5. Saved recall finds a url=None fare cleanly
    found = asyncio.run(service.query("alice", "saved", dict(text="24.99")))
    assert found["evidence"]["value"]


def test_english_receipts_for_replaced_and_dropped_links(service):
    service.turn("alice", "Compare train prices from Paris to Lyon", "en-1")
    replaced = record(service, fare(LINKS["omio_links_made_up"], date="2027-05-10",
                                    claim="Train Paris → Lyon 2027-05-10", **{"from": "Paris", "to": "Lyon"}))
    assert replaced["link_note"]["action"] == "replaced"
    assert "prefilled search page" in replaced["summary"]

    dropped = record(service, fare(LINKS["omio_impact_token_cut"], claim="Train ticket, 1 adult"))
    assert dropped["link_note"]["action"] == "dropped" and dropped["evidence"]["url"] is None
    assert "without a link" in dropped["summary"] and "None" not in dropped["cite"]


def test_invalid_date_argument_is_still_refused(service):
    with pytest.raises(ValueError, match="arguments.date must be YYYY-MM-DD"):
        record(service, fare(LINKS["awin_cut_in_date"], date="2027-02-31"))


def test_iata_codes_and_round_trip_claim_build_prefilled_page(service):
    expected = render_links.omio_trip("Vienna", "Munich", "2027-04-09")
    res_iata = record(service, fare(LINKS["omio_links_made_up"], date="2027-04-09",
                                    claim="Train VIE → MUC 2027-04-09", **{"from": "VIE", "to": "MUC"}))
    assert res_iata["status"] == "sourced" and res_iata["evidence"]["url"] == expected

    res_rt = record(service, fare(LINKS["omio_impact_token_cut"],
                                  claim="Train Vienna → Munich 2027-04-09, return Munich → Vienna 2027-04-12"))
    assert res_rt["status"] == "sourced" and res_rt["evidence"]["url"] == expected


def test_deferred_other_trip_fare_with_bad_link_still_replaces_and_notes(tmp_path, monkeypatch):
    from tripwright.repo.workspace import init as init_repo

    monkeypatch.setenv("TRIPWRIGHT_NOW", "2027-02-01T10:00:00+01:00")
    repo = init_repo(tmp_path / "repo", timezone="UTC")
    store = Store(repo.state_path)
    svc = Tripwright(store, repository=repo)
    try:
        for tid, start, end, area in (
            ("2027-03-paris", "2027-03-10", "2027-03-12", "paris"),
            ("2027-05-venice", "2027-05-10", "2027-05-14", "venice"),
        ):
            t = svc.turn("local", f"Open {tid}", new_trip=tid, scenario="plan")
            d = svc.propose("local", ctx_id=t["ctx_id"], base_version=0, plan=dict(
                id=tid, title=tid, start=start, end=end, timezone="Europe/Paris", areas=[area],
                people=[dict(id="p1", name="Alex")], days=[dict(date=start, title=start, area=area)],
            ))
            svc.commit("local", d["draft_id"], accept_unverified=True)
            svc.committer.flush(push=False)
        svc.turn("local", "Stay on Paris", trip="2027-03-paris", scenario="plan")
        res = asyncio.run(svc.query("local", "web_evidence", fare(
            LINKS["omio_links_made_up"], date="2027-05-12", **{"from": "Salzburg", "to": "Venice"},
        )))
        expected = render_links.omio_trip("Salzburg", "Venice", "2027-05-12")
        assert res["trip_mismatch"]["target"] == "2027-05-venice"
        assert res["evidence"]["url"] == expected and res["link_note"]["action"] == "replaced"
        assert "prefilled search page" in res["summary"]
    finally:
        svc.committer.flush(push=False)
        svc.jobs.stop()
        store.close()

