"""Write `src/tripwright/render/flight_places.tsv`: the place names a flight link may be given (2026-12-12).

A flight link needs an IATA code, and hosts pass names: in 18 replays of fare questions a host sent a city's name eight
times and was refused each time before it retried with the code. `render.links.code` now turns a
name into a code with this table, and refuses a name it cannot place with the nearest names it knows.

Which places, which names:

- cities: every IATA city code (OpenTravelData location type C) that at least one airport with scheduled service
  serves (OurAirports: `scheduled_service` yes, a large or medium airport). Names: OpenTravelData's name, its ASCII
  name, and its alternate names in English, Chinese and the main European languages (Latin or Chinese script, at most
  12 a city). Its `rank` is OpenTravelData's page rank: of two cities with one name, the link takes the far bigger
  one (Paris, France over Paris, Texas) and refuses a close call;
- airports: each of those scheduled airports, with its city code and the names it goes by (OpenTravelData's name and
  its English names, OurAirports' name; at most 6; not its municipality or keywords, which name suburbs
  and other towns: Hobart's airport is in Cambridge).

Sources (download both, then run the script; the output is checked in, the service builds nothing and fetches nothing):

- OpenTravelData, `opentraveldata/optd_por_public.csv`, https://github.com/opentraveldata/opentraveldata ,
  CC BY 4.0 https://creativecommons.org/licenses/by/4.0/ (names and codes selected and cut down by this script);
- OurAirports, `airports.csv`, https://davidmegginson.github.io/ourairports-data/airports.csv , public domain.

    uv run python scripts/build_flight_places.py --optd optd_por_public.csv --airports airports.csv
"""
from __future__ import annotations

import argparse
import csv
import re
import sys
from pathlib import Path

import yaml

OUT = Path(__file__).resolve().parents[1] / "src/tripwright/render/flight_places.tsv"
LANGUAGES = {"en", "zh", "de", "fr", "it", "es", "pt", "nl", "sv", "da", "no", "nb", "fi", "pl", "cs"}
SCRIPT = re.compile(r"^[A-Za-zÀ-ÖØ-öø-ɏ一-鿿][A-Za-zÀ-ÖØ-öø-ɏ一-鿿 .'’()/-]{1,59}$")
CITY_NAMES, AIRPORT_NAMES = 12, 6


def alternates(section: str, languages=LANGUAGES) -> list[str]:
    """OpenTravelData's alt_name_section, `lang|name|flags=lang|name|flags=…`, kept for `languages`, in its order."""
    names = []
    for item in section.split("="):
        parts = item.split("|")
        if len(parts) >= 2 and parts[0] in languages:
            names.append(parts[1])
    return names


def kept(names, limit: int) -> list[str]:
    """Names in script, once each (case and spacing aside), at most `limit`."""
    out, seen = [], set()
    for name in names:
        name = " ".join(str(name or "").split())
        key = name.casefold()
        if name and SCRIPT.match(name) and key not in seen:
            seen.add(key)
            out.append(name)
        if len(out) == limit:
            break
    return out


REPO = Path(__file__).resolve().parents[1] / "src/tripwright"
HAN = re.compile(r"^[\u4e00-\u9fff]{2,12}$")


def chinese(cities: dict) -> None:
    """Add the Chinese names the repository's own tables give a city (place_aliases.yaml from GeoNames,
    render/ground_cities.yaml), where one of their Latin names is a name of exactly one city here, or of a city with
    five times the page rank of the next; "北京市" also gives "北京". OpenTravelData's Chinese names are few."""
    by_name = {}
    for code, city in cities.items():
        for name in city["names"]:
            by_name.setdefault(name.casefold(), set()).add(code)
    aliases = yaml.safe_load((REPO / "place_aliases.yaml").read_text(encoding="utf-8"))["places"]
    ground = yaml.safe_load((REPO / "render/ground_cities.yaml").read_text(encoding="utf-8"))["cities"]
    for names in [*aliases.values(), *(city["names"] for city in ground.values())]:
        han = [name for name in names if HAN.match(name)]
        han += [name[:-1] for name in han if name.endswith("市") and len(name) > 2]
        codes = set().union(*(by_name.get(name.casefold(), set()) for name in names if not HAN.match(name)))
        ranked = sorted(codes, key=lambda code: -cities[code]["rank"])
        if han and ranked and (len(ranked) == 1 or cities[ranked[0]]["rank"] >= 5 * cities[ranked[1]]["rank"]):
            cities[ranked[0]]["names"] = kept(cities[ranked[0]]["names"] + han, CITY_NAMES + 4)


def build(optd: Path, airports: Path) -> dict:
    csv.field_size_limit(sys.maxsize)
    scheduled = {}
    with airports.open(encoding="utf-8", newline="") as handle:
        for row in csv.DictReader(handle):
            code = row["iata_code"].strip()
            if re.fullmatch(r"[A-Z]{3}", code) and row["scheduled_service"] == "yes" and \
                    row["type"] in ("large_airport", "medium_airport"):
                scheduled[code] = row
    places = {}
    with optd.open(encoding="utf-8", newline="") as handle:
        for row in csv.DictReader(handle, delimiter="^"):
            if row["date_until"]:
                continue  # a code no longer in use
            places.setdefault(row["iata_code"], []).append(row)
    cities, ports = {}, {}
    for code, ours in sorted(scheduled.items()):
        rows = [row for row in places.get(code, []) if "A" in row["location_type"]]
        if not rows:
            continue
        row = rows[0]
        city = (row["city_code_list"].split(",") or [""])[0].strip()
        if not re.fullmatch(r"[A-Z]{3}", city):
            continue
        words = kept([row["name"], ours["name"], *alternates(row["alt_name_section"], {"en"})], AIRPORT_NAMES)
        ports[code] = dict(city=city, country=row["country_code"], names=words)
    for city in sorted({port["city"] for port in ports.values()}):
        rows = [row for row in places.get(city, []) if "C" in row["location_type"]]
        if not rows:
            continue
        row = rows[0]
        cities[city] = dict(country=row["country_code"], rank=round(float(row["page_rank"] or 0), 4),
                            names=kept([row["name"], row["asciiname"], *alternates(row["alt_name_section"])], CITY_NAMES))
    chinese(cities)
    for port in ports.values():  # a name its city goes by, or a bare code, says nothing about which airport
        known = {name.casefold() for name in cities.get(port["city"], {}).get("names", [])}
        port["names"] = [name for name in port["names"] if name.casefold() not in known and not re.fullmatch(r"[A-Z]{3}", name)]
    ports = {code: port for code, port in ports.items() if port["city"] in cities and port["names"]}
    return dict(cities=cities, airports=ports)


HEADER = """\
# Place names for flight links (render/links.py: code), generated by scripts/build_flight_places.py; do not edit by hand.
# Sources: OpenTravelData optd_por_public.csv (https://github.com/opentraveldata/opentraveldata, CC BY 4.0
# https://creativecommons.org/licenses/by/4.0/; codes, names and page ranks selected and cut down) and OurAirports
# airports.csv (https://davidmegginson.github.io/ourairports-data/airports.csv, public domain; which airports have
# scheduled service). Read {read}.
# One place a line, tab-separated: kind (city or airport), IATA code, country, page rank (cities), city code, names
# joined by "|", its own name first. A city is served by a scheduled airport; an airport lists only the names its city
# does not already go by. Tab-separated rather than YAML: it loads in milliseconds, YAML took two seconds.
"""


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--optd", type=Path, required=True)
    parser.add_argument("--airports", type=Path, required=True)
    parser.add_argument("--read", default="2026-12-12", help="the day both files were downloaded")
    parser.add_argument("--out", type=Path, default=OUT)
    args = parser.parse_args()
    table = build(args.optd, args.airports)
    lines = [HEADER.format(read=args.read)]
    for code, city in table["cities"].items():  # one line a place: a diff shows which code changed
        lines.append("\t".join(["city", code, city["country"], f"{city['rank']:g}", code, "|".join(city["names"])]) + "\n")
    for code, port in table["airports"].items():
        lines.append("\t".join(["airport", code, port["country"], "", port["city"], "|".join(port["names"])]) + "\n")
    args.out.write_text("".join(lines), encoding="utf-8")
    print(f"{args.out}: {len(table['cities'])} cities, {len(table['airports'])} airports")


if __name__ == "__main__":
    main()
