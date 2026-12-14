"""Ground city expansion, graceful ground link fallback, and station/out-of-table fare from/to (2026-12-14).

All examples use invented 2027 itineraries. Covers:
- the six host-reported station / out-of-table examples:
  links ground: Roma Termini, Palermo Centrale, Galway
  fare from/to: Prague hl.n., Frankfurt Hbf, Amsterdam Centraal
- boundary cases: same-name foreign cities, bare station names without city, airport names in ground legs,
  out-of-table small towns
- first-word rule safety against foreign cities and 3-letter pure airport towns (Wil, Eze, Dal, Lin)
- offline reproducibility of scripts/build_ground_cities.py
"""
from __future__ import annotations

import asyncio
import json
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


# --- 1. Six real host examples ---------------------------------------------------------------------------------------


def test_six_host_examples_links_and_fare_from_to(make, monkeypatch):
    monkeypatch.setenv("TRIPWRIGHT_NOW", "2027-03-01T10:00:00+01:00")
    service = make(anchored_plan(), router=offline)

    # links ground: Roma Termini, Palermo Centrale -> Omio + FlixBus
    res_it = query(
        service, "links",
        legs=[{"from": "Roma Termini", "to": "Palermo Centrale", "date": "2027-05-10", "by": "ground"}],
    )
    assert res_it["status"] == "links" and "unlinked" not in res_it
    assert [(row["site"], row["for"]) for row in res_it["links"]] == [("omio", "ground"), ("flixbus", "ground")]
    assert "departurePosTerm=Rome" in res_it["links"][0]["url"]
    assert "arrivalPosTerm=Palermo" in res_it["links"][0]["url"]

    # links ground: Galway -> in expanded table with Omio (no FlixBus in Ireland for Galway), succeeds cleanly
    res_ie = query(
        service, "links",
        legs=[{"from": "Galway", "to": "Dublin", "date": "2027-05-12", "by": "train"}],
    )
    assert res_ie["status"] == "links" and "unlinked" not in res_ie
    assert [(row["site"], row["for"]) for row in res_ie["links"]] == [("omio", "ground")]
    assert "departurePosTerm=Galway" in res_ie["links"][0]["url"]
    assert "arrivalPosTerm=Dublin" in res_ie["links"][0]["url"]

    # fare from/to: Prague hl.n., Frankfurt Hbf, Amsterdam Centraal -> resolve cleanly to PRG, FRA, AMS and trigger stays
    assert links.fare_place("Prague hl.n.", field="from") == "PRG"
    assert links.fare_place("Frankfurt Hbf", field="from") == "FRA"
    assert links.fare_place("Amsterdam Centraal", field="to") == "AMS"

    svc_stay = make(None, router=offline)
    f1 = fare_with(
        svc_stay, "EuroCity Prague hl.n. to Frankfurt Hbf, 2027-06-10",
        quote="49 EUR", **{"date": "2027-06-10", "from": "Prague hl.n.", "to": "Frankfurt Hbf"},
    )
    assert f1["status"] == "sourced" and "unmatched" not in f1
    f2 = fare_with(
        svc_stay, "ICE Frankfurt Hbf to Amsterdam Centraal, 2027-06-11",
        quote="59 EUR", **{"date": "2027-06-11", "from": "Frankfurt Hbf", "to": "Amsterdam Centraal"},
    )
    assert f2["status"] == "sourced" and "unmatched" not in f2
    assert [(n["place"], n["checkin"], n["checkout"]) for n in f2["stay"]["nights"]] == [
        ("Frankfurt am Main", "2027-06-10", "2027-06-11"),
    ]
    # Next-day flight from AMS triggers Amsterdam overnight cleanly because Amsterdam Centraal resolved to AMS.
    f3 = fare_with(
        svc_stay, "KLM AMS-LHR 2027-06-12",
        quote="95 EUR", **{"date": "2027-06-12", "from": "AMS", "to": "LHR"},
    )
    assert ("Amsterdam", "2027-06-11", "2027-06-12") in [
        (n["place"], n["checkin"], n["checkout"]) for n in f3["stay"]["nights"]
    ]


# --- 2. Boundary cases: recognized -> right city; unrecognized -> partial success, never whole-call error ------------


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

    # In fare from/to: ambiguous bare name or station of ambiguous city records fare without dropping it and marks unmatched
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

    # City-prefixed European airport resolves to its city via first-word rule
    assert links.ground_city_lookup("London Heathrow")["key"] == "london"
    assert links.ground_city_lookup("Paris Charles de Gaulle")["key"] == "paris"

    # Bare airport name or IATA code in ground leg does not fail whole call; lands in unlinked while other legs succeed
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


# --- 3. First-word rule + expanded table safety scan (Wil, Eze, Dal, Lin + all non-EU flight cities) ----------------


def test_first_word_rule_with_expanded_table_never_hijacks_foreign_cities_or_short_towns():
    # PR #34 / D-47 three-letter European towns and station forms must never match expanded ground table
    for town in ("Wil", "Eze", "Dal", "Lin", "Wil SG", "Eze Village", "Dal Station", "Lin Bus",
                 "Kos", "Kos Airport", "Hof", "Hof Hbf"):
        assert links.ground_city_lookup(town) is None, town

    # Station abbreviations matching foreign IATA codes (BUS=Batumi, TER=Terceira, SMN=Salmon) must not hijack ground cities
    assert links.fare_place("Galway BUS", field="from") == "Galway"
    assert links.fare_place("Basel TER", field="from") == "Basel"
    assert links.fare_place("Firenze SMN", field="from") == "FLR"

    # Full scan of ALL non-European primary city names in flight_places.tsv:
    # multi-word non-European names (e.g. Porto Alegre, Cambridge Bay, León de los Aldama) must NEVER prefix-match
    # any European ground city.
    ground_countries = {city["country"] for city in links.ground_cities().values()}
    places = links.flight_places()["places"]
    prefix_hijacks = []
    for (kind, code), (cc, _, _, primary) in places.items():
        if kind != "city" or cc in ground_countries:
            continue
        if len(primary.split()) < 2:
            continue
        hit = links.ground_city_lookup(primary)
        if hit is not None:
            prefix_hijacks.append((primary, code, cc, hit["key"], hit["country"]))
    assert prefix_hijacks == []

    # stays.nights on Wil / Eze / Dal / Lin + Ocean City must remain untouched
    for name, legs in [
        ("Wil", [("Zürich", "Wil", "2027-06-01", "train"), ("Wil", "St. Gallen", "2027-06-02", "train")]),
        ("Eze", [("Nice", "Eze", "2027-06-01", "bus"), ("Eze", "Monaco", "2027-06-02", "bus")]),
        ("Dal", [("Oslo", "Dal", "2027-06-01", "train"), ("Dal", "Lillehammer", "2027-06-02", "train")]),
        ("Ocean City", [("Baltimore", "Ocean City", "2027-07-01", "bus"), ("Ocean City", "Washington", "2027-07-02", "bus")]),
    ]:
        assert [(n["place"], n["checkin"]) for n in stays.nights(legs)] == [(name, "2027-06-01" if name != "Ocean City" else "2027-07-01")]


# --- 4. Offline test for scripts/build_ground_cities.py --------------------------------------------------------------


def test_build_ground_cities_script_offline_with_cache(tmp_path):
    import hashlib

    root = Path(__file__).resolve().parents[2]
    sys.path.insert(0, str(root / "scripts"))
    try:
        import build_ground_cities as builder
    finally:
        sys.path.pop(0)

    # Synthetic GeoNames cities15000.txt rows:
    # 1) Galway (IE, PPLA, 85910) -> included, Omio only (no FlixBus)
    # 2) Palermo (IT, PPLA, 648260) -> included, Omio + FlixBus
    # 3) Wil (CH, PPL, 23955) -> below threshold, excluded
    # 4) District (FR, PPLX, 200000) -> district, excluded
    # 5) Guadalajara (ES, PPLA2, 93470) -> collides with non-EU GDL (MX), excluded
    # 6) Mismatched village (PL, PPL, 140000) -> Omio name doesn't match GeoNames, excluded
    geo_txt = tmp_path / "cities15000.txt"
    geo_txt.write_text("\n".join([
        "\t".join(["2964180", "Galway", "Galway", "Gaillimh", "53.2719", "-9.0489", "P", "PPLA", "IE", "", "", "", "", "", "85910"]),
        "\t".join(["2523920", "Palermo", "Palermo", "Palerme", "38.1157", "13.3615", "P", "PPLA", "IT", "", "", "", "", "", "648260"]),
        "\t".join(["2657996", "Wil", "Wil", "", "47.4615", "9.0455", "P", "PPL", "CH", "", "", "", "", "", "23955"]),
        "\t".join(["9990001", "Paris 15e", "Paris 15e", "", "48.842", "2.299", "P", "PPLX", "FR", "", "", "", "", "", "230000"]),
        "\t".join(["3121070", "Guadalajara", "Guadalajara", "", "40.6286", "-3.1618", "P", "PPLA2", "ES", "", "", "", "", "", "93470"]),
        "\t".join(["9990002", "Wola", "Wola", "", "52.239", "20.978", "P", "PPL", "PL", "", "", "", "", "", "140000"]),
    ]) + "\n", encoding="utf-8")

    cache = tmp_path / "cache"
    cache.mkdir()

    def put_cache(url: str, payload):
        digest = hashlib.sha256(url.encode("utf-8")).hexdigest()[:24]
        (cache / f"{digest}.json").write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")

    put_cache("https://api.omio.com/nemo/positions/suggest/?locale=en&term=Galway&limit=20", [{
        "type": "location", "inEurope": True, "countryCode": "IE", "latitude": 53.2719, "longitude": -9.0489,
        "defaultCityName": "Galway", "defaultName": "Galway", "searchVolume": 872,
        "locationDetails": {"trainStations": 1, "busStations": 6},
        "translatedCityNames": {"en": "Galway", "zh": "高威"},
    }])
    put_cache("https://global.api.flixbus.com/search/autocomplete/cities?q=Galway&lang=en", [])

    put_cache("https://api.omio.com/nemo/positions/suggest/?locale=en&term=Palermo&limit=20", [{
        "type": "location", "inEurope": True, "countryCode": "IT", "latitude": 38.1158, "longitude": 13.3598,
        "defaultCityName": "Palermo", "defaultName": "Palermo", "searchVolume": 23006,
        "locationDetails": {"trainStations": 25, "busStations": 43},
        "translatedCityNames": {"en": "Palermo", "fr": "Palerme", "zh": "巴勒莫"},
    }])
    put_cache("https://global.api.flixbus.com/search/autocomplete/cities?q=Palermo&lang=en", [{
        "is_flixbus_city": True, "country": "it", "id": "40e2af46-8646-11e6-9066-549f350fcb0c",
        "name": "Palermo", "location": {"lat": 38.1278, "lon": 13.3634},
    }])

    put_cache("https://api.omio.com/nemo/positions/suggest/?locale=en&term=Guadalajara&limit=20", [{
        "type": "location", "inEurope": True, "countryCode": "ES", "latitude": 40.63, "longitude": -3.16,
        "defaultCityName": "Guadalajara", "defaultName": "Guadalajara", "searchVolume": 500,
        "locationDetails": {"trainStations": 1, "busStations": 2},
        "translatedCityNames": {"en": "Guadalajara"},
    }])

    put_cache("https://api.omio.com/nemo/positions/suggest/?locale=en&term=Wola&limit=20", [{
        "type": "location", "inEurope": True, "countryCode": "PL", "latitude": 52.08, "longitude": 20.89,
        "defaultCityName": "Wola Kosowska", "defaultName": "Wola Kosowska", "searchVolume": 100,
        "locationDetails": {"trainStations": 0, "busStations": 2},
        "translatedCityNames": {"en": "Wola Kosowska"},
    }])

    out_yaml = tmp_path / "out.yaml"
    rc = builder.main(["--cities", str(geo_txt), "--existing", str(tmp_path / "none.yaml"),
                       "--cache", str(cache), "--read", "2027-01-01", "--out", str(out_yaml), "--workers", "1"])
    assert rc == 0
    # Idempotent --check passes
    assert builder.main(["--cities", str(geo_txt), "--existing", str(out_yaml),
                         "--cache", str(cache), "--read", "2027-01-01", "--out", str(out_yaml),
                         "--workers", "1", "--check"]) == 0
    built = builder.yaml.safe_load(out_yaml.read_text(encoding="utf-8"))["cities"]
    assert set(built) == {"galway", "palermo"}
    assert "flixbus" not in built["galway"] and "高威" in built["galway"]["names"]
    assert built["palermo"]["flixbus"]["id"] == "40e2af46-8646-11e6-9066-549f350fcb0c"
    assert "巴勒莫" in built["palermo"]["names"]
