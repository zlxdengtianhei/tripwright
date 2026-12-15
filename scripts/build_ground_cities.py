"""Write `src/tripwright/render/ground_cities.yaml`: European city names, sourced station names and search IDs.

`query(kind="links")` with `by="ground"` builds Omio and FlixBus search links offline without calling external APIs at
runtime, and `web_evidence(type="fare")` resolves `from`/`to` against the same exact tables (no first-word prefix
guessing).

Scope and selection rules:

- geographic scope: 44 European ISO-2 country codes (`EUROPE`, excluding RU/TR). Territories under those country codes
  that Omio marks `inEurope == true` and serves with train/bus stations (specifically Spanish Ceuta and the four Canary
  Islands cities under `ES`) are included and documented in `docs/DATA_SOURCES.md`.
- base city list: every hand-curated seed city already in `ground_cities.yaml` (carrying Hostelworld or Vio IDs — the
  original 34 cities, keeping their existing IDs and names so earlier links stay identical), plus European non-district
  (`feature_code != PPLX`) cities from GeoNames `cities15000.txt` (CC BY 4.0) with population >= 100,000, or
  population >= 75,000 and an administrative seat (`PPLC`, `PPLA`, `PPLA2`).
- Omio city lookup: `https://api.omio.com/nemo/positions/suggest/?locale=en&term=<name>&limit=20` — kept only when a
  city-level (`type == "location"`), `inEurope == true` entry matches the country code, lies within 35 km of the
  GeoNames coordinates, has at least one train or bus station (`locationDetails`), and matches a GeoNames name.
- Omio station lookup: from the same Omio suggest endpoint (queried by the city's Omio name and, when different, its
  local-language name or short seed name), collect top rail/bus stations (`type == "station"`, `inEurope == true`,
  country matched, belonging to the city's `locationPositionId` or within 10 km with a city-prefixed name), excluding
  airports, bare station names without city prefix, and generic `<City> Station` labels. Every station carries its Omio
  `source`.
- FlixBus lookup: `https://global.api.flixbus.com/search/autocomplete/cities?q=<name>&lang=en` — optional; kept only
  when `is_flixbus_city == true`, country matches, coordinates lie within 35 km, the entry is not an airport stop, and
  the returned FlixBus city name (ignoring a parenthetical qualifier such as `Freiburg (i.Br.)` or `Offenbach (Main)`)
  matches one of this city's known GeoNames/Omio names. Each FlixBus UUID is assigned to at most one city.
- alias hygiene: translations in all 20 Omio languages (Latin and `zh`/`zh_TW`) from Omio's `translatedCityNames` are
  accepted only when corroborated by GeoNames `alternateNames` (with trailing Han administrative suffixes stripped) or
  same-country `flight_places.tsv` city names (preventing machine-translated or wrong-city labels such as `Tweed Heads`,
  `Tšernobyl`, `保羅`, or `安格斯`). Any non-own alias that is the primary/ASCII name of a city (non-`PPLX`, population
  >= 15,000 in GeoNames `cities15000.txt`) in another country (e.g. `Valence` FR on `valencia` ES, `Vienne` FR on
  `vienna` AT, `Tolosa` ES on `toulouse` FR) is dropped. Administrative-unit suffixes/prefixes (`kommune`, `község`,
  `Municipality`, `Comune`, `Municipalité`, etc.), landmark/venue names, mixed Han+Latin or broken spellings (`OErebro`,
  trailing apostrophes, corrupted 1-char-prefixed Han copies) are filtered out. Any name that `flight_places.tsv`
  resolves to a different country (city, airport, or `by_words` candidates) or any 3-letter Latin name colliding with a
  foreign IATA code is dropped. Every folded city or station name in the table maps to at most one city. The original
  34 seed cities also preserve `main`'s exact `prefix_names` list verbatim so `ground_city_lookup`'s legacy first-word
  fallback stays neither wider nor narrower than `main`.

Sources (download GeoNames `cities15000.zip`, then run the script; the YAML output is checked in, the service fetches
nothing at runtime):

- GeoNames `cities15000.zip`, https://download.geonames.org/export/dump/cities15000.zip , CC BY 4.0
  https://creativecommons.org/licenses/by/4.0/ (European city list, coordinates, populations and curated alternate names);
- Omio positions suggest API, https://api.omio.com/nemo/positions/suggest/ (city search terms, stations & translations);
- FlixBus city autocomplete API, https://global.api.flixbus.com/search/autocomplete/cities (city UUIDs);
- this repository's `render/flight_places.tsv` (OpenTravelData CC BY 4.0 & OurAirports public domain, used only to avoid
  cross-country and 3-letter IATA collisions).

    uv run python scripts/build_ground_cities.py --cities /path/to/cities15000.txt --read 2026-12-14
"""
from __future__ import annotations

import argparse
import concurrent.futures
import hashlib
import json
import math
import re
import sys
import unicodedata
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[1]
DEFAULT_OUT = ROOT / "src" / "tripwright" / "render" / "ground_cities.yaml"
FLIGHT_PLACES = ROOT / "src" / "tripwright" / "render" / "flight_places.tsv"

# 44 European ISO-2 country codes (excluding RU/TR, which are mostly outside Omio/FlixBus European rail/bus scope).
EUROPE = {
    "AL", "AD", "AT", "BE", "BA", "BG", "HR", "CY", "CZ", "DK", "EE", "FI", "FR", "DE", "GR", "HU", "IS",
    "IE", "IT", "XK", "LV", "LI", "LT", "LU", "MT", "MD", "MC", "ME", "NL", "MK", "NO", "PL", "PT", "RO",
    "SM", "RS", "SK", "SI", "ES", "SE", "CH", "UA", "GB", "VA",
}
LOCAL_LANG = {
    "PT": "pt", "ES": "es", "IT": "it", "DE": "de", "AT": "de", "CH": "de", "FR": "fr",
    "BE": "fr", "NL": "nl", "CZ": "cs", "PL": "pl", "HU": "hu", "RO": "ro", "SK": "sk",
    "SI": "sl", "HR": "hr", "DK": "da", "SE": "sv", "NO": "nb", "FI": "fi",
}
SEAT_CODES = {"PPLC", "PPLA", "PPLA2"}
TRANSLATION_LANGS = ("zh", "en", "de", "fr", "it", "es", "nl", "pl", "cs", "pt", "sv", "da", "nb", "fi", "hu", "hr",
                     "ro", "sk", "sl", "zh_TW")

AIRPORT_STOP = re.compile(
    r"\b(?:airport|flughafen|aeroporto|a[ée]roport|aeropuerto|letisko|leti[šs]t[ěe]|lotnisko|lufthavn|"
    r"luchthaven|flygplats|terminal\s*\d+|t[1-5])\b",
    re.IGNORECASE,
)
STATION_AIRPORT_STOP = re.compile(
    r"\b(?:airport|flughafen|aeroporto|a[ée]roport|aeropuerto|letisko|leti[šs]t[ěe]|lotnisko|lufthavn|"
    r"luchthaven|flygplats|schiphol|zaventem|gatwick|heathrow|stansted|luton|beauvais|orly|roissy|"
    r"malpensa|linate|fiumicino|ciampino|el prat|barajas|kastrup|gardermoen|vantaa|modlin|chopina|ok[eę]cie|"
    r"balice|terminal\s*\d+|t[1-5])\b",
    re.IGNORECASE,
)
ADMIN_UNIT = re.compile(
    r"\b(?:kommun[ae]?|komuna|k[öo]zs[ée]g|municipality|municipalit[ée]|municipio|munic[íi]pio|comune|commune|"
    r"urbano|gemeinde|stadtgemeinde|marktgemeinde|gmina|powiat|oblast|raion|arrondissement|borough|canton|"
    r"okres|kraj|megye|jude[țt]|op[šs]tina|op[ćc]ina|ob[čc]ina|voivodeship|d[ée]partement|concelho|freguesia|"
    r"prefecture|province|district|county|metropolitan|city of|ville de|citt[àa] di|stad van)\b",
    re.IGNORECASE,
)
LANDMARK_TERM = re.compile(
    r"\b(?:disneyland|f[æa]stningen|fortress|castle|palace|gracht|canal|station|bahnhof|gare|stazione|"
    r"estaci[óo]n|dworzec|n[áa]dra[žz][íi]|autostazione|terminal)\b",
    re.IGNORECASE,
)
GENERIC_STATION_TAIL = re.compile(r"(?:(?:train|railway|rail|bus)\s+)?station|international", re.IGNORECASE)
PAREN_NOISE = re.compile(r"\((?:s-?bahn|u-?bahn|u\d+|m-?c|rer|metro|autoreisezuganlage|bus|tram|schweiz|italy|france)\)",
                         re.IGNORECASE)
LATIN_NAME = re.compile(r"^[A-Za-zÀ-ÖØ-öø-ɏ][A-Za-zÀ-ÖØ-öø-ɏ .'’\-]{1,49}$")
STATION_SCRIPT = re.compile(r"^[A-Za-zÀ-ÖØ-öø-ɏ][A-Za-zÀ-ÖØ-öø-ɏ0-9 .()'’\-]{3,60}$")
HAN_NAME = re.compile(r"^[\u4e00-\u9fff][\u4e00-\u9fff·\-]{1,14}$")
HAN_ADMIN_END = re.compile(r"[市县区镇省州]$")
DOUBLE_CAPS_UMLAUT = re.compile(r"^(?:AE|OE|UE)[a-z]")
PAREN_QUAL = re.compile(r"\s*\([^)]*\)")

MAX_KM = 35.0
MAX_STATION_KM = 10.0
MAX_NAMES = 12
MAX_STATIONS = 5

HEADER = """\
# City names, sourced station names and IDs for bus, train, hostel and hotel search links (render/links.py: omio_trip,
# flixbus_trip, hostelworld_stays, vio_stays, fare_place; query(kind="links") with legs[].by = "ground", stay place, or
# web_evidence fare from/to), generated by scripts/build_ground_cities.py; do not edit by hand.
# Geographic scope: 44 European ISO-2 country codes (excluding RU/TR; includes Spanish Ceuta and Canary Islands where
# Omio marks inEurope=true and serves rail/bus stations). See docs/DATA_SOURCES.md.
# City list source: GeoNames cities15000.zip (https://download.geonames.org/export/dump/cities15000.zip, CC BY 4.0
# https://creativecommons.org/licenses/by/4.0/; European non-district cities with population >= 100,000, or >= 75,000
# for PPLC/PPLA/PPLA2 seats, plus the original 34 cities).
# country: ISO 3166-1 alpha-2 country code (used to prevent cross-country matches such as "Florence, US").
# names: how a host may write the city (any of them or the key; case, accents, spaces and hyphens do not matter);
#        Omio translations (Latin and zh/zh_TW) are kept only when corroborated by GeoNames alternateNames or
#        same-country flight_places.tsv city names; aliases matching another country's city name in cities15000.txt,
#        admin suffixes, landmarks, broken strings and cross-country flight_places.tsv conflicts are excluded.
# prefix_names: on the original 34 seed cities only, `main`'s exact pre-expansion spelling list used solely by
#               ground_city_lookup's legacy first-word fallback (neither wider nor narrower than `main`).
# omio: the city name Omio's documented link searches by (departurePosTerm); read from Omio's own place lookup.
# flixbus: optional city ID (UUID) its search page takes; city level, country, distance and city-name checked, unique.
# stations: optional rail/bus stations returned by Omio's positions suggest API for this city (exact folded match, each
#           with source; airports, bare station words and generic "<City> Station" names are excluded).
# hostelworld: optional city ID its search page needs; read from the search link on that city's own page.
# vio: optional place ID Vio's hotel search needs; read from the city's own page listed in Vio's public sitemap.
# Read {read}. Each `source` is the address the entry was read from.
cities:
"""


TRANSLIT = str.maketrans({
    "ł": "l", "Ł": "l", "ø": "o", "Ø": "o", "đ": "d", "Đ": "d",
    "ß": "ss", "æ": "ae", "Æ": "ae", "œ": "oe", "Œ": "oe", "ð": "d", "þ": "th",
})


def folded(text: str) -> str:
    plain = "".join(char for char in unicodedata.normalize("NFKD", str(text)) if not unicodedata.combining(char))
    return re.sub(r"[\s\-.'’]", "", plain.casefold())


def slug(text: str) -> str:
    translit = str(text).translate(TRANSLIT)
    plain = "".join(char for char in unicodedata.normalize("NFKD", translit) if not unicodedata.combining(char))
    return re.sub(r"[^0-9a-z]+", "-", plain.casefold()).strip("-")


def km(lat1: float, lon1: float, lat2: float, lon2: float) -> float:
    dlat = math.radians(lat2 - lat1)
    dlon = math.radians(lon2 - lon1)
    h = math.sin(dlat / 2) ** 2 + math.cos(math.radians(lat1)) * math.cos(math.radians(lat2)) * math.sin(dlon / 2) ** 2
    return 6371.0 * 2.0 * math.asin(min(1.0, math.sqrt(h)))


def fetch_json(url: str, cache_dir: Path | None) -> list | dict | None:
    cache_path = None
    if cache_dir is not None:
        cache_dir.mkdir(parents=True, exist_ok=True)
        digest = hashlib.sha256(url.encode("utf-8")).hexdigest()[:24]
        cache_path = cache_dir / f"{digest}.json"
        if cache_path.exists():
            return json.loads(cache_path.read_text(encoding="utf-8"))
    req = urllib.request.Request(url, headers={"User-Agent": "tripwright-ground-cities-builder/1.0"})
    for attempt in range(3):
        try:
            with urllib.request.urlopen(req, timeout=20) as resp:
                data = json.loads(resp.read().decode("utf-8"))
            if cache_path is not None:
                cache_path.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
            return data
        except (urllib.error.URLError, TimeoutError, json.JSONDecodeError):
            if attempt == 2:
                return None
    return None


def load_geonames(path: Path) -> list[dict]:
    rows = []
    with path.open(encoding="utf-8", newline="") as handle:
        for line in handle:
            parts = line.rstrip("\n").split("\t")
            if len(parts) < 15:
                continue
            cc, fc = parts[8], parts[7]
            if cc not in EUROPE or fc == "PPLX":
                continue
            try:
                pop = int(parts[14] or 0)
                lat, lon = float(parts[4]), float(parts[5])
            except ValueError:
                continue
            alts = [alt.strip() for alt in parts[3].split(",") if alt.strip()]
            rows.append(dict(
                geonameid=parts[0], name=parts[1].strip(), ascii=parts[2].strip(),
                alts=alts, country=cc, feature=fc, lat=lat, lon=lon, pop=pop,
            ))
    return rows


def load_world_city_countries(path: Path) -> dict[str, set[str]]:
    """Map folded primary/ASCII name -> set of ISO-2 country codes across all worldwide non-PPLX cities in
    GeoNames `cities15000.txt` (pop >= 15,000), used to reject translated aliases that match a real city in another
    country (e.g. Valence FR on valencia ES, Vienne FR on vienna AT, Tolosa ES on toulouse FR)."""
    by_name: dict[str, set[str]] = {}
    with path.open(encoding="utf-8", newline="") as handle:
        for line in handle:
            parts = line.rstrip("\n").split("\t")
            if len(parts) < 15 or parts[7] == "PPLX":
                continue
            cc = parts[8].strip()
            if not cc:
                continue
            for label in (parts[1].strip(), parts[2].strip()):
                f = folded(label)
                if f:
                    by_name.setdefault(f, set()).add(cc)
    return by_name


def flight_city_han(candidates: list[str], cc: str) -> set[str]:
    """Folded Han spellings attested for this same-country city in `flight_places.tsv` (which already includes
    OpenCC-simplified GeoNames + OpenTravelData spellings)."""
    from tripwright.render import links

    table = links.flight_places()
    places, spellings = table["places"], table["spellings"]
    han: set[str] = set()
    for name in candidates:
        if not name:
            continue
        found = links.placed(name, cc) if cc else links.flight_place(name)
        if found is not None and not isinstance(found, links.Unsure) and ("city", found) in places:
            if not cc or places[("city", found)][0] == cc:
                for spelling in spellings.get(("city", found), ()):
                    if HAN_NAME.fullmatch(spelling):
                        han.add(folded(spelling))
                        stripped = HAN_ADMIN_END.sub("", spelling)
                        if stripped:
                            han.add(folded(stripped))
                break
    return han


def load_flight_guards() -> tuple[dict[str, set[str]], set[str]]:
    """Return (code_countries, non_eu_own_names) from flight_places.tsv."""
    from tripwright.render import links

    table = links.flight_places()
    places, spellings = table["places"], table["spellings"]
    code_countries: dict[str, set[str]] = {}
    non_eu_own_names: set[str] = set()
    for (kind, code), (cc, _, _, _) in places.items():
        code_countries.setdefault(code, set()).add(cc)
        if kind == "city" and cc not in EUROPE:
            non_eu_own_names.add(folded(spellings[(kind, code)][0]))
    return code_countries, non_eu_own_names


def omio_url(term: str) -> str:
    return f"https://api.omio.com/nemo/positions/suggest/?locale=en&term={urllib.parse.quote(term)}&limit=20"


def query_omio(term: str, cc: str, lat: float, lon: float, geo_names: set[str],
               cache_dir: Path | None) -> tuple[dict | None, str, list]:
    source = omio_url(term)
    data = fetch_json(source, cache_dir)
    if not isinstance(data, list):
        return None, source, []
    candidates = []
    for item in data:
        if item.get("type") != "location" or not item.get("inEurope"):
            continue
        if (item.get("countryCode") or "").upper() != cc:
            continue
        details = item.get("locationDetails") or {}
        if (details.get("trainStations") or 0) + (details.get("busStations") or 0) <= 0:
            continue
        ilat, ilon = item.get("latitude"), item.get("longitude")
        if ilat is None or ilon is None:
            continue
        dist = km(lat, lon, float(ilat), float(ilon))
        if dist > MAX_KM:
            continue
        name = (item.get("defaultCityName") or item.get("defaultName") or "").strip()
        if not name or "(" in name:
            continue
        omio_labels = {
            folded(v) for v in (name, item.get("defaultName") or "", *(item.get("translatedCityNames") or {}).values())
            if v
        }
        if geo_names and not (omio_labels & geo_names):
            continue  # prevent matching a nearby village with a different name (e.g. Wola -> Wola Kosowska)
        exact = folded(name) == folded(term) or folded(item.get("defaultName") or "") == folded(term)
        candidates.append((0 if exact else 1, dist, -(item.get("searchVolume") or 0), item))
    if not candidates:
        return None, source, data
    candidates.sort(key=lambda row: (row[0], row[1], row[2]))
    return candidates[0][3], source, data


def flixbus_name_matches(fb_name: str, city_names: set[str]) -> bool:
    """True when FlixBus's returned city name (or its base before a parenthetical qualifier like 'Freiburg (i.Br.)' or
    'Offenbach (Main)') matches one of this city's known GeoNames/Omio names."""
    if not fb_name:
        return False
    if folded(fb_name) in city_names:
        return True
    base = PAREN_QUAL.sub("", fb_name).strip()
    return bool(base) and folded(base) in city_names


def query_flixbus(term: str, cc: str, lat: float, lon: float, city_names: set[str],
                  cache_dir: Path | None) -> tuple[dict | None, str]:
    source = f"https://global.api.flixbus.com/search/autocomplete/cities?q={urllib.parse.quote(term)}&lang=en"
    data = fetch_json(source, cache_dir)
    if not isinstance(data, list):
        return None, source
    candidates = []
    for item in data:
        if not item.get("is_flixbus_city"):
            continue
        if (item.get("country") or "").upper() != cc:
            continue
        uid = str(item.get("id") or "")
        if len(uid) != 36:
            continue
        name = str(item.get("name") or "").strip()
        if not name or AIRPORT_STOP.search(name):
            continue
        if not flixbus_name_matches(name, city_names):
            continue
        loc = item.get("location") or {}
        if loc.get("lat") is None or loc.get("lon") is None:
            continue
        dist = km(lat, lon, float(loc["lat"]), float(loc["lon"]))
        if dist > MAX_KM:
            continue
        base = PAREN_QUAL.sub("", name).strip()
        exact_full = folded(name) == folded(term)
        exact_base = folded(base) == folded(term)
        no_paren = "(" not in name
        rank = 0 if (exact_full and no_paren) else 1 if exact_base else 2 if no_paren else 3
        candidates.append((rank, dist, item))
    if not candidates:
        return None, source
    candidates.sort(key=lambda row: (row[0], row[1]))
    return candidates[0][2], source


def safe_name(name: str, cc: str, code_countries: dict[str, set[str]], non_eu_own_names: set[str],
              *, is_own: bool = False, geo_han: list[str] | None = None,
              world_city_countries: dict[str, set[str]] | None = None) -> bool:
    """True when `name` is a clean city name without admin suffixes, landmarks, broken/mixed scripts, cross-country
    city homonyms in GeoNames `cities15000.txt`, or cross-country conflicts with `flight_places.tsv`."""
    from tripwright.render import links

    name = " ".join(str(name or "").split())
    if not name or "(" in name or ")" in name or "," in name or "/" in name or " - " in name:
        return False
    if name.startswith(("'", "’", "-", ".")) or name.endswith(("'", "’", "-")):
        return False
    if DOUBLE_CAPS_UMLAUT.match(name):
        return False
    is_han = bool(HAN_NAME.fullmatch(name))
    if is_han:
        if len(name) < 2 or HAN_ADMIN_END.search(name):
            return False
        # Drop corrupted 1-char-prepended Han copies of a GeoNames Chinese name (e.g. '尔特尔德' vs '特尔德').
        for g in geo_han or ():
            if len(name) == len(g) + 1 and name.endswith(g) and name[0] not in "大小新老旧东西南北上下":
                return False
    else:
        if not LATIN_NAME.fullmatch(name):
            return False
        if ADMIN_UNIT.search(name) or LANDMARK_TERM.search(name) or AIRPORT_STOP.search(name):
            return False
        key = folded(name)
        if len(key) < 3:
            return False
        # Avoid 3-letter Latin aliases that collide with an IATA code of another country (e.g. Oss -> OSS Osh).
        if re.fullmatch(r"[a-z]{3}", key):
            ccs = code_countries.get(key.upper())
            if ccs and cc not in ccs:
                return False

    key = folded(name)
    table = links.flight_places()
    places = table["places"]
    # Never claim a foreign translation alias that is a non-European city's own name (e.g. Augusta, Grenada, Cordova, Florencia).
    if not is_own and key in non_eu_own_names:
        return False
    # Never accept a translated alias that is the primary/ASCII name of a city in another country in GeoNames
    # cities15000.txt (e.g. Valence FR on valencia ES, Vienne FR on vienna AT, Tolosa ES on toulouse FR).
    if not is_own and world_city_countries:
        other_ccs = world_city_countries.get(key)
        if other_ccs and any(other_cc != cc for other_cc in other_ccs):
            return False
    fp = links.flight_place(name)
    if isinstance(fp, links.Unsure):
        hits = (
            table["names"].get(key, set())
            | table["names"].get("".join(links.name_words(name)), set())
            | links.by_words(name, None)
        )
        if hits and all(places[p][0] != cc for p in hits):
            return False
    elif fp is not None:
        place = ("city", fp) if ("city", fp) in places else ("airport", fp)
        if place in places and places[place][0] != cc:
            return False
    return True


def collect_names(primary: str, extra: list[str], omio_item: dict | None, cc: str,
                  code_countries: dict[str, set[str]], non_eu_own_names: set[str],
                  *, geo_names: set[str] | None = None, geo_han: list[str] | None = None,
                  preserve: list[str] | None = None,
                  world_city_countries: dict[str, set[str]] | None = None) -> list[str]:
    """Build deduplicated list of clean city names from Omio, GeoNames and preserved base names.

    All translations from Omio's `translatedCityNames` (both Latin and `zh`/`zh_TW`) are kept only when corroborated
    by `geo_names` (GeoNames `alternateNames` plus same-country `flight_places.tsv` Han spellings), preventing
    machine-translated or wrong-city labels such as `Tweed Heads`, `Tšernobyl`, `保羅`, or `安格斯` from entering."""
    own_folded = {folded(primary), *(folded(x) for x in extra if x)}
    preserved_folded = {folded(n) for n in (preserve or [])}

    raw: list[tuple[str, bool]] = []  # (name, corroborated_or_own)
    for item in preserve or ():
        raw.append((item, True))
    raw.append((primary, True))
    for item in extra:
        raw.append((item, True))
    if omio_item:
        for key in ("defaultCityName", "defaultName"):
            if omio_item.get(key):
                raw.append((str(omio_item[key]), True))
        translated = omio_item.get("translatedCityNames") or {}
        for lang in TRANSLATION_LANGS:
            val = translated.get(lang)
            if not val:
                continue
            val_str = str(val).strip()
            # Keep Omio exonyms (Latin and zh/zh_TW) only when GeoNames/flight_places also attests them (or own/seed).
            f = folded(val_str)
            corroborated = (geo_names is None) or (f in geo_names) or (f in own_folded) or (f in preserved_folded)
            raw.append((val_str, corroborated))

    out: list[str] = []
    seen: set[str] = set()
    for item, corroborated in raw:
        clean = " ".join(str(item or "").split())
        if not clean:
            continue
        f = folded(clean)
        if not f or f in seen:
            continue
        if f not in preserved_folded:
            if len(out) >= MAX_NAMES:
                continue
            if not corroborated:
                continue
            if not safe_name(clean, cc, code_countries, non_eu_own_names,
                             is_own=f in own_folded, geo_han=geo_han,
                             world_city_countries=world_city_countries):
                continue
        seen.add(f)
        out.append(clean)
    return out


def safe_station_name(name: str, cc: str, city_prefixes: list[str]) -> bool:
    """True when `name` is a clean, city-prefixed rail station name (not a bare station word, airport, generic
    '<City> Station', or foreign flight_places.tsv match)."""
    from tripwright.render import links

    clean = " ".join(str(name or "").split())
    if not clean or "," in clean or "/" in clean:
        return False
    if not STATION_SCRIPT.fullmatch(clean):
        return False
    if STATION_AIRPORT_STOP.search(clean) or PAREN_NOISE.search(clean) or ADMIN_UNIT.search(clean):
        return False
    if clean.endswith(("'", "’", "-")):
        return False
    fc = folded(clean)
    # Must strictly start with one of this city's own names (at a word/hyphen/paren boundary) so bare station names
    # ('Termini', 'Centrale', 'Gare de Lyon', 'St Pancras') and unrelated stations never enter.
    matched_prefix = False
    for pref_raw in city_prefixes:
        fp = folded(pref_raw)
        if not fp or len(fp) < 3 or fc == fp:
            continue
        if not fc.startswith(fp):
            continue
        # Verify boundary in accent-stripped lowercase text (space, hyphen, or '(' after city name).
        plain_clean = "".join(c for c in unicodedata.normalize("NFKD", clean) if not unicodedata.combining(c)).casefold()
        plain_pref = "".join(c for c in unicodedata.normalize("NFKD", pref_raw) if not unicodedata.combining(c)).casefold()
        if plain_clean.startswith(plain_pref) and len(plain_clean) > len(plain_pref):
            sep = plain_clean[len(plain_pref)]
            tail = plain_clean[len(plain_pref):].lstrip(" -–—")
            if sep in (" ", "-", "–", "—", "(") and tail:
                # Reject generic "<City> Station" / "<City> Train Station" / "<City> Railway Station"
                if GENERIC_STATION_TAIL.fullmatch(tail):
                    return False
                matched_prefix = True
                break
    if not matched_prefix:
        return False
    # Never claim a name that flight_places.tsv resolves to a different country or an airport.
    fp = links.flight_place(clean)
    if fp is not None and not isinstance(fp, links.Unsure):
        places = links.flight_places()["places"]
        place = ("city", fp) if ("city", fp) in places else ("airport", fp)
        if place in places and (place[0] == "airport" or places[place][0] != cc):
            return False
    return True


def collect_stations(responses: list[tuple[str, list]], city_pos_id: int | None, cc: str, lat: float, lon: float,
                     city_names_raw: list[str]) -> list[dict]:
    """Collect up to MAX_STATIONS top Omio rail stations belonging to this city, each carrying its Omio source URL."""
    # Prefer longest city prefixes first when checking station prefix boundaries.
    prefixes = sorted({n.strip() for n in city_names_raw if n and len(folded(n)) >= 3 and not HAN_NAME.fullmatch(n.strip())},
                      key=lambda s: -len(s))
    city_folded = {folded(n) for n in city_names_raw if n}
    candidates: list[tuple[int, int, str, str]] = []  # (searchVolume, positionId, station_name, source_url)
    seen_pos_cand: set[tuple[str, str]] = set()
    for source_url, payload in responses:
        if not isinstance(payload, list):
            continue
        for item in payload:
            if item.get("type") != "station" or not item.get("inEurope"):
                continue
            if (item.get("countryCode") or "").upper() != cc:
                continue
            ilat, ilon = item.get("latitude"), item.get("longitude")
            if ilat is None or ilon is None:
                continue
            dist = km(lat, lon, float(ilat), float(ilon))
            same_city = city_pos_id is not None and item.get("locationPositionId") == city_pos_id
            if not same_city and dist > MAX_STATION_KM:
                continue
            if dist > MAX_KM:
                continue
            vol = int(item.get("searchVolume") or 0)
            pid = int(item.get("positionId") or 0)
            for cand in (item.get("defaultName"), (item.get("translatedNames") or {}).get("en")):
                if not cand:
                    continue
                clean = " ".join(str(cand).split())
                fc = folded(clean)
                if not fc or fc in city_folded:
                    continue
                if not safe_station_name(clean, cc, prefixes):
                    continue
                key = (fc, source_url)
                if key in seen_pos_cand:
                    continue
                seen_pos_cand.add(key)
                candidates.append((vol, pid, clean, source_url))

    candidates.sort(key=lambda row: (-row[0], row[2]))
    out: list[dict] = []
    seen_folded: set[str] = set()
    seen_pids: set[int] = set()
    for vol, pid, clean, source_url in candidates:
        fc = folded(clean)
        if fc in seen_folded:
            continue
        if pid not in seen_pids:
            if len(seen_pids) >= MAX_STATIONS:
                continue
            if len(seen_pids) >= 1 and vol < 100:
                continue
            seen_pids.add(pid)
        seen_folded.add(fc)
        out.append({"name": clean, "source": source_url})
    return out


def format_yaml(cities: dict[str, dict], read_date: str) -> str:
    lines = [HEADER.format(read=read_date)]
    for key in sorted(cities):
        city = cities[key]
        lines.append(f"  {key}:\n")
        lines.append(f"    country: {json.dumps(city['country'], ensure_ascii=False)}\n")
        names_json = ", ".join(json.dumps(n, ensure_ascii=False) for n in city["names"])
        lines.append(f"    names: [{names_json}]\n")
        if "prefix_names" in city:
            pnames_json = ", ".join(json.dumps(n, ensure_ascii=False) for n in city["prefix_names"])
            lines.append(f"    prefix_names: [{pnames_json}]\n")
        omio = city["omio"]
        lines.append(f"    omio: {{name: {json.dumps(omio['name'], ensure_ascii=False)}, "
                     f"source: {json.dumps(omio['source'], ensure_ascii=False)}}}\n")
        if "flixbus" in city:
            fb = city["flixbus"]
            lines.append(f"    flixbus: {{id: {json.dumps(fb['id'], ensure_ascii=False)}, "
                         f"source: {json.dumps(fb['source'], ensure_ascii=False)}}}\n")
        if city.get("stations"):
            lines.append("    stations:\n")
            for stn in city["stations"]:
                lines.append(f"      - {{name: {json.dumps(stn['name'], ensure_ascii=False)}, "
                             f"source: {json.dumps(stn['source'], ensure_ascii=False)}}}\n")
        if "hostelworld" in city:
            hw = city["hostelworld"]
            lines.append(f"    hostelworld: {{id: {hw['id']}, "
                         f"source: {json.dumps(hw['source'], ensure_ascii=False)}}}\n")
        if "vio" in city:
            vio = city["vio"]
            lines.append(f"    vio: {{id: {vio['id']}, "
                         f"source: {json.dumps(vio['source'], ensure_ascii=False)}}}\n")
    return "".join(lines)


def build(cities_txt: Path, existing_yaml: Path | None, *, cache_dir: Path | None = None,
          workers: int = 8) -> dict[str, dict]:
    existing_all: dict[str, dict] = {}
    if existing_yaml and existing_yaml.exists():
        existing_all = (yaml.safe_load(existing_yaml.read_text(encoding="utf-8")) or {}).get("cities") or {}
    # Keep only hand-curated seed cities (those carrying Hostelworld or Vio stay IDs: the original 34) as seeds so
    # rerunning the script against its own output is strictly idempotent.
    existing = {k: v for k, v in existing_all.items() if "hostelworld" in v or "vio" in v}

    geo_rows = load_geonames(cities_txt)
    world_city_countries = load_world_city_countries(cities_txt)
    code_countries, non_eu_own_names = load_flight_guards()

    # Index GeoNames rows by folded name/ascii/alts to attach coordinates & country to existing 34 cities.
    geo_by_folded: dict[str, list[dict]] = {}
    for row in geo_rows:
        for label in (row["name"], row["ascii"], *row["alts"]):
            f = folded(label)
            if f:
                geo_by_folded.setdefault(f, []).append(row)

    # 1. Start with existing seed cities (preserve exact keys, omio/flixbus/hostelworld/vio IDs and existing names).
    selected: list[dict] = []
    seen_geoids: set[str] = set()

    for key, entry in sorted(existing.items()):
        omio_name = entry["omio"]["name"]
        matches: list[dict] = []
        for probe in (omio_name, *entry["names"], key):
            matches.extend(geo_by_folded.get(folded(probe), []))
        if entry.get("country"):
            cc_matches = [m for m in matches if m["country"] == entry["country"]]
            matches = cc_matches or matches
        geo = max(matches, key=lambda m: m["pop"]) if matches else None
        if geo is None:
            raise ValueError(f"Could not match existing ground city {key!r} ({omio_name!r}) in GeoNames")
        seen_geoids.add(geo["geonameid"])
        selected.append(dict(geo, existing_key=key, existing_entry=entry))

    # 2. Add European cities from GeoNames meeting the population/seat threshold.
    for row in sorted(geo_rows, key=lambda r: (-r["pop"], r["ascii"])):
        if row["geonameid"] in seen_geoids:
            continue
        if row["pop"] >= 100_000 or (row["pop"] >= 75_000 and row["feature"] in SEAT_CODES):
            seen_geoids.add(row["geonameid"])
            selected.append(dict(row, existing_key=None, existing_entry=None))

    # 3. Query Omio (cities + stations) and FlixBus concurrently (cached when --cache is given).
    def fetch_extra_station_responses(omio_item: dict, base_source: str, base_data: list, cc: str,
                                      extra_terms: list[str]) -> list[tuple[str, list]]:
        responses: list[tuple[str, list]] = [(base_source, base_data)]
        queried = {base_source}
        local_lang = LOCAL_LANG.get(cc)
        terms = list(extra_terms)
        if local_lang:
            lv = (omio_item.get("translatedCityNames") or {}).get(local_lang)
            if lv:
                terms.append(str(lv).strip())
        omio_name = (omio_item.get("defaultCityName") or omio_item.get("defaultName") or "").strip()
        for term in terms:
            if not term or folded(term) == folded(omio_name):
                continue
            url = omio_url(term)
            if url in queried:
                continue
            queried.add(url)
            payload = fetch_json(url, cache_dir)
            if isinstance(payload, list):
                responses.append((url, payload))
        return responses

    def enrich(item: dict) -> dict | None:
        cc, lat, lon = item["country"], item["lat"], item["lon"]
        geo_names = {folded(x) for x in (item["name"], item["ascii"], *item["alts"]) if x}
        geo_han = [x for x in item["alts"] if HAN_NAME.fullmatch(x) and not HAN_ADMIN_END.search(x)]
        for x in item["alts"]:
            if HAN_NAME.fullmatch(x):
                stripped = HAN_ADMIN_END.sub("", x)
                if stripped:
                    geo_names.add(folded(stripped))
        if item["existing_entry"] is not None:
            base = item["existing_entry"]
            prefix_names = list(base.get("prefix_names") or base["names"])
            geo_names |= flight_city_han([base["omio"]["name"], *prefix_names, item["name"], item["ascii"]], cc)
            omio_item, omio_source, omio_data = query_omio(base["omio"]["name"], cc, lat, lon, set(), cache_dir)
            names = collect_names(
                base["omio"]["name"], [item["name"], item["ascii"]], omio_item, cc,
                code_countries, non_eu_own_names, geo_names=geo_names, geo_han=geo_han,
                preserve=prefix_names, world_city_countries=world_city_countries,
            )
            stations: list[dict] = []
            if omio_item is not None:
                extra_terms = [item["name"]]
                # For multi-word seed names (e.g. "Frankfurt am Main"), also query shorter seed name ("Frankfurt")
                # so Omio returns main rail stations such as "Frankfurt (Main) Hbf".
                if len(base["omio"]["name"].split()) >= 2:
                    for seed_name in prefix_names:
                        if len(seed_name.split()) == 1 and LATIN_NAME.fullmatch(seed_name):
                            extra_terms.append(seed_name)
                            break
                responses = fetch_extra_station_responses(omio_item, omio_source, omio_data, cc, extra_terms)
                stations = collect_stations(responses, omio_item.get("positionId"), cc, lat, lon, names)
            out = {
                "country": cc,
                "names": names,
                "prefix_names": prefix_names,
                "omio": dict(base["omio"]),
                "_rank": (1, (omio_item or {}).get("searchVolume") or 0, item["pop"]),
            }
            if "flixbus" in base:
                out["flixbus"] = dict(base["flixbus"])
            if stations:
                out["stations"] = stations
            if "hostelworld" in base:
                out["hostelworld"] = dict(base["hostelworld"])
            if "vio" in base:
                out["vio"] = dict(base["vio"])
            return {"key": item["existing_key"], "entry": out}

        # Try English/ASCII name first, then local name on Omio.
        omio_item, omio_source, omio_data = query_omio(item["ascii"], cc, lat, lon, geo_names, cache_dir)
        if omio_item is None and item["name"] != item["ascii"]:
            omio_item, omio_source, omio_data = query_omio(item["name"], cc, lat, lon, geo_names, cache_dir)
        if omio_item is None:
            return None
        omio_name = (omio_item.get("defaultCityName") or omio_item.get("defaultName") or "").strip()
        # Normalize spaced hyphen ("Vitoria - Gasteiz") and trailing apostrophe ("Mariupol'") for display/validation
        # while keeping Omio's exact `omio_name` in `omio.name`.
        primary_display = re.sub(r"\s+-\s+", "-", omio_name).strip("'’")
        if not safe_name(primary_display, cc, code_countries, non_eu_own_names, is_own=True, geo_han=geo_han,
                         world_city_countries=world_city_countries):
            # Primary name belongs to another country in flight_places.tsv or collides with a foreign 3-letter IATA code.
            return None

        geo_names |= flight_city_han([primary_display, omio_name, item["name"], item["ascii"]], cc)
        names = collect_names(
            primary_display, [item["name"], item["ascii"]], omio_item, cc,
            code_countries, non_eu_own_names, geo_names=geo_names, geo_han=geo_han,
            world_city_countries=world_city_countries,
        )
        if not names:
            return None
        key = slug(omio_name)
        if not key or len(folded(key)) < 3:
            return None

        # Known names for FlixBus city-name verification (GeoNames + Omio, never blind distance-only matching).
        known_for_fb = set(geo_names) | {folded(n) for n in names} | {folded(omio_name), folded(key)}
        fb_item, fb_source = query_flixbus(omio_name, cc, lat, lon, known_for_fb, cache_dir)
        if fb_item is None and folded(item["name"]) != folded(omio_name):
            fb_item, fb_source = query_flixbus(item["name"], cc, lat, lon, known_for_fb, cache_dir)
        if fb_item is None and folded(item["ascii"]) not in {folded(omio_name), folded(item["name"])}:
            fb_item, fb_source = query_flixbus(item["ascii"], cc, lat, lon, known_for_fb, cache_dir)

        responses = fetch_extra_station_responses(omio_item, omio_source, omio_data, cc, [item["name"]])
        stations = collect_stations(responses, omio_item.get("positionId"), cc, lat, lon, names)

        out = {
            "country": cc,
            "names": names,
            "omio": {"name": omio_name, "source": omio_source},
            "_rank": (0, omio_item.get("searchVolume") or 0, item["pop"]),
        }
        if fb_item is not None:
            out["flixbus"] = {"id": fb_item["id"], "source": fb_source}
        if stations:
            out["stations"] = stations
        return {"key": key, "entry": out}

    enriched: list[dict] = []
    with concurrent.futures.ThreadPoolExecutor(max_workers=workers) as pool:
        for res in pool.map(enrich, selected):
            if res is not None:
                enriched.append(res)

    # 4. Resolve key, name, FlixBus UUID and station collisions deterministically: seeds first, then volume/population.
    enriched.sort(key=lambda item: (-item["entry"]["_rank"][0], -item["entry"]["_rank"][1], -item["entry"]["_rank"][2], item["key"]))
    cities: dict[str, dict] = {}
    used_folded: set[str] = set()
    used_flixbus_ids: set[str] = set()

    for item in enriched:
        key = item["key"]
        entry = item["entry"]
        is_existing = entry["_rank"][0] == 1
        if key in cities or folded(key) in used_folded:
            if is_existing:
                raise ValueError(f"Duplicate existing key {key!r}")
            continue  # drop smaller same-named European city (e.g. Brest BY vs Brest FR)
        kept_names = []
        for name in entry["names"]:
            fn = folded(name)
            if fn == folded(key) or fn not in used_folded:
                kept_names.append(name)
        if not kept_names:
            continue
        if not is_existing and folded(entry["omio"]["name"]) in used_folded:
            continue
        if "flixbus" in entry:
            fb_id = entry["flixbus"]["id"]
            if fb_id in used_flixbus_ids:
                if is_existing:
                    raise ValueError(f"Duplicate existing FlixBus ID {fb_id!r} on {key!r}")
                entry.pop("flixbus")
            else:
                used_flixbus_ids.add(fb_id)
        used_folded.add(folded(key))
        for name in kept_names:
            used_folded.add(folded(name))
        entry.pop("_rank", None)
        entry["names"] = kept_names
        cities[key] = entry

    # Deduplicate station names across cities (city names always win; earlier higher-volume cities win station ties).
    used_station_folded: set[str] = set(used_folded)
    for key in [item["key"] for item in enriched if item["key"] in cities]:
        entry = cities[key]
        if "stations" not in entry:
            continue
        kept_stations = []
        for stn in entry["stations"]:
            fs = folded(stn["name"])
            if fs and fs not in used_station_folded:
                used_station_folded.add(fs)
                kept_stations.append(stn)
        if kept_stations:
            entry["stations"] = kept_stations
        else:
            entry.pop("stations")

    return cities


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--cities", type=Path, required=True, help="cities15000.txt from GeoNames cities15000.zip")
    parser.add_argument("--existing", type=Path, default=DEFAULT_OUT, help="existing ground_cities.yaml to preserve")
    parser.add_argument("--cache", type=Path, default=None, help="optional directory to cache Omio/FlixBus responses")
    parser.add_argument("--read", default="2026-12-14", help="date the sources were read (YYYY-MM-DD)")
    parser.add_argument("--workers", type=int, default=8, help="concurrent HTTP lookups")
    parser.add_argument("--out", type=Path, default=DEFAULT_OUT)
    parser.add_argument("--check", action="store_true", help="write nothing; exit 1 if output would change")
    args = parser.parse_args(argv)

    cities = build(args.cities, args.existing, cache_dir=args.cache, workers=args.workers)
    text = format_yaml(cities, args.read)
    if args.check:
        current = args.out.read_text(encoding="utf-8") if args.out.exists() else ""
        if current != text:
            print("ground_cities.yaml would change; run without --check", file=sys.stderr)
            return 1
        print(f"ground_cities.yaml is current ({len(cities)} cities)")
        return 0
    args.out.write_text(text, encoding="utf-8")
    with_fb = sum(1 for c in cities.values() if "flixbus" in c)
    total_stns = sum(len(c.get("stations") or ()) for c in cities.values())
    print(f"wrote {args.out}: {len(cities)} cities ({with_fb} with FlixBus, {total_stns} stations, {len(text) / 1024:.1f} KiB)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
