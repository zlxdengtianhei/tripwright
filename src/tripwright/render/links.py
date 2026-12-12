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


def code(value: str) -> str:
    """An IATA airport or city code. A name that carries exactly one capital three-letter code ("Newark EWR") gives that
    code; the service maps no place name to a code, so a bare name, or a name with two codes, is refused."""
    if CODE.fullmatch(value.strip()):
        return value.strip().upper()
    written = sorted(set(WRITTEN_CODE.findall(value)))
    if len(written) == 1:
        return written[0]
    why = ("it holds more than one code; pass one code per leg" if written else
           "the service maps no place name to a code; pass the airport's code (LHR) or the city's (LON), or for a bus or "
           "train search give the leg by=\"ground\"")
    raise ValueError(f"A flight link needs an IATA airport or city code (e.g. LHR), got {value!r}: {why}")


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


@cache
def ground_cities() -> dict[str, dict]:
    return yaml.safe_load((files(__package__) / "ground_cities.yaml").read_text(encoding="utf-8"))["cities"]


@cache
def ground_names() -> dict[str, str]:
    return {folded(name): key for key, city in ground_cities().items() for name in (key, *city["names"])}


def ground_city(value: str) -> dict:
    """The city a ground leg names, from ground_cities.yaml; any other place is refused, with the cities it knows."""
    key = ground_names().get(folded(value or ""))
    if key is None:
        raise ValueError(f"No bus and train search city for {value!r}: the service has IDs only for "
                         f"{', '.join(sorted(ground_cities()))}; for another place search the operator's site directly")
    return dict(ground_cities()[key], key=key)


def omio_trip(origin: str, destination: str, day: str, *, currency: str | None = None) -> str:
    """Omio search results for one day, trains, buses and flights together (documented: OMIO_DOCS, read 2026-12-12, the
    link inside its tracked-link template, which opens without a partner ID). Cities by Omio's own names. Opened on
    2026-12-12 with an invented London → Paris search: "London > Paris | Omio", "Mon, Mar 15". Not opened on a phone."""
    pairs = [("departurePosTerm", ground_city(origin)["omio"]["name"]), ("arrivalPosTerm", ground_city(destination)["omio"]["name"]),
             ("departureDate", date.fromisoformat(day).isoformat()), ("currency", currency)]
    return checked(f"{OMIO}?{query_string(pairs)}")


def flixbus_trip(origin: str, destination: str, day: str, *, adults: int = 1) -> str:
    """FlixBus search results for one day (common format, not documented by FlixBus). Opened on 2026-12-12 with invented
    searches: "Travel by bus from Zurich to Milan on Mon, 15 Mar", "2 Adults". Not opened on a phone."""
    pairs = [("departureCity", ground_city(origin)["flixbus"]["id"]), ("arrivalCity", ground_city(destination)["flixbus"]["id"]),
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
                 rooms: int = 1, currency: str | None = None, partner: str | None = None) -> list[dict]:
    """The fare search links for flights (`legs`, each (from, to, date)), buses and trains (`ground`, each (from, to,
    date), one search per leg) and a stay (`place`, `checkin`, `checkout`): one row per link with its site, what it
    fills in and whether its format is documented. No network call."""
    if currency is not None and not CURRENCY.fullmatch(currency):
        raise ValueError(f"currency is a three-letter ISO code such as SEK or EUR, got {currency!r}")
    rows = []

    def row(site, view, url, prefilled, form):
        source = SOURCES.get(site) if form == DOCUMENTED else None
        note = (f"Documented format ({source}, read 2026-12-12)" if source else "Common format, not documented by the site") + \
               ("; opened once with an invented search on 2026-12-12 and the page had it filled in" if site in OPENED else "") + \
               "; not opened on a phone; the price is on the page" + ASIDES.get(site, "") + "."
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
    for origin, destination, day in ground or []:
        if MONTH.fullmatch(day):
            raise ValueError(f"A bus or train leg needs a full date (YYYY-MM-DD), got {day!r}")
        row("omio", "day", omio_trip(origin, destination, day, currency=currency), ["route", "date"] + (["currency"] if currency else []),
            DOCUMENTED)
        row("flixbus", "day", flixbus_trip(origin, destination, day, adults=adults), ["route", "date", "adults"], OBSERVED)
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
    if not rows:
        raise ValueError("Give legs (flights or, with by=\"ground\", buses and trains) or place, checkin and checkout (a stay)")
    return rows
