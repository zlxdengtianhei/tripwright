"""Write `src/tripwright/render/flight_places.tsv`: the place names a flight link may be given (2026-12-12).

A flight link needs an IATA code, and hosts pass names: in 18 replays of fare questions a host sent a city's name eight
times and was refused each time before it retried with the code. `render.links.code` now turns a
name into a code with this table, and refuses a name it cannot place with the nearest names it knows.

Which places, which names:

- cities: every IATA city code (OpenTravelData location type C) that at least one airport with scheduled service
  serves (OurAirports: `scheduled_service` yes, a large or medium airport). Names: OpenTravelData's name, its ASCII
  name, and its alternate names in English and the main European languages (at most 12), then its Chinese names
  with their simplified forms (at most 6, from OpenTravelData and the repository's own tables, see `chinese`). Its `rank` is OpenTravelData's page rank: of two cities with one name, the link takes the far bigger
  one (Paris, France over Paris, Texas) and refuses a close call;
- airports: each of those scheduled airports, with its city code and the names it goes by (OpenTravelData's name and
  its English names, OurAirports' name; at most 6; not its municipality or keywords, which name suburbs
  and other towns: Hobart's airport is in Cambridge), then its Chinese names as for a city.

Sources (download both, then run the script; the output is checked in, the service builds nothing and fetches nothing):

- OpenTravelData, `opentraveldata/optd_por_public.csv`, https://github.com/opentraveldata/opentraveldata ,
  CC BY 4.0 https://creativecommons.org/licenses/by/4.0/ (names and codes selected and cut down by this script);
- OurAirports, `airports.csv`, https://davidmegginson.github.io/ourairports-data/airports.csv , public domain;
- this repository's `place_aliases.yaml` (GeoNames, CC BY 4.0), `render/ground_cities.yaml` and `recall.yaml`
  (`names`), for Chinese names.

    uv run --with opencc-python-reimplemented python scripts/build_flight_places.py --optd optd_por_public.csv --airports airports.csv
"""
from __future__ import annotations

import argparse
import csv
import re
import sys
import unicodedata
from functools import cache
from pathlib import Path

import yaml

OUT = Path(__file__).resolve().parents[1] / "src/tripwright/render/flight_places.tsv"
LANGUAGES = {"en", "zh", "de", "fr", "it", "es", "pt", "nl", "sv", "da", "no", "nb", "fi", "pl", "cs"}
SCRIPT = re.compile(r"^[A-Za-zÀ-ÖØ-öø-ɏ一-鿿][A-Za-zÀ-ÖØ-öø-ɏ一-鿿 .'’()/-]{1,59}$")
CITY_NAMES, AIRPORT_NAMES, CHINESE = 12, 6, 6  # Latin names a city or airport keeps; Chinese ones on top


def alternates(section: str, languages=LANGUAGES) -> list[str]:
    """OpenTravelData's alt_name_section, `lang|name|flags=lang|name|flags=…`, kept for `languages`, in its order; "zh"
    also takes zh-CN, zh-TW and the like."""
    names = []
    for item in section.split("="):
        parts = item.split("|")
        if len(parts) >= 2 and (parts[0] in languages or ("zh" in languages and parts[0].startswith("zh-"))):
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


def fold(text: str) -> str:
    """A name as place_aliases.yaml writes its keys: no case, accents, spaces or punctuation ("New York City" →
    "newyorkcity")."""
    plain = "".join(char for char in unicodedata.normalize("NFKD", str(text)) if not unicodedata.combining(char))
    return re.sub(r"[^0-9a-z]", "", plain.casefold())


@cache
def converter():
    """Traditional to simplified Chinese (OpenCC's t2s table), for building only: OpenTravelData and GeoNames give
    紐約 and 東京, a traveller types 纽约 and 东京. Run the script with `uv run --with opencc-python-reimplemented`."""
    try:
        import opencc
    except ImportError:
        sys.exit("scripts/build_flight_places.py needs OpenCC: uv run --with opencc-python-reimplemented python "
                 "scripts/build_flight_places.py ...")
    return opencc.OpenCC("t2s")


def simplified(names) -> list[str]:
    """Each Chinese name, then its simplified form ("北京市" also gives "北京")."""
    out = []
    for name in names:
        if not HAN.match(name):
            continue
        for form in (name, converter().convert(name)):
            out += [form] + ([form[:-1]] if form.endswith("市") and len(form) > 2 else [])
    return out


def chinese(cities: dict, ports: dict) -> None:
    """Add the Chinese names the repository's own tables give a place (place_aliases.yaml, from GeoNames CC BY 4.0,
    render/ground_cities.yaml and the hand-written big cities of recall.yaml), with their simplified forms. An entry is taken by its key, the place's own name, never
    by one of its other spellings: GeoNames lists "Niza" for Niiza in Japan and "Victoria" for Limbe in Cameroon, and
    matching those put 新座 on Nice and 林贝 on Hong Kong. The key names a city here (of two, the one with five times
    the page rank), or else exactly one airport by a word of its names (a town with an airport but no city code)."""
    by_key = {}
    for code, city in cities.items():
        for name in city["names"]:
            if not HAN.match(name):
                by_key.setdefault(fold(name), set()).add(code)
    by_word = {}
    for code, port in ports.items():
        for name in port["names"]:
            for word in re.split(r"[\s\-/,()'’.]+", name):
                if len(word) > 3:
                    by_word.setdefault(fold(word), set()).add(code)
    aliases = yaml.safe_load((REPO / "place_aliases.yaml").read_text(encoding="utf-8"))["places"]
    ground = yaml.safe_load((REPO / "render/ground_cities.yaml").read_text(encoding="utf-8"))["cities"]
    written = yaml.safe_load((REPO / "recall.yaml").read_text(encoding="utf-8"))["names"]  # the big cities, by hand
    for key, names in [*aliases.items(), *((key, city["names"]) for key, city in ground.items()), *written.items()]:
        han = simplified(names)
        if not han:
            continue
        ranked = sorted(by_key.get(fold(key), ()), key=lambda code: -cities[code]["rank"])
        if ranked and (len(ranked) == 1 or cities[ranked[0]]["rank"] >= 5 * cities[ranked[1]]["rank"]):
            cities[ranked[0]]["names"] = kept(cities[ranked[0]]["names"] + han, CITY_NAMES + CHINESE)
        elif not ranked and len(by_word.get(fold(key), ())) == 1:
            port = ports[next(iter(by_word[fold(key)]))]
            port["names"] = kept(port["names"] + han, AIRPORT_NAMES + CHINESE)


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
        words = kept([row["name"], ours["name"], *alternates(row["alt_name_section"], {"en"})], AIRPORT_NAMES) + \
            kept(simplified(alternates(row["alt_name_section"], {"zh"})), CHINESE)
        ports[code] = dict(city=city, country=row["country_code"], names=words)
    for city in sorted({port["city"] for port in ports.values()}):
        rows = [row for row in places.get(city, []) if "C" in row["location_type"]]
        if not rows:
            continue
        row = rows[0]
        cities[city] = dict(country=row["country_code"], rank=round(float(row["page_rank"] or 0), 4),
                            names=kept([row["name"], row["asciiname"], *alternates(row["alt_name_section"], LANGUAGES - {"zh"})],
                                       CITY_NAMES) + kept(simplified(alternates(row["alt_name_section"], {"zh"})), CHINESE))
    chinese(cities, ports)
    # A Chinese name is a translation of a city's name: 佛罗伦萨 is Florence in Italy, and OpenTravelData gives it to
    # Florence in South Carolina too. A Chinese name held by several cities stays with the highest page rank only.
    holders = {}
    for code, city in cities.items():
        for name in city["names"]:
            if HAN.match(name):
                holders.setdefault(name, []).append(code)
    for name, codes in holders.items():
        top = max(codes, key=lambda code: cities[code]["rank"])
        for code in codes:
            if code != top:
                cities[code]["names"] = [held for held in cities[code]["names"] if held != name]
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
# scheduled service). Read {read}. Chinese names also from this repository's place_aliases.yaml (GeoNames,
# https://www.geonames.org/, CC BY 4.0), render/ground_cities.yaml and recall.yaml, each with its simplified form (OpenCC t2s).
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
