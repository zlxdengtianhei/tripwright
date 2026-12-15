"""Ground city expansion, sourced Omio stations, graceful ground/fare fallback, and P2/P3/P4 regressions (2026-12-14).

All examples use invented 2027 itineraries. Covers:
- the six host-reported station / out-of-table examples:
  links ground: Roma Termini, Palermo Centrale, Galway (plus Lisboa Santa Apolónia, Porto Campanhã)
  fare from/to: Amsterdam Centraal (sourced station -> AMS); Prague hl.n. & Frankfurt Hbf (not verbatim in Omio ->
  kept without dropping the fare and marked unmatched, while Omio's exact Praha hlavní nádraží & Frankfurt (Main) Hbf
  resolve to PRG & FRA)
- boundary cases: same-name foreign cities, bare station names without city, airport names in ground legs,
  out-of-table small towns
- Probe 1 (P2): all 16 non-matching / cross-continent / foreign-qualified / airport-in-ground names + baseline airport
  probes + E2E Frankfurt (Oder) + FRA->JFK no phantom stay + San Sebastián de los Reyes no phantom EAS stay
- Full-table scan: ALL non-European city names, aliases, and airport names in flight_places.tsv + a trailing word must
  NEVER resolve to any European ground city
- Probe 2 (P2+P4): table hygiene (no wrong-city aliases, no admin suffixes, no broken/mixed scripts, no cross-country
  conflicts with flight_places.tsv, no duplicate FlixBus UUIDs, fixed Freiburg/Offenbach/Amadora/Queluz/Boulogne/Mestre)
- Probe 3 (P3): empty / whitespace ground endpoints are refused, never swallowed into unlinked
- Offline reproducibility of scripts/build_ground_cities.py including `--check` negative tests (mutated YAML & source)
"""
from __future__ import annotations

import asyncio
import hashlib
import json
import re
import sys
from pathlib import Path

import pytest

from test_a3_anchor_deadline import anchored_plan
from test_a5_latest_and_evidence import make, query  # noqa: F401
from test_links_and_fares import offline
from tripwright import fares, stays
from tripwright.render import links


def fare_with(service, claim: str, *, quote: str = "55 EUR", url: str | None = None, **extra) -> dict:
    args = dict(
        fares.RECORD["en"]["arguments"],
        url=url or f"https://www.omio.com/u/{abs(hash((claim, tuple(sorted(extra.items())))))}",
        quote=quote,
        claim=claim,
        **extra,
    )
    return asyncio.run(service.query("alice", "web_evidence", args))


# --- 1. Six real host examples + sourced Omio stations ---------------------------------------------------------------


def test_six_host_examples_links_and_fare_from_to(make, monkeypatch):
    monkeypatch.setenv("TRIPWRIGHT_NOW", "2027-03-01T10:00:00+01:00")
    service = make(anchored_plan(), router=offline)

    # links ground: Roma Termini, Palermo Centrale -> Omio + FlixBus via sourced station entries
    res_it = query(
        service, "links",
        legs=[{"from": "Roma Termini", "to": "Palermo Centrale", "date": "2027-05-10", "by": "ground"}],
    )
    assert res_it["status"] == "links" and "unlinked" not in res_it
    assert [(row["site"], row["for"]) for row in res_it["links"]] == [("omio", "ground"), ("flixbus", "ground")]
    assert "departurePosTerm=Rome" in res_it["links"][0]["url"]
    assert "arrivalPosTerm=Palermo" in res_it["links"][0]["url"]

    # links ground: Lisboa Santa Apolónia -> Porto Campanhã (sourced Omio stations, folded match)
    res_pt = query(
        service, "links",
        legs=[{"from": "Lisboa Santa Apolónia", "to": "Porto Campanhã", "date": "2027-05-11", "by": "train"}],
    )
    assert res_pt["status"] == "links" and "unlinked" not in res_pt
    assert "departurePosTerm=Lisbon" in res_pt["links"][0]["url"]
    assert "arrivalPosTerm=Porto" in res_pt["links"][0]["url"]

    # links ground: Galway -> in expanded table with Omio (no FlixBus in Ireland for Galway), succeeds cleanly
    res_ie = query(
        service, "links",
        legs=[{"from": "Galway", "to": "Dublin", "date": "2027-05-12", "by": "train"}],
    )
    assert res_ie["status"] == "links" and "unlinked" not in res_ie
    assert [(row["site"], row["for"]) for row in res_ie["links"]] == [("omio", "ground")]
    assert "departurePosTerm=Galway" in res_ie["links"][0]["url"]
    assert "arrivalPosTerm=Dublin" in res_ie["links"][0]["url"]

    # fare from/to: exact sourced Omio stations resolve cleanly without prefix guessing
    assert links.fare_place("Amsterdam Centraal", field="to") == "AMS"
    assert links.fare_place("Frankfurt (Main) Hbf", field="from") == "FRA"
    assert links.fare_place("Praha hlavní nádraží", field="from") == "PRG"
    assert links.fare_place("Prague hlavní nádraží", field="from") == "PRG"
    assert links.fare_place("Basel SBB", field="from") == "Basel"

    # Unlisted abbreviations ("Prague hl.n.", "Frankfurt Hbf") are NOT prefix-guessed (D-53: never risk
    # Frankfurt (Oder) -> FRA); fares are still recorded cleanly with `unmatched`, and exact-name stays work.
    for abbr in ("Prague hl.n.", "Frankfurt Hbf"):
        with pytest.raises(links.UnmatchedPlace):
            links.fare_place(abbr, field="from")

    svc_stay = make(None, router=offline)
    f1 = fare_with(
        svc_stay, "EuroCity Prague hl.n. to Frankfurt Hbf, 2027-06-10",
        quote="49 EUR", **{"date": "2027-06-10", "from": "Prague hl.n.", "to": "Frankfurt Hbf"},
    )
    assert f1["status"] == "sourced"
    assert [u["field"] for u in f1["unmatched"]] == ["from", "to"]
    f2 = fare_with(
        svc_stay, "ICE Frankfurt Hbf to Amsterdam Centraal, 2027-06-11",
        quote="59 EUR", **{"date": "2027-06-11", "from": "Frankfurt Hbf", "to": "Amsterdam Centraal"},
    )
    assert f2["status"] == "sourced"
    assert [u["field"] for u in f2["unmatched"]] == ["from"]
    assert [(n["place"], n["checkin"], n["checkout"]) for n in f2["stay"]["nights"]] == [
        ("Frankfurt Hbf", "2027-06-10", "2027-06-11"),
    ]
    # Next-day flight from AMS triggers Amsterdam overnight cleanly because Amsterdam Centraal resolved to AMS.
    f3 = fare_with(
        svc_stay, "KLM AMS-LHR 2027-06-12",
        quote="95 EUR", **{"date": "2027-06-12", "from": "AMS", "to": "LHR"},
    )
    assert ("Amsterdam", "2027-06-11", "2027-06-12") in [
        (n["place"], n["checkin"], n["checkout"]) for n in f3["stay"]["nights"]
    ]


# --- 2. Probe 1 (P2): Zero prefix mis-recognition across all 16 judge probes + baseline airports ---------------------


def test_probe1_no_cross_city_or_cross_continent_misrecognition(make, monkeypatch):
    monkeypatch.setenv("TRIPWRIGHT_NOW", "2027-03-01T10:00:00+01:00")

    # 1. All 11 judge Probe 1 names that were unrecognized on main (+ 2 non-seed airport probes): NONE match any
    #    ground city, and fare_place matches main (own IATA code or UnmatchedPlace).
    ground_none_and_fare = {
        "San Sebastián de los Reyes": None,
        "Freiburg im Üechtland": None,
        "Valencia Venezuela": None,
        "Cordoba Argentina": None,
        "Brest Belarus": None,
        "Cambridge Massachusetts": None,
        "Reading RDG": None,
        "Aberdeen Regional Airport": "ABZ",
        "Naples FL": None,
        "Porto Santo": "PXO",
        "Warsaw Radom Airport": "RDO",
        "Düsseldorf Weeze": "NRN",
        "Warsaw Modlin Airport": "WMI",
    }
    for name, want_fare in ground_none_and_fare.items():
        assert links.ground_city_lookup(name) is None, f"ground unexpectedly matched {name!r}"
        if want_fare is None:
            with pytest.raises(links.UnmatchedPlace):
                links.fare_place(name, field="from")
        else:
            assert links.fare_place(name, field="from") == want_fare, name

    # 2. Pre-existing main 34-seed ground-leg behavior stays verbatim (neither wider nor narrower than main, D-54)
    #    in ground_city_lookup, while fare_place still uses NO first-word rule (D-53).
    for name, want_ground, want_fare in (
        ("Frankfurt (Oder)", "frankfurt", None),
        ("Frankfurt Oder", "frankfurt", None),
        ("Barcelona Girona", "barcelona", None),
        ("Paris Texas", "paris", None),
        ("London Ontario", "london", None),
        ("Paris Beauvais", "paris", "BVA"),
        ("London Stansted", "london", "STN"),
        ("Milan Malpensa Airport", "milan", "MXP"),
    ):
        assert links.ground_city_lookup(name)["key"] == want_ground, name
        if want_fare is None:
            with pytest.raises(links.UnmatchedPlace):
                links.fare_place(name, field="from")
        else:
            assert links.fare_place(name, field="from") == want_fare, name

    # E2E Probe 1: Berlin -> Frankfurt (Oder) + next-day FRA -> JFK must NOT invent a Frankfurt am Main overnight.
    svc = make(None, router=offline)
    r1 = fare_with(
        svc, "Berlin to Frankfurt (Oder) 2027-06-10",
        quote="29 EUR", url="https://example.com/fo-1",
        **{"date": "2027-06-10", "from": "Berlin", "to": "Frankfurt (Oder)"},
    )
    assert r1["status"] == "sourced" and [u["field"] for u in r1["unmatched"]] == ["to"]
    r2 = fare_with(
        svc, "FRA to JFK 2027-06-11",
        quote="450 EUR", url="https://example.com/fo-2",
        **{"date": "2027-06-11", "from": "FRA", "to": "JFK"},
    )
    assert (r2.get("stay") or {}).get("nights", []) == []

    # Cross-Germany train Frankfurt (Oder) -> Frankfurt am Main must NOT be refused as same place (FRA == FRA).
    r3 = fare_with(
        svc, "Frankfurt (Oder) to Frankfurt am Main 2027-06-12",
        quote="39 EUR", url="https://example.com/fo-3",
        **{"date": "2027-06-12", "from": "Frankfurt (Oder)", "to": "Frankfurt am Main"},
    )
    assert r3["status"] == "sourced" and [u["field"] for u in r3["unmatched"]] == ["from"]

    # Ground leg to San Sebastián de los Reyes + next-day flight from EAS must NOT invent a Donostia-San Sebastián stay.
    svc_es = make(None, router=offline)
    res_es = query(
        svc_es, "links",
        legs=[
            {"from": "Madrid", "to": "San Sebastián de los Reyes", "date": "2027-06-10", "by": "ground"},
            {"from": "EAS", "to": "BCN", "date": "2027-06-11"},
        ],
    )
    assert res_es["status"] == "links"
    assert len(res_es["unlinked"]) == 1 and res_es["unlinked"][0]["missing"] == ["San Sebastián de los Reyes"]
    assert (res_es.get("stay") or {}).get("nights", []) == []


# --- 3. Boundary cases: recognized -> right city; unrecognized -> partial success, never whole-call error ------------


def test_same_name_foreign_cities_never_hijacked_in_links_or_fares(make, monkeypatch):
    monkeypatch.setenv("TRIPWRIGHT_NOW", "2027-03-01T10:00:00+01:00")
    service = make(None, router=offline)

    # Qualified European city succeeds
    assert links.ground_city_lookup("Florence, IT")["key"] == "florence"
    assert links.ground_city_lookup("Birmingham, GB")["key"] == "birmingham"

    # Non-European qualified or non-European multi-word cities must NEVER match European cities
    for foreign in ("Florence, US", "Florence (US)", "London, CA", "London (CA)", "Birmingham, US",
                    "Paris, US", "Paris, Texas", "London, Ontario", "Porto Alegre", "Cambridge Bay",
                    "León de los Aldama"):
        assert links.ground_city_lookup(foreign) is None, foreign

    # In links: foreign ground leg goes to unlinked while flight leg and stay still return cleanly
    res = query(
        service, "links",
        legs=[
            {"from": "CLT", "to": "Florence, US", "date": "2027-07-01"},
            {"from": "Florence, US", "to": "Atlanta", "date": "2027-07-02", "by": "bus"},
        ],
    )
    assert res["status"] == "links"
    assert any(row["site"] == "skyscanner" for row in res["links"])
    assert len(res["unlinked"]) == 1
    assert res["unlinked"][0]["from"] == "Florence, US" and res["unlinked"][0]["to"] == "Atlanta"
    assert "Florence, US" in res["unlinked"][0]["missing"] and "Atlanta" in res["unlinked"][0]["missing"]
    assert [(n["place"], n["checkin"]) for n in res["stay"]["nights"]] == [("Florence", "2027-07-01")]

    # In fare from/to: ambiguous bare name or generic station records fare without dropping it and marks unmatched
    f_ambig = fare_with(
        service, "Coach Birmingham to London 2027-07-05",
        quote="25 GBP", **{"date": "2027-07-05", "from": "Birmingham", "to": "London"},
    )
    assert f_ambig["status"] == "sourced" and f_ambig["evidence"]["from"] == "Birmingham"
    assert [u["field"] for u in f_ambig["unmatched"]] == ["from"]
    assert "BHX" in f_ambig["unmatched"][0]["reason"] and "BHM" in f_ambig["unmatched"][0]["reason"]

    f_ambig_stn = fare_with(
        service, "Train Florence Station to Rome 2027-07-06",
        quote="35 EUR", **{"date": "2027-07-06", "from": "Florence Station", "to": "Rome"},
    )
    assert f_ambig_stn["status"] == "sourced"
    assert [u["field"] for u in f_ambig_stn["unmatched"]] == ["from"]

    # Country-qualified Florence, US resolves to FLO cleanly
    f_us = fare_with(
        service, "Flight CLT to Florence SC 2027-07-07",
        quote="140 USD", **{"date": "2027-07-07", "from": "CLT", "to": "Florence, US"},
    )
    assert f_us["status"] == "sourced" and "unmatched" not in f_us


def test_bare_station_names_without_city_do_not_fail_whole_call(make, monkeypatch):
    monkeypatch.setenv("TRIPWRIGHT_NOW", "2027-03-01T10:00:00+01:00")
    service = make(None, router=offline)

    for bare in ("Termini", "Centrale", "Gare de Lyon", "St Pancras", "Hauptbahnhof"):
        assert links.ground_city_lookup(bare) is None, bare

    # Mixed links call: one bad bare-station ground leg + one valid ground leg + stay
    res = query(
        service, "links",
        legs=[
            {"from": "Gare de Lyon", "to": "Marseille", "date": "2027-08-01", "by": "train"},
            {"from": "Marseille", "to": "Milan", "date": "2027-08-02", "by": "train"},
        ],
        place="Marseille", checkin="2027-08-01", checkout="2027-08-02",
    )
    assert res["status"] == "links"
    assert any(row["site"] == "omio" and "departurePosTerm=Marseille" in row["url"] for row in res["links"])
    assert any(row["site"] == "booking" for row in res["links"])
    assert len(res["unlinked"]) == 1
    assert res["unlinked"][0]["from"] == "Gare de Lyon" and res["unlinked"][0]["missing"] == ["Gare de Lyon"]
    assert [(n["place"], n["checkin"]) for n in res["stay"]["nights"]] == [("Marseille", "2027-08-01")]

    # Fare with bare station at one end keeps the fare, reports unmatched `from`, and still computes overnight at valid `to`
    svc_fare = make(None, router=offline)
    f1 = fare_with(
        svc_fare, "Frecciarossa Termini to Milano Centrale 2027-08-10",
        quote="69 EUR", **{"date": "2027-08-10", "from": "Termini", "to": "Milano Centrale"},
    )
    assert f1["status"] == "sourced"
    assert [u["field"] for u in f1["unmatched"]] == ["from"] and f1["unmatched"][0]["value"] == "Termini"
    f2 = fare_with(
        svc_fare, "Flight MXP to LIS 2027-08-11",
        quote="99 EUR", **{"date": "2027-08-11", "from": "MXP", "to": "LIS"},
    )
    assert [(n["place"], n["checkin"]) for n in f2["stay"]["nights"]] == [("Milan", "2027-08-10")]


def test_airport_names_in_ground_legs(make, monkeypatch):
    monkeypatch.setenv("TRIPWRIGHT_NOW", "2027-03-01T10:00:00+01:00")
    service = make(None, router=offline)

    # Non-seed airport names, bare airport names, and IATA codes never match ground cities.
    for airport in ("Warsaw Radom Airport", "Düsseldorf Weeze", "Warsaw Modlin Airport",
                    "Heathrow Airport", "CDG", "LHR"):
        assert links.ground_city_lookup(airport) is None, airport
    # Main's original 34 seed cities retain legacy first-word behavior (D-54).
    assert links.ground_city_lookup("London Heathrow")["key"] == "london"
    assert links.ground_city_lookup("Paris Charles de Gaulle")["key"] == "paris"

    # Airport names or IATA codes in ground legs do not fail whole call; land in unlinked while flight & stay succeed.
    res = query(
        service, "links",
        legs=[
            {"from": "LHR", "to": "CDG", "date": "2027-09-01"},
            {"from": "Heathrow Airport", "to": "Oxford", "date": "2027-09-01", "by": "bus"},
            {"from": "CDG", "to": "Lyon", "date": "2027-09-02", "by": "train"},
        ],
    )
    assert res["status"] == "links"
    assert any(row["site"] == "skyscanner" for row in res["links"])
    assert len(res["unlinked"]) == 2
    assert res["unlinked"][0]["missing"] == ["Heathrow Airport"]
    assert res["unlinked"][1]["missing"] == ["CDG"]
    assert [(n["place"], n["checkin"]) for n in res["stay"]["nights"]] == [("Paris", "2027-09-01")]


def test_out_of_table_small_towns_keep_other_links_stays_and_fares(make, monkeypatch):
    monkeypatch.setenv("TRIPWRIGHT_NOW", "2027-03-01T10:00:00+01:00")
    service = make(None, router=offline)

    # Single ground leg with out-of-table town still returns status="links", links=[], unlinked=[...], and stay!
    query(service, "links", legs=[{"from": "LHR", "to": "MUC", "date": "2027-10-01"}])
    res = query(
        service, "links",
        legs=[
            {"from": "Munich", "to": "Mittenwald", "date": "2027-10-02", "by": "train"},
            {"from": "Mittenwald", "to": "Innsbruck", "date": "2027-10-03", "by": "train"},
        ],
    )
    assert res["status"] == "links"
    assert res["links"] == []
    assert len(res["unlinked"]) == 2
    assert all(u["missing"] == ["Mittenwald"] for u in res["unlinked"])
    assert "Mittenwald" in res["unlinked"][0]["note"]
    assert [(n["place"], n["checkin"]) for n in res["stay"]["nights"]] == [
        ("Munich", "2027-10-01"), ("Mittenwald", "2027-10-02"),
    ]

    # Fare with out-of-table small town records cleanly without dropping the fare and still computes Mittenwald stay
    svc_fare = make(None, router=offline)
    f1 = fare_with(
        svc_fare, "RB Munich to Mittenwald 2027-10-02",
        quote="24 EUR", **{"date": "2027-10-02", "from": "Munich", "to": "Mittenwald"},
    )
    assert f1["status"] == "sourced"
    assert [u["field"] for u in f1["unmatched"]] == ["to"] and f1["unmatched"][0]["value"] == "Mittenwald"
    f2 = fare_with(
        svc_fare, "S-Bahn Mittenwald to Innsbruck 2027-10-03",
        quote="12 EUR", **{"date": "2027-10-03", "from": "Mittenwald", "to": "Innsbruck"},
    )
    assert f2["status"] == "sourced"
    assert [u["field"] for u in f2["unmatched"]] == ["from"]
    assert [(n["place"], n["checkin"], n["checkout"]) for n in f2["stay"]["nights"]] == [
        ("Mittenwald", "2027-10-02", "2027-10-03"),
    ]


# --- 4. Full-table scan: ALL non-EU flight_places spellings + 1 trailing word -> 0 ground hits -----------------------


def test_main_34_seed_cities_ground_stations_preserved(make, monkeypatch):
    """D-54: every station spelling that main's 34-city first-word rule recognized continues to resolve to the same
    city (e.g. Paris Gare du Nord -> London St Pancras returns Omio + FlixBus links, never unlinked)."""
    monkeypatch.setenv("TRIPWRIGHT_NOW", "2027-03-01T10:00:00+01:00")
    service = make(None, router=offline)

    res = query(
        service, "links",
        legs=[{"from": "Paris Gare du Nord", "to": "London St Pancras", "date": "2027-06-15", "by": "train"}],
    )
    assert res["status"] == "links" and "unlinked" not in res
    assert [(row["site"], row["for"]) for row in res["links"]] == [("omio", "ground"), ("flixbus", "ground")]
    assert "departurePosTerm=Paris" in res["links"][0]["url"]
    assert "arrivalPosTerm=London" in res["links"][0]["url"]

    explicit = [
        ("London St Pancras", "london"),
        ("London Victoria Coach Station", "london"),
        ("London Paddington", "london"),
        ("London King's Cross", "london"),
        ("Barcelona Sants", "barcelona"),
        ("Barcelona Nord", "barcelona"),
        ("Firenze SMN", "florence"),
        ("Florence Santa Maria Novella", "florence"),
        ("Roma Tiburtina", "rome"),
        ("Roma Termini", "rome"),
        ("Rome Ostiense", "rome"),
        ("Paris Gare du Nord", "paris"),
        ("Paris Gare de Lyon", "paris"),
        ("Wien Hbf", "vienna"),
        ("Frankfurt Hbf", "frankfurt"),
        ("Basel SBB", "basel"),
        ("Hamburg Hbf", "hamburg"),
        ("Venezia Santa Lucia", "venice"),
    ]
    for station, want in explicit:
        assert links.ground_city_lookup(station)["key"] == want, station

    # Verify >= 100 station spellings across all 34 main seed cities (Omio stations + common station suffixes).
    seeds = {k: c for k, c in links.ground_cities().items() if "hostelworld" in c or "vio" in c}
    assert len(seeds) == 34
    checked = 0
    for key, city in sorted(seeds.items()):
        primary = city["names"][0]
        for suffix in ("Central Station", "Coach Station", "Hbf"):
            assert links.ground_city_lookup(f"{primary} {suffix}")["key"] == key
            checked += 1
        for stn in city.get("stations") or ():
            assert links.ground_city_lookup(stn["name"])["key"] == key
            checked += 1
    assert checked >= 150


def test_seed_prefix_names_exact_main_90_boundary_and_verdict2_probe1(make, monkeypatch):
    """P2 blocker + D-54: `_seed_prefix_names()` equals `main`'s exact 90 folded spellings of the 34 seed cities
    (neither wider with the 159 newly added 20-language translations nor narrower), and every VERDICT2 Probe 1 foreign
    multi-word name returns None / unlinked with zero phantom stays."""
    monkeypatch.setenv("TRIPWRIGHT_NOW", "2027-03-01T10:00:00+01:00")

    gc = links.ground_cities()
    seeds = {k: c for k, c in gc.items() if "hostelworld" in c or "vio" in c}
    assert len(seeds) == 34
    for key, city in gc.items():
        if key in seeds:
            assert city.get("prefix_names"), f"seed {key} missing prefix_names"
            assert {links.folded(n) for n in city["prefix_names"]} <= {links.folded(n) for n in city["names"]}
        else:
            assert "prefix_names" not in city, f"non-seed {key} unexpectedly carries prefix_names"

    prefix_map = links._seed_prefix_names()
    assert len(prefix_map) == 90
    digest = hashlib.sha256(json.dumps(sorted(prefix_map.items()), ensure_ascii=False).encode("utf-8")).hexdigest()
    assert digest == "66b106b0391fe8bd8a5121338a54c345399f0e17307c527cf8ed52164c29584a"

    # None of the newly added 20-language translations on the 34 seed cities may enter `_seed_prefix_names()`.
    for foreign_exonym in (
        "Barcellona", "Barcelone", "Colonia", "Kolonia", "Praga", "Nizza", "Nisa", "Vienne",
        "Londres", "Londra", "Florença", "Rim", "Rom", "Beč", "Ginebra", "Bazel", "Venecia",
        "Wiedeń", "Vídeň",
    ):
        assert links.folded(foreign_exonym) not in prefix_map, foreign_exonym

    # VERDICT2 Probe 1: all 19 real foreign multi-word names return None in ground_city_lookup.
    verdict2_probes = (
        "Barcellona Pozzo di Gotto", "Colonia del Sacramento", "Colonia del Valle",
        "Praga Północ", "Praga Południe", "Nizza Monferrato", "Nizza Millefonti",
        "Nisa Portugal", "Vienne Gare", "Vienne France", "Londres Ontario",
        "Barcelone Venezuela", "Florença US", "Rim Village", "Rom France",
        "Bec d'Ambès", "Ginebra Colombia", "Bazel Belgium", "Kolonia Micronesia",
    )
    for place in verdict2_probes:
        assert links.ground_city_lookup(place) is None, place

    # VERDICT2 Probe 1 E2E: all 3 itineraries leave the foreign leg unlinked and invent zero phantom nights.
    for legs in (
        [
            {"from": "Palermo", "to": "Barcellona Pozzo di Gotto", "date": "2027-06-10", "by": "train"},
            {"from": "BCN", "to": "MAD", "date": "2027-06-11"},
        ],
        [
            {"from": "Lyon", "to": "Vienne Gare", "date": "2027-06-10", "by": "train"},
            {"from": "VIE", "to": "PRG", "date": "2027-06-11"},
        ],
        [
            {"from": "Milan", "to": "Nizza Monferrato", "date": "2027-06-10", "by": "train"},
            {"from": "NCE", "to": "PAR", "date": "2027-06-11"},
        ],
    ):
        svc = make(None, router=offline)
        res = query(svc, "links", legs=legs)
        assert [row for row in res["links"] if row["site"] == "omio"] == []
        assert len(res.get("unlinked") or []) == 1
        assert (res.get("stay") or {}).get("nights", []) == []


def test_stays_sourced_station_displays_city_and_uses_city_coords(make, monkeypatch):
    """Overnights landing on any sourced station in ground_cities.yaml display the city name (e.g. 'Basel SBB' ->
    'Basel', 'Antwerp-Central' -> 'Antwerp') and look up coordinates by city, never leaking station words."""
    monkeypatch.setenv("TRIPWRIGHT_NOW", "2027-03-01T10:00:00+01:00")

    # 1. Basel SBB (city without IATA city code in city_coords.tsv): shows 'Basel', asks for Basel city coords,
    #    and produces Basel's Hostelworld stay link.
    svc_bs = make(None, router=offline)
    res_bs = query(
        svc_bs, "links",
        legs=[
            {"from": "Zurich", "to": "Basel SBB", "date": "2027-06-10", "by": "train"},
            {"from": "Basel", "to": "Paris", "date": "2027-06-11", "by": "train"},
        ],
    )
    nights_bs = res_bs["stay"]["nights"]
    assert len(nights_bs) == 1 and nights_bs[0]["place"] == "Basel"
    assert nights_bs[0]["trivago"]["arguments"]["latitude"] == "<Basel 市中心的纬度>"
    assert nights_bs[0]["trivago"]["arguments"]["longitude"] == "<Basel 市中心的经度>"
    assert any(row["site"] == "hostelworld" for row in nights_bs[0]["links"])

    # 2. Antwerp-Central & Berlin-Gesundbrunnen station (hyphenated stations whose cities have city_coords.tsv entries):
    #    display city name AND fill numeric city coordinates.
    for origin, station, city_name, onward, want_coords in (
        ("Brussels", "Antwerp-Central", "Antwerp", "Amsterdam", (51.22, 4.403)),
        ("Munich", "Berlin-Gesundbrunnen station", "Berlin", "Hamburg", (52.524, 13.411)),
    ):
        svc = make(None, router=offline)
        res = query(
            svc, "links",
            legs=[
                {"from": origin, "to": station, "date": "2027-06-10", "by": "train"},
                {"from": city_name, "to": onward, "date": "2027-06-11", "by": "train"},
            ],
        )
        night = res["stay"]["nights"][0]
        assert night["place"] == city_name
        assert (night["trivago"]["arguments"]["latitude"], night["trivago"]["arguments"]["longitude"]) == want_coords
        assert stays.point(station) == want_coords

    # 3. Multi-word station names whose trailing words happen to match foreign airports must never hijack stays.
    assert stays.shown("Alcobendas-San Sebastian De Los Reyes", "ground") == "Alcobendas"
    assert stays.point("Alcobendas-San Sebastian De Los Reyes") is None
    assert stays.shown("Barking Riverside", "ground") == "Barking"
    assert stays.point("Barking Riverside") is None

    # 4. Whole-table invariant: every sourced station resolves via fare_place and displays its city name in stays.shown.
    fp = links.flight_places()
    for key, city in links.ground_cities().items():
        canon = links._ground_canonical(city)
        want_shown = fp["spellings"][("city", canon)][0] if ("city", canon) in fp["places"] else city["names"][0]
        for stn in city.get("stations") or ():
            assert links.fare_place(stn["name"], field="from") == canon, (key, stn["name"])
            assert stays.shown(stn["name"], "ground") == want_shown, (key, stn["name"])


def test_full_scan_all_non_european_flight_places_plus_one_word_never_match_ground():
    # PR #34 / D-47 three-letter European towns and station forms must never match expanded ground table
    for town in ("Wil", "Eze", "Dal", "Lin", "Wil SG", "Eze Village", "Dal Station", "Lin Bus",
                 "Kos", "Kos Airport", "Hof", "Hof Hbf"):
        assert links.ground_city_lookup(town) is None, town

    # Full scan of EVERY non-European city name, alias, and airport name in flight_places.tsv plus a trailing word:
    # ZERO hits on any of the 623 added cities; the only hits are the exact 8 pre-existing main 34-seed baseline
    # spellings (Barcelona/BLA, Florence/FLO, Roma/RMA, London/YXU and their 4 airport names, D-54).
    main_baseline_exceptions = {
        (("city", "BLA"), "Barcelona", "barcelona"),
        (("airport", "BLA"), "Barcelona Airport", "barcelona"),
        (("city", "FLO"), "Florence", "florence"),
        (("airport", "FLO"), "Florence Regional Airport", "florence"),
        (("city", "RMA"), "Roma", "rome"),
        (("airport", "RMA"), "Roma Airport", "rome"),
        (("city", "YXU"), "London", "london"),
        (("airport", "YXU"), "London International Airport", "london"),
    }
    ground_countries = {city["country"] for city in links.ground_cities().values()}
    table = links.flight_places()
    new_hijacks = []
    seen_baseline = set()
    for place, (cc, _, _, _) in table["places"].items():
        if cc in ground_countries:
            continue
        for spelling in table["spellings"][place]:
            for suffix in ("Station", "Express", "County", "Airport", "Terminal", "District", "West", "North", "South", "East"):
                candidate = f"{spelling} {suffix}"
                hit = links.ground_city_lookup(candidate)
                if hit is not None:
                    sig = (place, spelling, hit["key"])
                    if sig in main_baseline_exceptions:
                        seen_baseline.add(sig)
                    else:
                        new_hijacks.append((place, cc, candidate, hit["key"], hit["country"]))
    assert new_hijacks == []
    assert seen_baseline == main_baseline_exceptions

    # stays.nights on Wil / Eze / Dal / Ocean City must remain untouched
    for name, legs in [
        ("Wil", [("Zürich", "Wil", "2027-06-01", "train"), ("Wil", "St. Gallen", "2027-06-02", "train")]),
        ("Eze", [("Nice", "Eze", "2027-06-01", "bus"), ("Eze", "Monaco", "2027-06-02", "bus")]),
        ("Dal", [("Oslo", "Dal", "2027-06-01", "train"), ("Dal", "Lillehammer", "2027-06-02", "train")]),
        ("Ocean City", [("Baltimore", "Ocean City", "2027-07-01", "bus"), ("Ocean City", "Washington", "2027-07-02", "bus")]),
    ]:
        assert [(n["place"], n["checkin"]) for n in stays.nights(legs)] == [
            (name, "2027-06-01" if name != "Ocean City" else "2027-07-01")
        ]


# --- 5. Probe 2 (P2+P4): Whole-table data hygiene, FlixBus uniqueness & cross-country consistency --------------------


def test_probe2_ground_cities_table_hygiene_and_flixbus_fixes(make, monkeypatch):
    monkeypatch.setenv("TRIPWRIGHT_NOW", "2027-03-01T10:00:00+01:00")
    gc = links.ground_cities()

    # Specific Probe 2 bad aliases removed
    assert "Tweed Heads" not in gc["chelmsford"]["names"]
    assert "Tšernobyl" not in gc["ternopil"]["names"]
    assert "Oudegracht" not in gc["utrecht"]["names"]
    assert "Fæstningen Poznań" not in gc["poznan"]["names"]
    assert "Kirchzarten" not in gc["freiburg-im-breisgau"]["names"]
    assert "Maintal" not in gc["offenbach"]["names"]
    assert "Disneyland Paris" not in gc["marne-la-vallee"]["names"]
    assert "尔特尔德" not in gc["telde"]["names"]
    assert "Mariupol'" not in gc["mariupol"]["names"]
    assert "OErebro" not in gc["orebro"]["names"]
    assert "parma" in gc and gc["parma"]["names"] == ["Parma"]
    assert "aachen" not in gc and "preston" not in gc  # cross-country conflicts with flight_places.tsv (MST/NL, US airports)

    # Cross-country homonym city aliases (matching another country's city in GeoNames cities15000.txt) excluded:
    for city_key, homonym in (
        ("valencia", "Valence"),
        ("vienna", "Vienne"),
        ("toulouse", "Tolosa"),
        ("cologne", "Colonia"),
        ("odesa", "Odessa"),
    ):
        assert homonym not in gc[city_key]["names"], (city_key, homonym)
        assert links.ground_city_lookup(homonym) is None, homonym

    # Uncorroborated Omio zh/zh_TW machine translations excluded (e.g. Pau != Paul '保羅', Angers != Angus '安格斯'):
    assert "保羅" not in gc["pau"]["names"] and links.ground_city_lookup("保羅") is None
    assert "安格斯" not in gc["angers"]["names"] and links.ground_city_lookup("安格斯") is None
    assert "巴勒莫" in gc["palermo"]["names"]

    # Specific Probe 2 FlixBus UUID fixes (6 mismatches + Drammen/Marne-la-Vallée)
    assert gc["freiburg-im-breisgau"]["flixbus"]["id"] == "40d8ff3b-8646-11e6-9066-549f350fcb0c"
    assert gc["offenbach"]["flixbus"]["id"] == "12b91d6c-e281-4cac-9e96-28c6e792c3a6"
    for dropped_fb in ("amadora", "queluz", "boulogne-billancourt", "mestre", "drammen", "marne-la-vallee"):
        assert "flixbus" not in gc[dropped_fb], dropped_fb

    # Links on removed bad aliases & fixed Amadora -> Lisbon
    svc = make(None, router=offline)
    for bad_orig, dest in (("Tweed Heads", "London"), ("Tšernobyl", "Kyiv")):
        res = query(svc, "links", legs=[{"from": bad_orig, "to": dest, "date": "2027-05-10", "by": "bus"}])
        assert res["links"] == [] and res["unlinked"][0]["missing"] == [bad_orig]
    res_ama = query(svc, "links", legs=[{"from": "Amadora", "to": "Lisbon", "date": "2027-05-10", "by": "bus"}])
    assert [(r["site"], r["for"]) for r in res_ama["links"]] == [("omio", "ground")]

    # Whole-table invariants:
    admin_re = re.compile(
        r"\b(?:kommun[ae]?|komuna|k[öo]zs[ée]g|municipality|municipalit[ée]|comune|urbano|gemeinde|"
        r"disneyland|f[æa]stningen|gracht)\b",
        re.IGNORECASE,
    )
    table = links.flight_places()
    places = table["places"]
    seen_fb: dict[str, str] = {}
    for key, city in gc.items():
        cc = city["country"]
        assert len(city["names"]) <= 12, f"{key} exceeds MAX_NAMES=12"
        if "flixbus" in city:
            fb_id = city["flixbus"]["id"]
            assert fb_id not in seen_fb, f"duplicate FlixBus ID {fb_id}: {seen_fb[fb_id]} and {key}"
            seen_fb[fb_id] = key
        for name in city["names"]:
            assert not admin_re.search(name), f"admin/landmark alias on {key}: {name!r}"
            assert not (re.search(r"[\u4e00-\u9fff]", name) and re.search(r"[A-Za-z]", name)), f"mixed script on {key}: {name!r}"
            assert not name.endswith(("'", "’")), f"trailing quote on {key}: {name!r}"
            assert not re.match(r"^(?:AE|OE|UE)[a-z]", name), f"broken umlaut caps on {key}: {name!r}"
        # Zero cross-country conflicts between ground_cities.yaml (cities & stations) and flight_places.tsv
        for label in (key, *city["names"], *(s["name"] for s in city.get("stations") or ())):
            fp = links.flight_place(label)
            if fp is None:
                continue
            if isinstance(fp, links.Unsure):
                hits = (
                    table["names"].get(links.folded(label), set())
                    | table["names"].get("".join(links.name_words(label)), set())
                    | links.by_words(label, None)
                )
                assert any(places[p][0] == cc for p in hits), f"Unsure cross-country conflict {key}({cc}) label={label!r}"
            else:
                place = ("city", fp) if ("city", fp) in places else ("airport", fp)
                assert places[place][0] == cc, f"cross-country conflict {key}({cc}) label={label!r} -> {place}({places[place][0]})"


# --- 6. Probe 3 (P3): Empty / whitespace ground leg refusal ----------------------------------------------------------


def test_probe3_empty_and_whitespace_ground_legs_refused(make, monkeypatch):
    monkeypatch.setenv("TRIPWRIGHT_NOW", "2027-03-01T10:00:00+01:00")
    svc = make(None, router=offline)
    for bad_legs in (
        [{"from": "", "to": "Paris", "date": "2027-05-10", "by": "ground"}],
        [{"from": "Paris", "to": "   ", "date": "2027-05-10", "by": "ground"}],
        [
            {"from": "Rome", "to": "Milan", "date": "2027-05-10", "by": "train"},
            {"from": "", "to": "Venice", "date": "2027-05-11", "by": "train"},
        ],
    ):
        with pytest.raises(ValueError, match="A link needs a non-empty place"):
            query(svc, "links", legs=bad_legs)


# --- 7. Offline test for scripts/build_ground_cities.py (including --check negative tests & filters) -----------------


def test_build_ground_cities_script_offline_filters_and_check_negatives(tmp_path):
    root = Path(__file__).resolve().parents[2]
    sys.path.insert(0, str(root / "scripts"))
    try:
        import build_ground_cities as builder
    finally:
        sys.path.pop(0)

    # Synthetic GeoNames cities15000.txt rows:
    # 1) Galway (IE, PPLA, 85910) -> included, Omio only (no FlixBus); drops generic "Galway Railway Station"
    # 2) Palermo (IT, PPLA, 648260) -> included, Omio + FlixBus + station "Palermo Centrale"; drops uncorroborated
    #    fake Latin alias "Tweed Heads", admin suffix "Palermo kommune", mixed script "巴勒莫 City", and foreign conflict "Parme"
    # 3) Freiburg im Breisgau (DE, PPL, 230000) -> FlixBus skips wrong neighbor "Kirchzarten" and picks "Freiburg (i.Br.)"
    # 4) Amadora (PT, PPL, 175000) + Lisbon (PT, PPLC, 545000) -> FlixBus refuses "Lisbon" UUID on Amadora (name mismatch + unique UUID)
    # 5) Wil (CH, PPL, 23955) -> below threshold, excluded
    # 6) Paris 15e (FR, PPLX, 230000) -> district, excluded
    # 7) Guadalajara (ES, PPLA2, 93470) -> collides with non-EU GDL (MX), excluded
    # 8) Aachen (DE, PPL, 249000) -> collides with NL MST in flight_places.tsv, excluded
    # 9) Wola (PL, PPL, 140000) -> Omio name doesn't match GeoNames, excluded
    # 10) Valencia (ES, PPLA, 794000) + Valence (FR, PPL, 63864) -> 'Valence' alias on Valencia dropped (cross-country homonym)
    # 11) Pau (FR, PPLA2, 82697) -> uncorroborated Omio zh_TW '保羅' dropped
    # 12) Angers (FR, PPLA2, 168279, GeoNames '昂热') -> uncorroborated Omio zh '安格斯' dropped
    # 13) Lyon (FR, seed with hostelworld + 2 original names) -> prefix_names stays exact 2 originals even when 'Lione' is added
    geo_txt = tmp_path / "cities15000.txt"
    geo_txt.write_text("\n".join([
        "\t".join(["2964180", "Galway", "Galway", "Gaillimh", "53.2719", "-9.0489", "P", "PPLA", "IE", "", "", "", "", "", "85910"]),
        "\t".join(["2523920", "Palermo", "Palermo", "Palerme,巴勒莫", "38.1157", "13.3615", "P", "PPLA", "IT", "", "", "", "", "", "648260"]),
        "\t".join(["2925177", "Freiburg", "Freiburg", "Freiburg im Breisgau,Fribourg-en-Brisgau", "47.9959", "7.8522", "P", "PPL", "DE", "", "", "", "", "", "230000"]),
        "\t".join(["2267057", "Lisbon", "Lisbon", "Lisboa", "38.7167", "-9.1333", "P", "PPLC", "PT", "", "", "", "", "", "545000"]),
        "\t".join(["2271770", "Amadora", "Amadora", "", "38.7538", "-9.2308", "P", "PPL", "PT", "", "", "", "", "", "175000"]),
        "\t".join(["2657996", "Wil", "Wil", "", "47.4615", "9.0455", "P", "PPL", "CH", "", "", "", "", "", "23955"]),
        "\t".join(["9990001", "Paris 15e", "Paris 15e", "", "48.842", "2.299", "P", "PPLX", "FR", "", "", "", "", "", "230000"]),
        "\t".join(["3121070", "Guadalajara", "Guadalajara", "", "40.6286", "-3.1618", "P", "PPLA2", "ES", "", "", "", "", "", "93470"]),
        "\t".join(["3247449", "Aachen", "Aachen", "Aix-la-Chapelle", "50.7766", "6.0834", "P", "PPL", "DE", "", "", "", "", "", "249000"]),
        "\t".join(["9990002", "Wola", "Wola", "", "52.239", "20.978", "P", "PPL", "PL", "", "", "", "", "", "140000"]),
        "\t".join(["2509954", "Valencia", "Valencia", "València,Valence,瓦伦西亚", "39.4697", "-0.3774", "P", "PPLA", "ES", "", "", "", "", "", "794000"]),
        "\t".join(["2971090", "Valence", "Valence", "", "44.9334", "4.8924", "P", "PPLA2", "FR", "", "", "", "", "", "63864"]),
        "\t".join(["2988358", "Pau", "Pau", "", "43.2951", "-0.3708", "P", "PPLA2", "FR", "", "", "", "", "", "82697"]),
        "\t".join(["3037656", "Angers", "Angers", "昂热", "47.4736", "-0.5542", "P", "PPLA2", "FR", "", "", "", "", "", "168279"]),
        "\t".join(["2996944", "Lyon", "Lyon", "Lione,里昂", "45.7485", "4.8467", "P", "PPLA", "FR", "", "", "", "", "", "522250"]),
    ]) + "\n", encoding="utf-8")

    cache = tmp_path / "cache"
    cache.mkdir()

    def put_cache(url: str, payload):
        digest = hashlib.sha256(url.encode("utf-8")).hexdigest()[:24]
        (cache / f"{digest}.json").write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")

    put_cache(builder.omio_url("Galway"), [
        {
            "type": "location", "positionId": 101, "inEurope": True, "countryCode": "IE",
            "latitude": 53.2719, "longitude": -9.0489, "defaultCityName": "Galway", "defaultName": "Galway",
            "searchVolume": 872, "locationDetails": {"trainStations": 1, "busStations": 6},
            "translatedCityNames": {"en": "Galway", "zh": "高威"},
        },
        {
            "type": "station", "positionId": 102, "locationPositionId": 101, "inEurope": True, "countryCode": "IE",
            "latitude": 53.273, "longitude": -9.047, "defaultName": "Galway Railway Station", "searchVolume": 74,
        },
    ])
    put_cache("https://global.api.flixbus.com/search/autocomplete/cities?q=Galway&lang=en", [])

    put_cache(builder.omio_url("Palermo"), [
        {
            "type": "location", "positionId": 201, "inEurope": True, "countryCode": "IT",
            "latitude": 38.1158, "longitude": 13.3598, "defaultCityName": "Palermo", "defaultName": "Palermo",
            "searchVolume": 23006, "locationDetails": {"trainStations": 25, "busStations": 43},
            "translatedCityNames": {
                "en": "Palermo", "fr": "Palerme", "zh": "巴勒莫",
                "fi": "Tweed Heads", "da": "Palermo kommune", "zh_TW": "巴勒莫 City", "es": "Parme",
                "nb": "Oudegracht", "hu": "Palermo Municipality",
            },
        },
        {
            "type": "station", "positionId": 202, "locationPositionId": 201, "inEurope": True, "countryCode": "IT",
            "latitude": 38.109, "longitude": 13.367, "defaultName": "Palermo Centrale", "searchVolume": 10818,
            "translatedNames": {"en": "Palermo Centrale"},
        },
        {
            "type": "station", "positionId": 203, "locationPositionId": 201, "inEurope": True, "countryCode": "IT",
            "latitude": 38.18, "longitude": 13.10, "defaultName": "Palermo Airport", "searchVolume": 5000,
        },
        {
            "type": "station", "positionId": 204, "locationPositionId": 201, "inEurope": True, "countryCode": "IT",
            "latitude": 38.11, "longitude": 13.36, "defaultName": "Centrale", "searchVolume": 9000,
        },
    ])
    put_cache("https://global.api.flixbus.com/search/autocomplete/cities?q=Palermo&lang=en", [{
        "is_flixbus_city": True, "country": "it", "id": "40e2af46-8646-11e6-9066-549f350fcb0c",
        "name": "Palermo", "location": {"lat": 38.1278, "lon": 13.3634},
    }])

    put_cache(builder.omio_url("Freiburg"), [{
        "type": "location", "positionId": 301, "inEurope": True, "countryCode": "DE",
        "latitude": 47.9959, "longitude": 7.8522, "defaultCityName": "Freiburg im Breisgau",
        "defaultName": "Freiburg im Breisgau", "searchVolume": 5000,
        "locationDetails": {"trainStations": 3, "busStations": 5},
        "translatedCityNames": {"en": "Freiburg im Breisgau", "de": "Freiburg im Breisgau", "fr": "Fribourg-en-Brisgau"},
    }])
    put_cache("https://global.api.flixbus.com/search/autocomplete/cities?q=Freiburg%20im%20Breisgau&lang=en", [
        {
            "is_flixbus_city": True, "country": "de", "id": "41e872b1-2962-4aa7-a76b-e0ad281a4135",
            "name": "Kirchzarten", "location": {"lat": 47.967, "lon": 7.953},
        },
        {
            "is_flixbus_city": True, "country": "de", "id": "40d8ff3b-8646-11e6-9066-549f350fcb0c",
            "name": "Freiburg (i.Br.)", "location": {"lat": 47.998, "lon": 7.842},
        },
    ])

    put_cache(builder.omio_url("Lisbon"), [{
        "type": "location", "positionId": 401, "inEurope": True, "countryCode": "PT",
        "latitude": 38.7167, "longitude": -9.1333, "defaultCityName": "Lisbon", "defaultName": "Lisbon",
        "searchVolume": 167581, "locationDetails": {"trainStations": 10, "busStations": 10},
        "translatedCityNames": {"en": "Lisbon", "pt": "Lisboa"},
    }])
    put_cache(builder.omio_url("Lisboa"), [
        {
            "type": "station", "positionId": 402, "locationPositionId": 401, "inEurope": True, "countryCode": "PT",
            "latitude": 38.714, "longitude": -9.122, "defaultName": "Lisboa - Santa Apolonia", "searchVolume": 14839,
        },
    ])
    put_cache("https://global.api.flixbus.com/search/autocomplete/cities?q=Lisbon&lang=en", [{
        "is_flixbus_city": True, "country": "pt", "id": "14eefc82-b630-4aea-88dc-eb91e0b9d482",
        "name": "Lisbon", "location": {"lat": 38.72, "lon": -9.13},
    }])

    put_cache(builder.omio_url("Amadora"), [{
        "type": "location", "positionId": 501, "inEurope": True, "countryCode": "PT",
        "latitude": 38.7538, "longitude": -9.2308, "defaultCityName": "Amadora", "defaultName": "Amadora",
        "searchVolume": 500, "locationDetails": {"trainStations": 2, "busStations": 2},
        "translatedCityNames": {"en": "Amadora"},
    }])
    put_cache("https://global.api.flixbus.com/search/autocomplete/cities?q=Amadora&lang=en", [{
        "is_flixbus_city": True, "country": "pt", "id": "14eefc82-b630-4aea-88dc-eb91e0b9d482",
        "name": "Lisbon", "location": {"lat": 38.72, "lon": -9.13},
    }])

    put_cache(builder.omio_url("Guadalajara"), [{
        "type": "location", "positionId": 601, "inEurope": True, "countryCode": "ES",
        "latitude": 40.63, "longitude": -3.16, "defaultCityName": "Guadalajara", "defaultName": "Guadalajara",
        "searchVolume": 500, "locationDetails": {"trainStations": 1, "busStations": 2},
        "translatedCityNames": {"en": "Guadalajara"},
    }])
    put_cache(builder.omio_url("Aachen"), [{
        "type": "location", "positionId": 701, "inEurope": True, "countryCode": "DE",
        "latitude": 50.7766, "longitude": 6.0834, "defaultCityName": "Aachen", "defaultName": "Aachen",
        "searchVolume": 2000, "locationDetails": {"trainStations": 2, "busStations": 3},
        "translatedCityNames": {"en": "Aachen"},
    }])
    put_cache(builder.omio_url("Wola"), [{
        "type": "location", "positionId": 801, "inEurope": True, "countryCode": "PL",
        "latitude": 52.08, "longitude": 20.89, "defaultCityName": "Wola Kosowska", "defaultName": "Wola Kosowska",
        "searchVolume": 100, "locationDetails": {"trainStations": 0, "busStations": 2},
        "translatedCityNames": {"en": "Wola Kosowska"},
    }])
    put_cache(builder.omio_url("Valencia"), [{
        "type": "location", "positionId": 901, "inEurope": True, "countryCode": "ES",
        "latitude": 39.4697, "longitude": -0.3774, "defaultCityName": "Valencia", "defaultName": "Valencia",
        "searchVolume": 15000, "locationDetails": {"trainStations": 5, "busStations": 5},
        "translatedCityNames": {"en": "Valencia", "fr": "Valence", "zh": "瓦伦西亚"},
    }])
    put_cache("https://global.api.flixbus.com/search/autocomplete/cities?q=Valencia&lang=en", [])
    put_cache(builder.omio_url("Pau"), [{
        "type": "location", "positionId": 902, "inEurope": True, "countryCode": "FR",
        "latitude": 43.2951, "longitude": -0.3708, "defaultCityName": "Pau", "defaultName": "Pau",
        "searchVolume": 500, "locationDetails": {"trainStations": 1, "busStations": 2},
        "translatedCityNames": {"en": "Pau", "zh_TW": "保羅"},
    }])
    put_cache("https://global.api.flixbus.com/search/autocomplete/cities?q=Pau&lang=en", [])
    put_cache(builder.omio_url("Angers"), [{
        "type": "location", "positionId": 903, "inEurope": True, "countryCode": "FR",
        "latitude": 47.4736, "longitude": -0.5542, "defaultCityName": "Angers", "defaultName": "Angers",
        "searchVolume": 1500, "locationDetails": {"trainStations": 2, "busStations": 2},
        "translatedCityNames": {"en": "Angers", "zh": "安格斯"},
    }])
    put_cache("https://global.api.flixbus.com/search/autocomplete/cities?q=Angers&lang=en", [])
    put_cache(builder.omio_url("Lyon"), [{
        "type": "location", "positionId": 904, "inEurope": True, "countryCode": "FR",
        "latitude": 45.7485, "longitude": 4.8467, "defaultCityName": "Lyon", "defaultName": "Lyon",
        "searchVolume": 30000, "locationDetails": {"trainStations": 4, "busStations": 5},
        "translatedCityNames": {"en": "Lyon", "it": "Lione", "zh": "里昂"},
    }])

    seed_yaml = tmp_path / "seed.yaml"
    seed_yaml.write_text(
        "cities:\n"
        "  lyon:\n"
        "    names: [Lyon, 里昂]\n"
        "    omio: {name: Lyon, source: \"https://api.omio.com/nemo/positions/suggest/?locale=en&term=Lyon&limit=20\"}\n"
        "    hostelworld: {id: 196, source: \"https://www.hostelworld.com/st/hostels/europe/france/lyon/\"}\n",
        encoding="utf-8",
    )

    out_yaml = tmp_path / "out.yaml"
    rc = builder.main(["--cities", str(geo_txt), "--existing", str(seed_yaml),
                       "--cache", str(cache), "--read", "2027-01-01", "--out", str(out_yaml), "--workers", "1"])
    assert rc == 0
    # Idempotent --check passes against built output (preserving seed prefix_names verbatim)
    assert builder.main(["--cities", str(geo_txt), "--existing", str(out_yaml),
                         "--cache", str(cache), "--read", "2027-01-01", "--out", str(out_yaml),
                         "--workers", "1", "--check"]) == 0

    built = builder.yaml.safe_load(out_yaml.read_text(encoding="utf-8"))["cities"]
    assert set(built) == {"galway", "palermo", "freiburg-im-breisgau", "lisbon", "amadora", "valencia", "pau", "angers", "lyon"}
    assert "flixbus" not in built["galway"] and "stations" not in built["galway"]
    assert "高威" not in built["galway"]["names"]  # uncorroborated Omio Han dropped
    assert built["palermo"]["flixbus"]["id"] == "40e2af46-8646-11e6-9066-549f350fcb0c"
    assert built["palermo"]["names"] == ["Palermo", "巴勒莫", "Palerme"]
    assert [s["name"] for s in built["palermo"]["stations"]] == ["Palermo Centrale"]
    assert built["freiburg-im-breisgau"]["flixbus"]["id"] == "40d8ff3b-8646-11e6-9066-549f350fcb0c"
    assert "Kirchzarten" not in built["freiburg-im-breisgau"]["names"]
    assert built["lisbon"]["flixbus"]["id"] == "14eefc82-b630-4aea-88dc-eb91e0b9d482"
    assert [s["name"] for s in built["lisbon"]["stations"]] == ["Lisboa - Santa Apolonia"]
    assert "flixbus" not in built["amadora"]
    assert "Valence" not in built["valencia"]["names"] and "瓦伦西亚" in built["valencia"]["names"]
    assert "保羅" not in built["pau"]["names"]
    assert "安格斯" not in built["angers"]["names"]
    assert built["lyon"]["prefix_names"] == ["Lyon", "里昂"]
    assert "Lione" in built["lyon"]["names"] and "Lione" not in built["lyon"]["prefix_names"]

    # Negative --check #1: hand-editing the output YAML makes --check exit non-zero (1).
    original_text = out_yaml.read_text(encoding="utf-8")
    out_yaml.write_text(original_text.replace("巴勒莫", "巴勒莫-tampered"), encoding="utf-8")
    assert builder.main(["--cities", str(geo_txt), "--existing", str(out_yaml),
                         "--cache", str(cache), "--read", "2027-01-01", "--out", str(out_yaml),
                         "--workers", "1", "--check"]) == 1
    out_yaml.write_text(original_text, encoding="utf-8")

    # Negative --check #2: changing upstream cached source makes --check exit non-zero (1).
    put_cache("https://global.api.flixbus.com/search/autocomplete/cities?q=Palermo&lang=en", [])
    assert builder.main(["--cities", str(geo_txt), "--existing", str(out_yaml),
                         "--cache", str(cache), "--read", "2027-01-01", "--out", str(out_yaml),
                         "--workers", "1", "--check"]) == 1
