"""Map, timetable and fare search link formats.

Each builder owns one vendor's URL format and its encoding, and says whether the vendor documents it. None of these
links has been opened on a phone: whether a chat app hands them to the map app or to its in-app browser is not verified
(未在手机上验证, design 9.3, W-13). Google and Apple have no departure-time parameter, so their links leave out the
origin and start from the phone's position at the current time; only the ÖBB Scotty query carries a date and a clock time.
Fare search links (2026-12-12) open a vendor's own results page with the route and dates filled in; the service builds
them without any network call, and the prices stay on the vendor's page.
"""
from __future__ import annotations

import re
import unicodedata
from datetime import date
from functools import cache
from importlib.resources import files
from urllib.parse import quote, quote_plus, urlencode

import yaml

from tripwright import fares

MAX_LENGTH = 2048  # Google's documented URL limit; the shortest of the three formats.
PUBLIC = {"transit", "bus", "train", "tram", "metro", "subway", "ferry", "boat", "coach"}
GOOGLE_MODES = {"walk": "walking", "walking": "walking", "drive": "driving", "driving": "driving", "car": "driving",
                "taxi": "driving", "bike": "bicycling", "bicycle": "bicycling", "bicycling": "bicycling"}
APPLE_MODES = {"walking": "walking", "driving": "driving", "bicycling": "cycling", "transit": "transit"}
LABELS = {
    "google-maps": {"zh": "Google 地图", "en": "Google Maps"},
    "apple-maps": {"zh": "Apple 地图", "en": "Apple Maps"},
    "oebb-scotty": {"zh": "ÖBB / Scotty", "en": "ÖBB / Scotty"},
}


def label(tool: str, language: str = "zh") -> str:
    return LABELS[tool]["en" if language == "en" else "zh"]


def google_mode(mode: str) -> str:
    return "transit" if mode in PUBLIC else GOOGLE_MODES.get(mode, "transit")


def checked(url: str) -> str:
    if len(url) > MAX_LENGTH:
        raise ValueError(f"Link is {len(url)} characters; map links must stay within {MAX_LENGTH}")
    return url


def encoded(value: str) -> str:
    if not value.strip():
        raise ValueError("A link needs a non-empty place")
    return quote(value.strip(), safe="")


def google_directions(destination: str, *, origin: str | None = None, mode: str = "transit") -> str:
    """Google Maps directions (W1). Format verified against the documentation only; not opened on a phone."""
    query = "api=1" + (f"&origin={encoded(origin)}" if origin else "")
    return checked(f"https://www.google.com/maps/dir/?{query}&destination={encoded(destination)}&travelmode={google_mode(mode)}")


def google_search(text: str, *, place_id: str | None = None) -> str:
    """Google Maps place search (W1). Not opened on a phone."""
    extra = f"&query_place_id={encoded(place_id)}" if place_id else ""
    return checked(f"https://www.google.com/maps/search/?api=1&query={encoded(text)}{extra}")


def apple_directions(destination: str, *, origin: str | None = None, mode: str = "transit") -> str:
    """Apple Maps directions, iOS 18.4 format (W2). Not opened on a phone; older iOS versions are not checked."""
    source = f"source={encoded(origin)}&" if origin else ""
    apple = APPLE_MODES[google_mode(mode)]
    return checked(f"https://maps.apple.com/directions?{source}destination={encoded(destination)}&mode={apple}")


def apple_place(name: str, *, coordinate: tuple[float, float] | None = None) -> str:
    """Apple Maps place (W2). Not opened on a phone."""
    if coordinate:
        return checked(f"https://maps.apple.com/place?coordinate={coordinate[0]},{coordinate[1]}&name={encoded(name)}")
    return checked(f"https://maps.apple.com/place?address={encoded(name)}")


def scotty_query(origin: str, destination: str, day: str, clock: str, *, arrive: bool = False, english: bool = False) -> str:
    """ÖBB Scotty classic query (C1, C2). A curl request with real station names returned departures on 2026-10-31;
    the page calls itself the old version that is no longer maintained. Not opened on a phone."""
    if not re.fullmatch(r"(?:[01]\d|2[0-3]):[0-5]\d", clock):
        raise ValueError("Scotty needs the time as HH:MM")
    when = date.fromisoformat(day).strftime("%d.%m.%Y")
    if not origin.strip() or not destination.strip():
        raise ValueError("A link needs a non-empty place")
    path = "en" if english else "dn"
    return checked(f"https://fahrplan.oebb.at/bin/query.exe/{path}?S={quote_plus(origin.strip())}&Z={quote_plus(destination.strip())}"
                   f"&date={when}&time={clock}&timesel={'arrive' if arrive else 'depart'}&start=1")


# --- fare search links -------------------------------------------------------------------------------------------------

SKYSCANNER = "https://skyscanner.net/g/referrals/v1/flights"
SKYSCANNER_DOCS = "https://developers.skyscanner.net/docs/referrals/flights-parameters"
CODE = re.compile(r"[A-Za-z]{3,4}")  # an IATA airport or city code (LHR, LON), or one of Skyscanner's own city codes (lond)
CURRENCY = re.compile(r"[A-Z]{3}")
MONTH = re.compile(r"\d{4}-\d{2}")
MAX_LEGS = 6  # Skyscanner's multicity page takes origin0 … origin5


WRITTEN_CODE = re.compile(r"(?<![A-Za-z])[A-Z]{3}(?![A-Za-z])")  # "Newark EWR", "London (LHR)": a capital code in a name
QUALIFIED = re.compile(r"^(?P<name>.+?)\s*(?:,\s*|\(\s*|\s+)(?P<country>[A-Za-z]{2})\s*\)?$")  # "Paris, FR", "Paris (fr)"
# Words that say "airport" and nothing about which one, in the languages of flight_places.tsv's names.
AIRPORT_WORDS = {"airport", "airports", "international", "intl", "regional", "municipal", "airfield", "field", "air",
                 "aeroporto", "aeropuerto", "aeroport", "flughafen", "flygplats", "lufthavn", "lentoasema", "luchthaven",
                 "lotnisko", "letiste", "the", "of", "de", "di", "del", "du", "la", "le"}
ALIAS_DOMINANT = 10  # a city's alias beats another city's own name only at 10 times the page rank
DOMINANT = 5  # of cities sharing a name, a link takes the biggest only when its page rank is 5 times the next one's


# ISO 3166-1 alpha-3 (iso-codes 4.18). Some country suffixes are also real airport codes.
_ISO3_COUNTRIES = frozenset("""
    ABW AFG AGO AIA ALA ALB AND ARE ARG ARM ASM ATA ATF ATG AUS AUT AZE BDI BEL BEN BES BFA BGD BGR
    BHR BHS BIH BLM BLR BLZ BMU BOL BRA BRB BRN BTN BVT BWA CAF CAN CCK CHE CHL CHN CIV CMR COD COG
    COK COL COM CPV CRI CUB CUW CXR CYM CYP CZE DEU DJI DMA DNK DOM DZA ECU EGY ERI ESH ESP EST ETH
    FIN FJI FLK FRA FRO FSM GAB GBR GEO GGY GHA GIB GIN GLP GMB GNB GNQ GRC GRD GRL GTM GUF GUM GUY
    HKG HMD HND HRV HTI HUN IDN IMN IND IOT IRL IRN IRQ ISL ISR ITA JAM JEY JOR JPN KAZ KEN KGZ KHM
    KIR KNA KOR KWT LAO LBN LBR LBY LCA LIE LKA LSO LTU LUX LVA MAC MAF MAR MCO MDA MDG MDV MEX MHL
    MKD MLI MLT MMR MNE MNG MNP MOZ MRT MSR MTQ MUS MWI MYS MYT NAM NCL NER NFK NGA NIC NIU NLD NOR
    NPL NRU NZL OMN PAK PAN PCN PER PHL PLW PNG POL PRI PRK PRT PRY PSE PYF QAT REU ROU RUS RWA SAU
    SDN SEN SGP SGS SHN SJM SLB SLE SLV SMR SOM SPM SRB SSD STP SUR SVK SVN SWE SWZ SXM SYC SYR TCA
    TCD TGO THA TJK TKL TKM TLS TON TTO TUN TUR TUV TWN TZA UGA UKR UMI URY USA UZB VAT VCT VEN VGB
    VIR VNM VUT WLF WSM YEM ZAF ZMB ZWE
""".split())


def _is_trailing_iso3(item: str, text: str) -> bool:
    return item in _ISO3_COUNTRIES and bool(re.search(rf"(?:,\s*{item}|\(\s*{item}\s*\))\s*$", text))


def _name_hits(name: str) -> set[tuple[str, str]]:
    names = flight_places()["names"]
    return names.get(folded(name), set()) | names.get("".join(name_words(name)), set())


def _matches_place(item: str, name: str, found: str | None) -> bool:
    if not found or not _known_code(item):
        return False
    if isinstance(found, Unsure):
        return any(related(item, code) for _, code in _name_hits(name))
    return related(item, found)


def _place_before_codes(text: str, capitals: bool) -> str | None:
    """Resolve a whole name before reading words like SAN or PAZ as codes."""
    paren = re.fullmatch(r"(?P<name>[^()]+?)\s*\(\s*(?P<code>[A-Z]{3})\s*\)", text)
    if paren and _matches_place(paren["code"], paren["name"], flight_place(paren["name"])):
        return paren["code"]
    if capitals or QUALIFIED.match(text):
        return flight_place(text)
    return None


def code(value: str) -> str:
    """An IATA airport or city code for a flight link. A three-letter code passes as it is; four letters are looked up
    as a name first ("Rome", "ROME", "oslo") and otherwise pass as Skyscanner's own city code when all one case
    ("lond", "LOND"). A name that carries exactly one capital three-letter code ("Newark EWR", "London (LHR)") gives
    that code, unless the rest of the name is a place the code does not belong to ("Paris, FRA" is Paris, not
    Frankfurt). Any other name is looked up in flight_places.tsv (OpenTravelData and OurAirports, 2026-12-12): a
    city's name gives its city code ("London": LON), an airport's name or its own word gives the airport ("London
    Heathrow", "Stansted": LHR, STN); a name in capitals is a name too ("NEW YORK"). A name the table cannot place, or
    places in two cities of like size, is refused with the names it knows that come closest. Strings and a table only:
    no network, no model."""
    text = str(value or "").strip()
    if CODE.fullmatch(text):
        if len(text) == 3:
            return text.upper()  # LHR, LON, lhr
        found = flight_place(text)
        if found is not None and not isinstance(found, Unsure):
            return found
        if isinstance(found, Unsure):
            unplaced(value, found)  # "LEON", "naha": a name of two places in any case, not a Skyscanner code (2026-12-13)
        if text.isupper() or text.islower():
            return text.upper()  # a Skyscanner city code (lond); "York" in title case is a name, refused below
    capitals = not any(char.islower() for char in text)
    found = _place_before_codes(text, capitals)
    if found is not None and not isinstance(found, Unsure):
        return found
    if isinstance(found, Unsure):
        unplaced(value, found)  # "SAN JOSE", "LA PAZ": its words are not the codes SAN or PAZ (2026-12-13)
    written = sorted(set(WRITTEN_CODE.findall(text)))
    if len(written) == 1:
        return within(written[0], text)
    if len(written) > 1 and not capitals:
        raise ValueError(f"A flight link needs one IATA airport or city code a place, got {value!r}: it holds more than "
                         "one code; pass one code per leg")
    found = found if capitals else flight_place(text)
    if found is not None and not isinstance(found, Unsure):
        return found
    unplaced(value, found or refused(text))


def unplaced(value, why: str):
    """Refuse a name that gives no one code, with why (an Unsure sentence, or the nearest names)."""
    raise ValueError(f"A flight link needs an IATA airport or city code (e.g. LHR, LON) or a city or airport name, got "
                     f"{value!r}: {why}; or for a bus or train search give the leg by=\"ground\"")


def _known_code(text: str) -> str | None:
    """Return `text` uppercased when it is a known IATA city or airport code in flight_places.tsv, else None."""
    places = flight_places()["places"]
    upper = text.upper()
    if ("city", upper) in places or ("airport", upper) in places:
        return upper
    return None


class UnmatchedPlace(ValueError):
    """A place name or code not in the service's table, or matching more than one city (as opposed to malformed input)."""

    def __init__(self, message: str, *, reason: str):
        super().__init__(message)
        self.reason = reason


def _refuse_fare_place(value: str, why: str | None = None, *, field: str = "place", unmatched: bool = True) -> None:
    detail = f": {why}" if why else ""
    if field == "place":
        msg = (
            f"arguments.place needs a city name (e.g. 'Munich', 'Paris') or a 3-letter IATA city code "
            f"(e.g. 'MUC', 'PAR'), got {value!r}{detail}; omit place to record the fare anyway "
            f"(reminders then clear by date), or pass a city name or 3-letter IATA city code in the table"
        )
    else:
        msg = (
            f"arguments.{field} needs a city or airport name (e.g. 'Berlin', 'London Heathrow') or a 3-letter IATA code "
            f"(e.g. 'BER', 'LHR'), got {value!r}{detail}; omit from/to to record the fare anyway, "
            f"or pass a city or airport name or 3-letter IATA code in the table"
        )
    if unmatched:
        raise UnmatchedPlace(msg, reason=why or "empty or unrecognized place")
    raise ValueError(msg)


def _ground_canonical(city: dict) -> str:
    """Normalize a ground_cities.yaml entry to its same-country flight_places city code when one exists
    (e.g. Frankfurt am Main -> FRA, Prague -> PRG), else its primary ground city name (e.g. Basel, Galway)."""
    places = flight_places()["places"]
    cc = city.get("country")
    omio_name = (city.get("omio") or {}).get("name")
    candidates = ([omio_name] if omio_name else []) + list(city.get("names") or ())
    for candidate in candidates:
        found = placed(candidate, cc) if cc else flight_place(candidate)
        if found is not None and not isinstance(found, Unsure) and ("city", found) in places:
            if not cc or places[("city", found)][0] == cc:
                return found
    return city["names"][0]


def fare_place(value: str, *, field: str = "place") -> str:
    """Resolve a fare's `place`, `from`, or `to` to a known IATA city/airport code (or a ground_cities.yaml city name
    when the city only appears there, e.g. Basel, Galway), using exact table lookup only (no first-word prefix
    guessing). For `from`/`to`, exact sourced rail station names in `ground_cities.yaml` (e.g. "Amsterdam Centraal",
    "Roma Termini", "Basel SBB") also resolve to their city's canonical code or ground name. Unknown or ambiguous names
    raise `UnmatchedPlace` (a `ValueError` subclass); malformed inputs (empty or multiple codes) raise plain
    `ValueError`."""
    def _refuse_unsure(why: str) -> None:
        if field == "place":
            raise UnmatchedPlace(
                f"arguments.place needs a city name or IATA city code, got {value!r}: {why}; "
                "omit place to record the fare anyway (reminders then clear by date)",
                reason=why,
            )
        raise UnmatchedPlace(
            f"arguments.{field} needs a city or airport name or 3-letter IATA code, got {value!r}: {why}; "
            f"or omit from/to to record the fare anyway",
            reason=why,
        )

    def _from_table(name: str) -> str | None:
        found = flight_place(name)
        if isinstance(found, Unsure):
            _refuse_unsure(found)
        return found

    def _ground(name: str) -> str | None:
        f = folded(name)
        key = ground_names().get(f)
        if key:
            city = ground_cities()[key]
            return city["names"][0] if field == "place" else _ground_canonical(city)
        if field != "place":
            station_key = ground_station_names().get(f)
            if station_key:
                return _ground_canonical(ground_cities()[station_key])
        return None

    text = str(value or "").strip()
    if not text:
        _refuse_fare_place("", field=field, unmatched=False)
    if re.fullmatch(r"[A-Za-z]{3}", text):
        if text.isupper() or text.islower():
            result = _known_code(text) or _from_table(text)
        else:
            # Title-case 3-letter city names ("Kos" -> KGS, "Pau" -> PUF) check exact city spellings before IATA codes,
            # while title-case codes ("Bud", "Las", "Sea") avoid falling into airport by_words.
            folded_text = folded(text)
            table = flight_places()
            exact_cities = [
                place for place in table["names"].get(folded_text, ())
                if place[0] == "city" and any(folded(spelling) == folded_text for spelling in table["spellings"][place])
            ]
            result = (_from_table(text) if exact_cities else None) or _known_code(text) or _from_table(text)
        if result or (result := _ground(text)):
            return result
        _refuse_fare_place(value, refused(text), field=field)
    capitals = not any(char.islower() for char in text)
    result = _place_before_codes(text, capitals)
    if isinstance(result, Unsure):
        _refuse_unsure(result)
    if result:
        return result
    written = sorted(set(WRITTEN_CODE.findall(text)))
    if len(written) > 1 and (not capitals or sum(1 for item in written if _known_code(item)) > 1):
        if field == "place":
            raise ValueError(f"arguments.place takes one city name or IATA code, got {value!r}: it holds more than one "
                             "code; pass one city name or IATA city code; or omit place to record the fare anyway")
        raise ValueError(
            f"arguments.{field} takes one city or airport name or 3-letter IATA code, got {value!r}: it holds more "
            f"than one code; pass one city or airport name or 3-letter IATA code, or omit from/to to record the fare anyway"
        )
    if len(written) == 1:
        item = written[0]
        rest = re.sub(r"^[\s,.;:()\-–—]+|[\s,.;:()\-–—]+$", "", WRITTEN_CODE.sub(" ", text, count=1))
        if not re.search(r"[A-Za-z\u4e00-\u9fff]{2}", rest):
            if result := _known_code(item):
                return result
        else:
            other = flight_place(rest)
            if _matches_place(item, rest, other):
                return item
            if isinstance(other, Unsure):
                _refuse_unsure(other)
            if other is not None:
                return other
            # An unknown town can carry a country suffix or contain a word like SAN.
            if not capitals and not _is_trailing_iso3(item, text) and not re.search(rf",\s*{item}\s*$", text):
                if result := _known_code(item):
                    return result
    if not capitals and (result := _from_table(text)):
        return result
    if result := _ground(text):
        return result
    _refuse_fare_place(value, refused(text), field=field)


def within(written: str, text: str) -> str:
    """The code a name carries ("London (LHR)": LHR), or the place the rest of the name gives when the code is not
    that place's or one of its airports ("Paris, FRA": PAR; "New York, USA": NYC)."""
    rest = re.sub(r"^[\s,.;:()\-–—]+|[\s,.;:()\-–—]+$", "", WRITTEN_CODE.sub(" ", text, count=1))
    other = flight_place(rest) if re.search(r"[A-Za-z\u4e00-\u9fff]{2}", rest) else None
    if isinstance(other, Unsure):
        if _matches_place(written, rest, other):
            return written
        unplaced(text, other)
    if other is None and _is_trailing_iso3(written, text):
        unplaced(text, refused(rest))
    return written if other is None or related(written, other) else other


def related(one: str, other: str) -> bool:
    """Whether two codes are one place: the same code, an airport and its city, or two airports of one city."""
    places = flight_places()["places"]
    city = {code: places[("airport", code)][2] if ("airport", code) in places else code for code in (one, other)}
    return one == other or city[one] == city[other]


class Unsure(str):
    """Why a known name gives no one code: flight_place returns it in place of a code."""


def name_words(text: str) -> list[str]:
    """A name's words, folded, without the words that only say "airport"."""
    return [word for word in (folded(part) for part in re.split(r"[\s\-/,()'’.]+", text)) if word and word not in AIRPORT_WORDS]


@cache
def flight_places() -> dict:
    """flight_places.tsv read once. A place is (kind, code): a city and its airport often share a code (TRN), and a
    bare city name means the city. `places`: place → (country, page rank, city code, its own name); `spellings`:
    place → its names; `names`: folded name (also without its airport words) → places; `words`: a folded word →
    the airports whose own names hold it and whose city's names do not ("heathrow", "stansted"; not "york" for New
    York's airports)."""
    places, spellings, names, words = {}, {}, {}, {}
    for line in (files(__package__) / "flight_places.tsv").read_text(encoding="utf-8").splitlines():
        if not line or line.startswith("#"):
            continue
        kind, code, country, rank, city, joined = line.split("\t")
        place = (kind, code)
        spellings[place] = joined.split("|")
        places[place] = (country, float(rank or 0), city, spellings[place][0])
        for name in spellings[place]:
            for key in {folded(name), "".join(name_words(name))} - {""}:
                names.setdefault(key, set()).add(place)
    for place, (_, _, city, _) in places.items():
        if place[0] == "airport":
            town = {word for name in spellings.get(("city", city), []) for word in name_words(name)}
            for word in {word for name in spellings[place] for word in name_words(name)} - town:
                words.setdefault(word, set()).add(place)
    return dict(places=places, spellings=spellings, names=names, words=words)


def flight_place(text: str) -> str | None:
    """The code a place name gives (flight_places.tsv), an Unsure sentence saying why it gives none when the name is
    known but not enough, or None when the table does not know it. "Paris, FR" or "Paris (FR)" keeps to one country."""
    qualified = QUALIFIED.match(text.strip())
    if qualified and folded(text) not in flight_places()["names"]:
        for country in (qualified["country"].upper(), None):  # "Portland OR": OR is a state, not a country
            found = placed(qualified["name"], country)
            if found is not None:
                return found
    return placed(text, None)


def placed(text: str, country: str | None) -> str | None:
    table = flight_places()
    places = table["places"]
    hits = {place for place in _name_hits(text) if country is None or places[place][0] == country}
    cities = sorted((place for place in hits if place[0] == "city"), key=lambda place: -places[place][1])
    if cities:
        # a city's own name before another's alias: "Victoria" is Victoria, Canada, and an old name of Hong Kong, five
        # times bigger; a name that is one city's own and a bigger city's alias is not taken silently, unless the bigger
        # one is ALIAS_DOMINANT times bigger ("Roma": Rome, not Roma in Queensland)
        own = [place for place in cities if folded(table["spellings"][place][0]) in {folded(text), "".join(name_words(text))}]
        if own and own[0] != cities[0] and places[cities[0]][1] < ALIAS_DOMINANT * places[own[0]][1]:
            return Unsure(f"{text!r} is the name of {listed(own)} and another name of "
                          f"{listed([place for place in cities if place not in own])}; pass one of these codes")
        pool = own if own and own[0] == cities[0] else cities
        if len(pool) == 1 or places[pool[0]][1] >= DOMINANT * places[pool[1]][1]:
            return pool[0][1]
        return Unsure(f"{text!r} names more than one city: {listed(pool)}; " + choose(pool))
    pool = hits or by_words(text, country)
    if not pool:
        return None
    if len(pool) == 1:
        return next(iter(pool))[1]
    towns = {places[place][2] for place in pool}
    if len(towns) == 1 and ("city", next(iter(towns))) in places:
        return next(iter(towns))  # names every airport of one city: the city's code covers them all
    return Unsure(f"{text!r} fits more than one airport: {listed(sorted(pool))}; pass one of these codes")


def by_words(text: str, country: str | None) -> set:
    """The airports a name of words fits ("London Heathrow", "Paris Beauvais"): it holds a word only that airport's
    own names hold, and no word that neither it nor its city goes by."""
    table = flight_places()
    places, spellings, words = table["places"], table["spellings"], table["words"]
    given = set(name_words(text))
    found = set().union(*(words.get(word, set()) for word in given)) if given else set()
    fits = set()
    for place in found:
        if country is not None and places[place][0] != country:
            continue
        known = {word for name in spellings[place] + spellings.get(("city", places[place][2]), [])
                 for word in name_words(name)}
        if given <= known:
            fits.add(place)
    return fits


def choose(chosen: list[tuple[str, str]]) -> str:
    """What to send instead: one of the codes, or the name with its country when that tells the places apart."""
    places = flight_places()["places"]
    countries = [places[place][0] for place in chosen]
    if len(set(countries)) == len(countries):
        return f"pass the code, or the name with its country (\"{places[chosen[0]][3]}, {countries[0]}\")"
    return "pass one of these codes"  # two Portlands in the US: a country does not tell them apart


def rank(place: tuple[str, str]) -> float:
    """A place's page rank; an airport's is its city's."""
    places = flight_places()["places"]
    return places[place][1] or places.get(("city", places[place][2]), (None, 0.0))[1]


def listed(chosen: list[tuple[str, str]], limit: int = 6) -> str:
    places = flight_places()["places"]
    return "; ".join(f"{places[place][3]}, {places[place][0]} ({place[1]})" for place in chosen[:limit])


def refused(text: str) -> str:
    """Why a name gives no code: it is not in the table; the table's names that come closest, if any."""
    import difflib

    names = flight_places()["names"]
    near = difflib.get_close_matches(folded(text), list(names), n=8, cutoff=0.75)
    chosen = sorted(dict.fromkeys(place for key in near for place in names[key]),  # the bigger places first
                    key=lambda place: (-rank(place), place[0] != "city", place[1]))
    return "no city or airport of that name in the service's table" + \
        (f"; the nearest it knows: {listed(chosen, 4)}" if chosen else "")


def day_or_month(value: str) -> str:
    """YYYY-MM-DD, or YYYY-MM for a month whose day is still open."""
    if MONTH.fullmatch(value):
        date.fromisoformat(value + "-01")
        return value
    return date.fromisoformat(value).isoformat()


def is_return(legs: list[tuple[str, str, str]]) -> bool:
    """Two legs, the second back from the first's destination to its origin."""
    return len(legs) == 2 and (code(legs[1][0]), code(legs[1][1])) == (code(legs[0][1]), code(legs[0][0]))


def query_string(pairs: list[tuple[str, object]]) -> str:
    return urlencode([(key, value) for key, value in pairs if value is not None], quote_via=quote)


def skyscanner_flights(legs: list[tuple[str, str, str]], *, adults: int = 1, currency: str | None = None,
                       partner: str | None = None) -> str:
    """Skyscanner Affiliates Link API, flights results (documented, read 2026-12-12 on SKYSCANNER_DOCS): `day-view` for
    one way or a return, `multicity` for anything else (an open jaw, up to six legs). Each leg is (from, to, YYYY-MM-DD).
    `partner` is the deployment's own `mediaPartnerId`; without one the link carries none. The endpoint answers 301 to
    the results page; www.skyscanner.net refused a data-centre address with 403, so the landing page has not been seen.
    Not opened on a phone."""
    if not 1 <= len(legs) <= MAX_LEGS:
        raise ValueError(f"A Skyscanner flight link takes 1 to {MAX_LEGS} legs, got {len(legs)}: legs are one trip; for "
                         "other dates or airports, call links once for each search")
    tail = [("adultsv2", adults), ("currency", currency), ("mediaPartnerId", partner)]
    if len(legs) == 1 or is_return(legs):
        (origin, destination, outbound), back = legs[0], legs[1][2] if len(legs) == 2 else None
        pairs = [("origin", code(origin).lower()), ("destination", code(destination).lower()),
                 ("outboundDate", date.fromisoformat(outbound).isoformat()),
                 ("inboundDate", date.fromisoformat(back).isoformat() if back else None)]
        return checked(f"{SKYSCANNER}/day-view/?{query_string(pairs + tail)}")
    pairs = [pair for number, (origin, destination, day) in enumerate(legs)
             for pair in ((f"origin{number}", code(origin).lower()), (f"date{number}", date.fromisoformat(day).isoformat()),
                          (f"destination{number}", code(destination).lower()))]
    return checked(f"{SKYSCANNER}/multicity/?{query_string(pairs + tail)}")


def skyscanner_month(legs: list[tuple[str, str, str]], *, adults: int = 1, currency: str | None = None,
                     partner: str | None = None) -> str:
    """Skyscanner Affiliates Link API, `calendar-month-view` (documented, as above): a month of prices for one way or a
    return. A leg's date is YYYY-MM-DD (that day is preselected) or YYYY-MM. Skyscanner has no month view for an open
    jaw. Not opened on a phone."""
    if not (len(legs) == 1 or is_return(legs)):
        raise ValueError("Skyscanner's month view takes one way or a return only, not an open jaw")
    origin, destination, outbound = legs[0]
    back = day_or_month(legs[1][2]) if len(legs) == 2 else None
    outbound = day_or_month(outbound)
    pairs = [("origin", code(origin).lower()), ("destination", code(destination).lower()), ("oym", outbound[:7]),
             ("iym", back[:7] if back else None), ("rtn", 1 if back else 0),
             ("selectedoday", outbound[8:] or None), ("selectediday", (back[8:] or None) if back else None)]
    return checked(f"{SKYSCANNER}/calendar-month-view/?{query_string(pairs + [('adultsv2', adults), ('currency', currency), ('mediaPartnerId', partner)])}")


def google_flights(origin: str, destination: str, outbound: str, *, back: str | None = None, currency: str | None = None) -> str:
    """Google Flights search by a sentence in `q` (common format, not documented by Google: Google publishes no link
    format for Flights, and its exact `tfs=` parameter is an encoded protobuf). One way or a return. Not opened on a phone."""
    sentence = f"Flights from {code(origin)} to {code(destination)} on {date.fromisoformat(outbound).isoformat()}" + \
               (f" through {date.fromisoformat(back).isoformat()}" if back else "")
    return checked(f"https://www.google.com/travel/flights?{query_string([('q', sentence), ('curr', currency)])}")


def booking_stays(place: str, checkin: str, checkout: str, *, adults: int = 1, rooms: int = 1, currency: str | None = None) -> str:
    """Booking.com search results (common format, not documented by Booking: its documented interfaces are for
    contracted partners). Not opened on a phone."""
    if not place.strip():
        raise ValueError("A stay link needs a non-empty place")
    first, last = stay_dates(checkin, checkout)
    pairs = [("ss", place.strip()), ("checkin", first), ("checkout", last), ("group_adults", adults),
             ("no_rooms", rooms), ("group_children", 0), ("selected_currency", currency)]
    return checked(f"https://www.booking.com/searchresults.html?{query_string(pairs)}")


# --- bus, train and hostel search links (2026-12-12) ---------------------------------------------------------------------
# Each format was opened once with an invented search on 2026-12-12 and its page showed the route (or place) and the
# date filled in; see each builder. City IDs come from ground_cities.yaml, which says where each was read.

OMIO = "https://www.omio.com/links/626fa8a9-f982-43d0-ace9-9a13f6b14612"
OMIO_DOCS = "https://www.omio.com/affiliate/search-widget"
FLIXBUS = "https://shop.global.flixbus.com/search"  # the international shop, prices in euros; shop.flixbus.com is the US one


def folded(text: str) -> str:
    """A name compared without case, accents, spaces, hyphens or dots: "Zürich", "zurich" and "ZURICH" are one."""
    plain = "".join(char for char in unicodedata.normalize("NFKD", text) if not unicodedata.combining(char))
    return re.sub(r"[\s\-.'’]", "", plain.casefold())


GROUND_QUALIFIED = re.compile(r"^(?P<name>.+?)\s*(?:,\s*|\(\s*)(?P<country>[A-Za-z]{2})\s*\)?$")


@cache
def ground_cities() -> dict[str, dict]:
    loader = getattr(yaml, "CSafeLoader", yaml.SafeLoader)
    return yaml.load((files(__package__) / "ground_cities.yaml").read_text(encoding="utf-8"), Loader=loader)["cities"]


@cache
def ground_names() -> dict[str, str]:
    return {folded(name): key for key, city in ground_cities().items() for name in (key, *city["names"])}


@cache
def ground_station_names() -> dict[str, str]:
    return {
        folded(station["name"]): key
        for key, city in ground_cities().items()
        for station in city.get("stations") or ()
    }


@cache
def _ground_countries() -> frozenset[str]:
    return frozenset(city["country"] for city in ground_cities().values() if city.get("country"))


@cache
def _known_countries() -> frozenset[str]:
    return _ground_countries() | frozenset(info[0] for info in flight_places()["places"].values() if info[0])


@cache
def _seed_prefix_names() -> dict[str, str]:
    """Exact folded spellings of `main`'s original 34 hand-curated seed cities (each seed's key plus `prefix_names`
    preserved verbatim from `main`). Used only by `ground_city_lookup`'s legacy first-word fallback so ground legs keep
    100% of `main`'s 34-city station recognition (e.g. 'London St Pancras', 'London Victoria Coach Station', 'Wien Hbf',
    'Firenze SMN') without widening prefix matching to newly added cities or newly added 20-language translations."""
    return {
        folded(name): key
        for key, city in ground_cities().items()
        if "prefix_names" in city
        for name in (key, *city["prefix_names"])
    }


def ground_city_lookup(value: str) -> dict | None:
    """The city a ground leg names from ground_cities.yaml:
    1. exact folded city name or Omio-sourced rail station name across all cities (with optional ISO-2 country
       qualifier such as 'Florence, IT'; mismatched countries return None);
    2. for inputs without a comma or country qualifier, legacy first-word fallback restricted strictly to `main`'s
       original 34 seed cities."""
    text = str(value or "").strip()
    if not text:
        return None
    cities = ground_cities()
    names = ground_names()
    stations = ground_station_names()
    # Explicit ISO-2 country qualifier (", IT", "(US)"): country must match, never falls back across countries.
    qualified = GROUND_QUALIFIED.match(text)
    if qualified and qualified["country"].upper() in _known_countries():
        cc = qualified["country"].upper()
        inner = qualified["name"].strip()
        f_inner = folded(inner)
        key = names.get(f_inner) or stations.get(f_inner)
        if key and cities[key].get("country") == cc:
            return dict(cities[key], key=key)
        return None
    f = folded(text)
    if key := names.get(f) or stations.get(f):
        return dict(cities[key], key=key)
    if "," in text:
        return None
    seed_names = _seed_prefix_names()
    words = text.split()
    for size in range(len(words) - 1, 0, -1):
        if key := seed_names.get(folded(" ".join(words[:size]))):
            return dict(cities[key], key=key)
    return None


def ground_city(value: str) -> dict:
    """The city a ground leg names, from ground_cities.yaml (exact folded match across all cities and Omio-sourced
    rail/bus stations, plus `main`'s original 34-city legacy first-word fallback via `ground_city_lookup`); empty
    input or any other place is refused."""
    if not str(value or "").strip():
        raise ValueError("A link needs a non-empty place")
    found = ground_city_lookup(value)
    if found is None:
        total = len(ground_cities())
        raise ValueError(
            f"No bus and train search city for {value!r}: the service has IDs for {total} European cities "
            f"(e.g. london, paris, vienna, rome, palermo, galway); for another place search the operator's site directly"
        )
    return found


def omio_trip(origin: str, destination: str, day: str, *, currency: str | None = None) -> str | None:
    """Omio search results for one day, trains, buses and flights together (documented: OMIO_DOCS, read 2026-12-12, the
    link inside its tracked-link template, which opens without a partner ID). Cities by Omio's own names. Opened on
    2026-12-12 with an invented London → Paris search: "London > Paris | Omio", "Mon, Mar 15". Not opened on a phone."""
    start, end = ground_city(origin), ground_city(destination)
    if "omio" not in start or "omio" not in end:
        return None
    pairs = [("departurePosTerm", start["omio"]["name"]), ("arrivalPosTerm", end["omio"]["name"]),
             ("departureDate", date.fromisoformat(day).isoformat()), ("currency", currency)]
    return checked(f"{OMIO}?{query_string(pairs)}")


def flixbus_trip(origin: str, destination: str, day: str, *, adults: int = 1) -> str | None:
    """FlixBus search results for one day (common format, not documented by FlixBus). Opened on 2026-12-12 with invented
    searches: "Travel by bus from Zurich to Milan on Mon, 15 Mar", "2 Adults". Returns None when either known city has no
    FlixBus city ID (e.g. Galway). Not opened on a phone."""
    start, end = ground_city(origin), ground_city(destination)
    if "flixbus" not in start or "flixbus" not in end:
        return None
    pairs = [("departureCity", start["flixbus"]["id"]), ("arrivalCity", end["flixbus"]["id"]),
             ("rideDate", date.fromisoformat(day).strftime("%d.%m.%Y")), ("adult", adults)]
    return checked(f"{FLIXBUS}?{query_string(pairs)}")


def stay_dates(checkin: str, checkout: str) -> tuple[str, str]:
    first, last = date.fromisoformat(checkin), date.fromisoformat(checkout)
    if last <= first:
        raise ValueError(f"checkout {checkout} must be after checkin {checkin}")
    return first.isoformat(), last.isoformat()


def airbnb_stays(place: str, checkin: str, checkout: str, *, adults: int = 1) -> str:
    """Airbnb search results (common format, not documented by Airbnb). Opened on 2026-12-12 with invented stays: the
    listings were priced "for 2 nights" and "for 3 nights" as asked. Not opened on a phone."""
    if not place.strip():
        raise ValueError("A stay link needs a non-empty place")
    first, last = stay_dates(checkin, checkout)
    return checked(f"https://www.airbnb.com/s/{encoded(place)}/homes?{query_string([('checkin', first), ('checkout', last), ('adults', adults)])}")


def hostelworld_stays(place: str, checkin: str, checkout: str, *, adults: int = 1) -> str | None:
    """Hostelworld search results (common format, not documented by Hostelworld); it needs the city's ID (without it the
    page is a 404), so a place without one in ground_cities.yaml gets no link (None). Opened on 2026-12-12 with an
    invented stay: "15 Mar - 18 Mar • 2 Guests", "3 nights selected". Not opened on a phone."""
    city = ground_names().get(folded(place))
    if city is None or "hostelworld" not in ground_cities()[city]:
        return None
    first, last = stay_dates(checkin, checkout)
    pairs = [("type", "city"), ("id", ground_cities()[city]["hostelworld"]["id"]), ("from", first), ("to", last), ("guests", adults)]
    return checked(f"https://www.hostelworld.com/pwa/s?{query_string(pairs)}")


VIO_DOCS = "https://developers.vio.com/docs/White-Label/integration.html"


def vio_rooms(adults: int, rooms: int) -> str:
    """Vio's room layout: one number of adults per room, rooms separated by "|", the adults spread as evenly as they go
    (3 adults in 2 rooms: "2|1"). Documented on Vio's search form widget page."""
    if rooms > adults:
        raise ValueError(f"{rooms} rooms need at least {rooms} adults, got {adults}")
    return "|".join(str(adults // rooms + (1 if room < adults % rooms else 0)) for room in range(rooms))


def vio_stays(place: str, checkin: str, checkout: str, *, adults: int = 1, rooms: int = 1, currency: str | None = None) -> str | None:
    """Vio hotel search results (documented: VIO_DOCS, the DeepLinks section, read 2026-12-12; its example is a partner's
    own domain, and www.vio.com takes the same path). It needs Vio's place ID: a name or coordinates go back to the home
    page and an unknown ID gives an empty page, so a place without an ID in ground_cities.yaml gets no link (None). Opened
    on 2026-12-12 with invented stays: "Paris / Mar 15 / Mar 18 / 2 adults", "Vienna / Apr 10 / Apr 12 / 1 adult"; two
    rooms showed "3 guests", the split into rooms not seen on the page. Prices there are per night. Not opened on a phone."""
    city = ground_names().get(folded(place))
    if city is None or "vio" not in ground_cities()[city]:
        return None
    first, last = stay_dates(checkin, checkout)
    pairs = [("placeId", ground_cities()[city]["vio"]["id"]), ("checkIn", first), ("checkOut", last), ("rooms", vio_rooms(adults, rooms)),
             *([("curr", currency), ("forceCurrencyChange", 1)] if currency else [])]
    return checked(f"https://www.vio.com/Hotel/Search?{query_string(pairs)}")


DOCUMENTED = "documented"  # the vendor publishes this link format
OBSERVED = "observed"  # a format in common use that the vendor does not document; it may stop working without notice


OPENED = {"omio", "flixbus", "airbnb", "hostelworld", "vio"}  # opened with an invented search on 2026-12-12 (see each builder)
SOURCES = {"skyscanner": SKYSCANNER_DOCS, "omio": OMIO_DOCS, "vio": VIO_DOCS}
ASIDES = {"vio": ", per night unless \"Show total price\" is switched on"}  # what a host must know to read the page
KINDS = {"booking": "stay", "airbnb": "stay", "hostelworld": "stay", "vio": "stay", "omio": "ground", "flixbus": "ground"}


def search_links(*, legs: list[tuple[str, str, str]] | None = None, ground: list[tuple[str, str, str]] | None = None,
                 place: str | None = None, checkin: str | None = None, checkout: str | None = None, adults: int = 1,
                 rooms: int = 1, currency: str | None = None, partner: str | None = None,
                 gaps: list[dict] | None = None) -> list[dict]:
    """The fare search links for flights (`legs`, each (from, to, date)), buses and trains (`ground`, each (from, to,
    date), one search per leg) and a stay (`place`, `checkin`, `checkout`): one row per link with its site, what it
    fills in and whether its format is documented. Ground legs with a place not in ground_cities.yaml are recorded in
    `gaps` (when provided) instead of failing the whole call. No network call."""
    if currency is not None and not CURRENCY.fullmatch(currency):
        raise ValueError(f"currency is a three-letter ISO code such as SEK or EUR, got {currency!r}")
    rows = []

    def row(site, view, url, prefilled, form):
        source = SOURCES.get(site) if form == DOCUMENTED else None
        note = (f"Documented format ({source}, read 2026-12-12)" if source else "Common format, not documented by the site") + \
               ("; opened once with an invented search on 2026-12-12 and the page had it filled in" if site in OPENED else "") + \
               "; not opened on a phone; the price is on the page" + ASIDES.get(site, "") + "." + \
               (" " + fares.GROUND_FIRST["en"] if KINDS.get(site) == "ground" else "")
        rows.append({"site": site, "for": KINDS.get(site, "flight"), "view": view, "url": url,
                     "prefilled": prefilled, "format": form, "format_source": source, "note": note})

    if legs:
        days = [day_or_month(day) for _, _, day in legs]
        filled = ["route", "dates", "adults"] + (["currency"] if currency else [])
        plain = len(legs) == 1 or is_return(legs)
        if all(not MONTH.fullmatch(day) for day in days):
            row("skyscanner", "day" if plain else "multicity", skyscanner_flights(legs, adults=adults, currency=currency, partner=partner),
                filled, DOCUMENTED)
        if plain:
            row("skyscanner", "month", skyscanner_month(legs, adults=adults, currency=currency, partner=partner),
                ["route", "months"] + filled[2:], DOCUMENTED)
        elif any(MONTH.fullmatch(day) for day in days):
            raise ValueError("An open jaw needs a full date (YYYY-MM-DD) on every leg: Skyscanner has no month view for it")
        if all(not MONTH.fullmatch(day) for day in days):
            pieces = [(legs[0][0], legs[0][1], legs[0][2], legs[1][2] if len(legs) == 2 else None)] if plain else \
                     [(origin, destination, day, None) for origin, destination, day in legs]
            for origin, destination, outbound, back in pieces:
                row("google-flights", "day", google_flights(origin, destination, outbound, back=back, currency=currency),
                    ["route", "dates"] + (["currency"] if currency else []), OBSERVED)
    unlinked: list[dict] = []
    for origin, destination, day in ground or []:
        if MONTH.fullmatch(day):
            raise ValueError(f"A bus or train leg needs a full date (YYYY-MM-DD), got {day!r}")
        if not str(origin or "").strip() or not str(destination or "").strip():
            raise ValueError("A link needs a non-empty place")
        iso_day = date.fromisoformat(day).isoformat()
        start, end = ground_city_lookup(origin), ground_city_lookup(destination)
        missing = [name for name, found in ((origin, start), (destination, end)) if found is None]
        if missing:
            listed_missing = ", ".join(repr(name) for name in missing)
            unlinked.append({
                "from": origin, "to": destination, "date": iso_day, "by": "ground", "missing": missing,
                "note": (f"No Omio/FlixBus search ID for {listed_missing} in the service's table; "
                         "search the operator's site directly. " + fares.GROUND_FIRST["en"]),
            })
            continue
        omio_url = omio_trip(origin, destination, iso_day, currency=currency)
        if omio_url:
            row("omio", "day", omio_url, ["route", "date"] + (["currency"] if currency else []), DOCUMENTED)
        flix_url = flixbus_trip(origin, destination, iso_day, adults=adults)
        if flix_url:
            row("flixbus", "day", flix_url, ["route", "date", "adults"], OBSERVED)
        if not omio_url and not flix_url:
            unlinked.append({
                "from": origin, "to": destination, "date": iso_day, "by": "ground",
                "missing": [origin, destination],
                "note": "No Omio/FlixBus search ID covers both ends of this leg; search the operator's site directly. "
                        + fares.GROUND_FIRST["en"],
            })
    if gaps is not None:
        gaps.extend(unlinked)
    if place is not None or checkin is not None or checkout is not None:
        if not (place and checkin and checkout):
            raise ValueError("A stay link needs place, checkin and checkout")
        row("booking", "search", booking_stays(place, checkin, checkout, adults=adults, rooms=rooms, currency=currency),
            ["place", "dates", "adults", "rooms"] + (["currency"] if currency else []), OBSERVED)
        row("airbnb", "search", airbnb_stays(place, checkin, checkout, adults=adults), ["place", "dates", "adults"], OBSERVED)
        hostel = hostelworld_stays(place, checkin, checkout, adults=adults)
        if hostel:
            row("hostelworld", "search", hostel, ["place", "dates", "adults"], OBSERVED)
        hotels = vio_stays(place, checkin, checkout, adults=adults, rooms=rooms, currency=currency) if rooms <= adults else None
        if hotels:
            row("vio", "search", hotels, ["place", "dates", "adults", "rooms"] + (["currency"] if currency else []), DOCUMENTED)
    if not rows and not unlinked:
        raise ValueError("Give legs (flights or, with by=\"ground\", buses and trains) or place, checkin and checkout (a stay)")
    return rows
