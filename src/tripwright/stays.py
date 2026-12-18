"""The nights a trip spends on the way, read from dated legs (2026-12-13).

Replays of a question where the user stays an extra day on the way home and never says "hotel" (nine cells, three
builds): hosts priced that night in 1 of 9. A word match cannot tell such a message from a day trip, and a room step
the price block always carries did not move it. What can tell is the itinerary: a leg that arrives somewhere on one day
and the next leg that leaves the same place on a later day put a night there.

Where the service sees dated legs before a host answers: the stored plan's travel blocks (at `turn`), the legs a host
sends to `query(kind="links")`, and the leg each recorded fare's claim names ("VIE→CDG 2027-06-18 …"). In 24 replayed
overnight questions (second round) no host stored a plan, every host recorded its flight fares and sent only the
ground leg to links, so neither alone showed the night; the session's legs together do. A recorded fare's answer
tells a night until a room price for it is recorded; links tells the nights its legs make or that were not told yet.
The links legs are kept in the service's memory per trip for 12 hours, like a fare, and never stored; separate trip
folders isolate trips completely (even for overlapping dates), while without a trip folder legs within 14 days can
still connect across inquiries.

Only dates and places: no clock times (a links leg has none), no model (principle 8). So a night here is a night the
dates put somewhere; whether the user sleeps there (an arrival after midnight, a night on a bus or at an airport needs no
room) is the host's call, and the step says so, unless the host declared it: a links leg's `arrive`, a later day
than its date (a night bus or train, a red-eye flight), makes the nights up to then ones planned on board: no room
once the host has checked the ride's times, else arriving the day before and staying the night is another way, priced
as usual (2026-12-15: hosts that had not checked the night train skipped the room all the same); a next leg that
leaves before that day is said to clash. A stay of more than MAX_NIGHTS nights
is a trip's destination, not a
stop on the way: whether the user needs a room there is a question of its own, and pricing one in every flight answer
would be noise. A night at the trip's start (the earliest leg's origin), or one the plan already gives a base or a stay
booking, gets nothing.
"""
from __future__ import annotations

import re
from datetime import date as Date, timedelta
from functools import cache

MAX_NIGHTS = 2
TRIP_GAP_DAYS = 14
STAY_KINDS = {"stay", "hotel", "hostel", "lodging", "accommodation", "room", "apartment", "airbnb", "住宿", "酒店", "民宿", "青旅",
              "旅馆"}


def resolved(text: str) -> str | None:
    """The flight code a place name gives, or the code its first or last words give: a station ("Paris Gare de Lyon",
    "Wien Hbf") or a name with a word before it ("One-way London Heathrow") is the town it names."""
    from tripwright.render import links

    def named(name: str) -> str | None:
        """A part of a name counts only when the table knows it as one place, never as a bare code ("One", "Hbf")."""
        found = links.flight_place(name)
        return found if found is not None and not isinstance(found, links.Unsure) else None

    try:
        return links.code(text)
    except ValueError:
        pass
    words = text.split()
    # the first words, longest first (a station: "Paris Gare de Lyon" is Paris, not Lyon), then the last words
    # ("One-way London Heathrow")
    for part in [words[:size] for size in range(len(words) - 1, 0, -1)] + \
            [words[-size:] for size in range(len(words) - 1, 0, -1)]:
        found = named(" ".join(part))
        if found:
            return found
    return None


class _UnmatchedEnd(str):
    """A leg endpoint that failed exact place lookup; stays matches it only by exact folded name, never by
    word-prefix guessing (preventing e.g. 'Frankfurt (Oder)' or 'San Sebastián de los Reyes' from collapsing into
    FRA or EAS)."""


def unmatched_end(value: str) -> str:
    return _UnmatchedEnd(str(value or "").strip())


def ground_leg_end(value: str) -> str:
    """Wrap a ground-leg endpoint in `_UnmatchedEnd` when neither `ground_cities.yaml` (cities or sourced stations)
    nor exact `flight_places.tsv` knows it, so `stays.keys` never guesses another city from its first words."""
    from tripwright.render import links

    text = str(value or "").strip()
    if not text:
        return text
    if links.ground_city_lookup(text) is not None:
        return text
    fp = links.flight_place(text)
    if fp is not None and not isinstance(fp, links.Unsure):
        return text
    return _UnmatchedEnd(text)


def keys(name, by: str | None = None) -> frozenset[str]:
    """What a place name is known as: its folded name, its bus and train city, its flight code and that airport's
    city ("BVA" and "Paris" are one place for a night: BVA is a Paris airport). On a leg by air a town's name is its
    airport, so flying from "Beauvais" is flying from Paris. On a leg by ground it is the town itself and stops at its
    own code: the table gives some towns' airports to a bigger city an hour away, and a bus to such a town does not stay
    in that city. A leg of unknown mode reads a bus and train city's name as the town."""
    from tripwright.render import links

    text = str(name or "").strip()
    if not text:
        return frozenset()
    f = links.folded(text)
    found = {"name:" + f}
    if isinstance(name, _UnmatchedEnd):
        return frozenset(found)
    ground = links.ground_names().get(f)
    station_city = None if ground else links.ground_station_names().get(f)
    if ground:
        found.add("ground:" + ground)
    elif station_city:
        found.add("ground:" + station_city)
        city_entry = links.ground_cities().get(station_city)
        if city_entry:
            places = links.flight_places()["places"]
            canonical = links._ground_canonical(city_entry)
            if ("city", canonical) in places:
                found.add("code:" + canonical)
            else:
                cc = city_entry.get("country")
                city_fp = links.placed(city_entry["names"][0], cc) if cc else links.flight_place(city_entry["names"][0])
                if city_fp and not isinstance(city_fp, links.Unsure) and ("airport", city_fp) in places:
                    if not cc or places[("airport", city_fp)][0] == cc:
                        found.add("code:" + city_fp)
        return frozenset(found)
    code = resolved(text)
    if code:
        places = links.flight_places()["places"]
        found.add("code:" + code)
        town = by == "ground" or (by is None and bool(ground or station_city))
        if ("airport", code) in places and not town:
            found.add("code:" + places[("airport", code)][2])
    return frozenset(found)


# A recorded fare's claim, as hosts write it (2026-12-13 replays, 85 a build): "VIE→CDG 2027-06-18 06:15 …",
# "Austrian OS417 LHR→VIE, 14 Jun 2027", "CDG→LGW / STN→VIE 8 Jun 2027 18:40", "JFK→LHR 06/22 20:05",
# "One-way London Heathrow to Paris, 14 Jun 2027" (the shapes of the replays' claims; places and dates invented). The leg is the first code (or name) to the last, on the first date.
CODE_CHAIN = re.compile(r"(?<![A-Za-z])[A-Z]{3}(?:\s*(?:→|->|⇒|➝|⟶|/|,\s*(?=[A-Z]{3}\s*(?:→|->)))\s*[A-Z]{3}(?![A-Za-z]))+")
CODE = re.compile(r"(?<![A-Za-z])[A-Z]{3}(?![A-Za-z])")
NAME = r"[A-ZÀ-Þ][\w'’.-]*(?:\s+[A-ZÀ-Þ][\w'’.-]*){0,3}"
NAME_LEG = re.compile(rf"({NAME})\s*(?:→|->|⇒|\bto\b)\s*({NAME})")
MONTHS = {name: number for number, names in enumerate(
    (("jan", "january"), ("feb", "february"), ("mar", "march"), ("apr", "april"), ("may",), ("jun", "june"),
     ("jul", "july"), ("aug", "august"), ("sep", "sept", "september"), ("oct", "october"), ("nov", "november"),
     ("dec", "december")), 1) for name in names}
MONTH = r"(jan(?:uary)?|feb(?:ruary)?|mar(?:ch)?|apr(?:il)?|may|june?|july?|aug(?:ust)?|sept?(?:ember)?|oct(?:ober)?|nov(?:ember)?|dec(?:ember)?)"
DATES = (
    ("ymd", re.compile(r"(?<!\d)(\d{4})-(\d{1,2})-(\d{1,2})(?!\d)")),
    ("cn", re.compile(r"(?:(\d{4})\s*年\s*)?(\d{1,2})\s*月\s*(\d{1,2})\s*[日号]")),
    ("dmy", re.compile(rf"(?<![\d:])(\d{{1,2}})(?:st|nd|rd|th)?\s+{MONTH}\.?,?(?:\s+(\d{{4}}))?(?![a-z])", re.IGNORECASE)),
    ("mdy", re.compile(rf"(?<![a-z]){MONTH}\.?\s+(\d{{1,2}})(?:st|nd|rd|th)?(?!\d|:)(?:,?\s+(\d{{4}}))?", re.IGNORECASE)),
    ("slash", re.compile(r"(?<![\d/:])(\d{1,2})/(\d{1,2})(?:/(\d{2,4}))?(?![\d/:])")),
)


def first_date(text: str, today: Date) -> Date | None:
    """The first date written in a claim; a date without a year is the next one on or after a month before today."""
    found = []
    for kind, pattern in DATES:
        for match in pattern.finditer(text):
            groups = match.groups()
            if kind == "ymd":
                year, month, number = groups
            elif kind == "cn":
                year, month, number = groups
            elif kind == "dmy":
                number, month, year = groups[0], MONTHS[groups[1].casefold()], groups[2]
            elif kind == "mdy":
                month, number, year = MONTHS[groups[0].casefold()], groups[1], groups[2]
            else:
                first, second, year = (int(groups[0]), int(groups[1]), groups[2])
                if first > 12 >= second:
                    number, month = first, second
                elif second > 12 >= first:
                    month, number = first, second
                else:
                    continue  # 05/03: March or May, not read
                year = (2000 + int(year) if year and len(year) == 2 else year)
            try:
                when = Date(int(year) if year else today.year, int(month), int(number))
            except ValueError:
                continue
            if not year and (today - when).days > 31:
                when = when.replace(year=when.year + 1)
            found.append((match.start(), when))
    return min(found)[1] if found else None


ROOM = re.compile(r"hotel|hostel|motel|\broom|check-?in|per night|/\s*night|apartment|guest ?house|\bb&b\b|\binn\b|"
                  r"酒店|宾馆|賓館|旅馆|旅館|民宿|青旅|住宿|入住|每晚|一晚|房", re.IGNORECASE)


def room_day(claim, today: Date) -> str | None:
    """The check-in day a room fare's claim gives ("Hotel Example, Paris, check-in 2027-06-17, …"): a claim that
    names a room and a date and no route (claim_leg), else None."""
    text = str(claim or "")
    if not ROOM.search(text) or claim_leg(text, today):
        return None
    found = first_date(text, today)
    return found.isoformat() if found else None


RETURN = re.compile(r"\breturn(?:ing)?\b|\binbound\b|\s\+\s|返程|回程", re.IGNORECASE)


def _structured_leg_end(value: str) -> str:
    """Resolve a structured fare `from`/`to` value for overnight leg matching.
    Ground-city names whose code is only an airport of a nearby bigger city keep their town name so `stays.keys` does
    not collapse a bus town into that bigger city; every other validated place uses `links.fare_place` (e.g. 'BER',
    'KGS', 'YXU', 'FLO', 'AMS', 'Basel', 'Galway') so stations, 3-letter city names and country-qualified
    secondary cities never collide. Unmatched ends are wrapped in `_UnmatchedEnd` so `stays.keys` never guesses
    another city by word prefix."""
    from tripwright.render import links

    text = str(value or "").strip()
    try:
        resolved_code = links.fare_place(text, field="from")
    except ValueError:
        return _UnmatchedEnd(text)
    places = links.flight_places()["places"]
    f = links.folded(text)
    if ((links.ground_names().get(f) or links.ground_station_names().get(f))
            and ("airport", resolved_code) in places
            and ("city", resolved_code) not in places):
        return text
    return resolved_code


def claim_leg(claim, today: Date, *, date: str | None = None,
              origin: str | None = None, destination: str | None = None) -> tuple | None:
    """The leg a fare describes, (from, to, YYYY-MM-DD, mode), or None when it names no route or no date. When
    structured `origin` and `destination` are given (from `web_evidence`'s `from`/`to`), use them directly instead of
    parsing routes from `claim`; when structured `date` is also given, `claim` is not read at all. Without structured
    `origin`/`destination`, fall back to `claim`: codes first ("CDG→LGW / STN→VIE": CDG to VIE), else two names around
    an arrow or "to", taking the way out only for a round trip."""
    if origin and destination:
        when = day(date) if date else first_date(RETURN.split(str(claim or ""), maxsplit=1)[0], today)
        if when is None:
            return None
        start, end = _structured_leg_end(origin), _structured_leg_end(destination)
        if start.casefold() == end.casefold():
            return None
        from tripwright.render import links
        try:
            if links.fare_place(origin, field="from") == links.fare_place(destination, field="to"):
                return None
        except ValueError:
            pass
        return start, end, when.isoformat(), None
    text = RETURN.split(str(claim or ""), maxsplit=1)[0]
    when = day(date) if date else first_date(text, today)
    if when is None:
        return None
    plain = re.sub(r"\([^()]*\)", " ", text)  # "KEF(FI)", "(Icelandair FI451)": what is in brackets is no stop
    chains = CODE_CHAIN.findall(plain)
    if chains:
        codes = [code for chain in chains for code in CODE.findall(chain)]
        if codes[0] != codes[-1]:
            return codes[0], codes[-1], when.isoformat(), "air"
    named = NAME_LEG.search(plain)
    if named and resolved(named[1]) and resolved(named[2]):
        return named[1], named[2], when.isoformat(), None
    return None


def shown(name: str, by: str | None = None) -> str:
    """The name a night's place is given in the step and the stay links: the city a code, an airport, or a sourced
    rail/bus station belongs to ("BVA" is Paris, "Wien Hbf" is Vienna, "Basel SBB" is Basel); on a leg by ground a town
    keeps its own name."""
    from tripwright.render import links

    if isinstance(name, _UnmatchedEnd):
        return str(name)
    places = links.flight_places()
    station_city = links.ground_station_names().get(links.folded(name))
    if station_city:
        city = links.ground_cities()[station_city]
        canonical = links._ground_canonical(city)
        if ("city", canonical) in places["places"]:
            spellings = places["spellings"].get(("city", canonical))
            return spellings[0] if spellings else city["names"][0]
        return city["names"][0]
    code = resolved(name)
    if not code or ("city", code) not in places["places"] and ("airport", code) not in places["places"]:
        return name
    town = by == "ground" or (by is None and links.ground_names().get(links.folded(name)))
    if ("city", code) not in places["places"]:  # an airport alone (BVA): its city, unless a bus or train went there
        if town:
            return name
        code = places["places"][("airport", code)][2]
    spellings = places["spellings"].get(("city", code))
    return spellings[0] if spellings else name


def night_key(night: dict) -> tuple[str, str]:
    """One night, however its place is written ("Vienna", "VIE", "Wien" are one key)."""
    return night["checkin"], resolved(night["place"]) or night["place"].casefold()


def _place_tokens(name: str, by: str | None = None) -> frozenset[str]:
    """Place identifiers (city/airport codes, ground city key, folded canonical city name) used to match a structured
    room fare's `place` against a night without guessing from free-form claim text."""
    from tripwright.render import links

    text = str(name or "").strip()
    if not text:
        return frozenset()
    if isinstance(name, _UnmatchedEnd):
        return frozenset({"name:" + links.folded(text)})
    # A homonym may have a dominant bare reading even when the parenthesized code
    # identifies a smaller city. Only accept codes belonging to the named place.
    paren = re.fullmatch(r"([^()]+?)\s*\(\s*([A-Z]{3})\s*\)", text)
    if paren:
        if any(links.related(code, paren[2]) for _, code in links._name_hits(paren[1])):
            return _place_tokens(paren[2], by)
        return frozenset({"name:" + links.folded(text)})
    try:
        code = links.fare_place(text)
    except ValueError:
        if "(" in text:
            return frozenset({"name:" + links.folded(text)})
        return keys(text, by)
    tokens = {"name:" + links.folded(text)}
    ground = links.ground_names().get(links.folded(text))
    if ground:
        tokens.add("ground:" + ground)
    places = links.flight_places()["places"]
    spellings = links.flight_places()["spellings"]
    if ("city", code) in places:
        tokens.add("code:" + code)
        primary = spellings.get(("city", code), [None])[0]
        if primary:
            tokens.add("city_name:" + links.folded(primary))
    elif ("airport", code) in places:
        tokens.add("code:" + code)
        city = places[("airport", code)][2]
        town = by == "ground" or (by is None and ground)
        if not town:
            tokens.add("code:" + city)
            primary = spellings.get(("city", city), [None])[0]
            if primary:
                tokens.add("city_name:" + links.folded(primary))
    else:
        ground_code = links.ground_names().get(links.folded(code))
        if ground_code:
            tokens.add("ground:" + ground_code)
    return frozenset(tokens)


def _night_tokens(night: dict) -> frozenset[str]:
    """Explicit leg codes outrank qualified endpoints, which outrank the display name."""
    from tripwright.render import links

    leg_parts = []
    for field, index in (("arrive", 1), ("leave", 0)):
        leg_text = str(night.get(field) or "")
        if " → " in leg_text:
            part = re.sub(r"\s+\d{4}-\d\d-\d\d$", "", leg_text).split(" → ", 1)[index].strip()
            if part:
                leg_parts.append(part)
    # Explicit 3-letter uppercase IATA code on the leg (e.g. "VIE → BLA", "VIE → FLR", "VIE → CDG") is unambiguous.
    code_tokens: set[str] = set()
    for part in leg_parts:
        if re.fullmatch(r"[A-Z]{3}", part):
            code_tokens.update(_place_tokens(part))
    if any(token.startswith("code:") for token in code_tokens):
        return frozenset(code_tokens)
    qualified_tokens: set[str] = set()
    for part in leg_parts:
        qualifier = links.QUALIFIED.match(part)
        if qualifier:
            country = qualifier["country"].upper()
            match = links.placed(qualifier["name"], country)
            if not match or isinstance(match, links.Unsure):
                ground = links.ground_city_lookup(part)
                if not ground or ground["country"] != country:
                    continue
                qualified_tokens.add("ground:" + ground["key"])
                continue
        elif not re.search(r"\(\s*[A-Z]{3}\s*\)$", part):
            continue
        resolved = _place_tokens(part)
        if any(token.startswith(("code:", "ground:")) for token in resolved):
            qualified_tokens.update(resolved)
    if qualified_tokens:
        return frozenset(qualified_tokens)
    tokens = set(_place_tokens(night["place"]))
    if not any(token.startswith("code:") for token in tokens):
        for part in leg_parts:
            tokens.update(_place_tokens(part))
    return frozenset(tokens)


def same_place(night: dict, place: str) -> bool:
    """Whether a structured room fare's `place` refers to the same city as `night`."""
    from tripwright.render import links

    left = _night_tokens(night)
    right = _place_tokens(place)
    left_codes = {token for token in left if token.startswith("code:")}
    right_codes = {token for token in right if token.startswith("code:")}
    if left_codes and right_codes:
        return bool(left_codes & right_codes)
    left_ground = {token for token in left if token.startswith("ground:")}
    right_ground = {token for token in right if token.startswith("ground:")}
    if left_ground and right_ground:
        return bool(left_ground & right_ground)
    left_names = {token.removeprefix("name:") for token in left if token.startswith("name:")}
    right_city_names = {token.removeprefix("city_name:") for token in right if token.startswith("city_name:")}
    if left_names & right_city_names:
        return True
    return links.folded(night["place"]) == links.folded(place)


def unpriced(found: list[dict], priced: list[tuple[str, str | None]]) -> list[dict]:
    """The nights in `found` not yet covered by a recorded room fare. Each entry in `priced` is `(checkin, place)`:
    when `place` is set, only that city on that check-in date is cleared; when `place` is None, any night on that
    check-in date is cleared (the fallback when the host did not pass `place`)."""
    return [
        night for night in found
        if not any(
            fare_day == night["checkin"] and (fare_place is None or same_place(night, fare_place))
            for fare_day, fare_place in priced
        )
    ]


def day(value) -> Date | None:
    try:
        return Date.fromisoformat(str(value))
    except ValueError:
        return None  # YYYY-MM, a month of prices: no night to read


def _leg_span(leg: tuple) -> tuple[Date, Date] | None:
    start = day(leg[2]) if len(leg) > 2 else None
    if start is None:
        return None
    end = day(leg[4]) if len(leg) > 4 and leg[4] else start
    return (start, end if end and end >= start else start)


def _plan_span(plan: dict | None) -> tuple[Date, Date] | None:
    if not isinstance(plan, dict):
        return None
    start = day(plan.get("start"))
    end = day(plan.get("end")) or start
    if start and end and end >= start:
        return start, end
    dates = [d for entry in plan.get("days") or [] if isinstance(entry, dict) and (d := day(entry.get("date")))]
    return (min(dates), max(dates)) if dates else None


def _within_gap(first: tuple[Date, Date], second: tuple[Date, Date], gap_days: int) -> bool:
    return first[0] <= second[1] + timedelta(days=gap_days) and second[0] <= first[1] + timedelta(days=gap_days)


def relevant_legs(legs: list[tuple], anchor_dates: list[Date], *, plan: dict | None = None,
                  gap_days: int = TRIP_GAP_DAYS) -> list[tuple]:
    """Filter session legs to those belonging to the current trip's date window.

    When `plan` has a date span and every date in `anchor_dates` falls inside `[start - MAX_NIGHTS, end + MAX_NIGHTS]`
    (keeping room for an extra stopover day on either end), keep only legs overlapping that window. Otherwise, when
    `anchor_dates` is non-empty, keep legs in the date-connected component(s) reachable from `anchor_dates` with
    step <= `gap_days` (bridging across `plan`'s span when present). Undated legs are dropped only when a window is
    known; without any anchor date or plan span, return `legs` unchanged."""
    if not legs:
        return []
    anchors = [d for d in anchor_dates if isinstance(d, Date)]
    span = _plan_span(plan)
    if span is not None:
        plan_window = (span[0] - timedelta(days=MAX_NIGHTS), span[1] + timedelta(days=MAX_NIGHTS))
        if not anchors or all(plan_window[0] <= d <= plan_window[1] for d in anchors):
            return [leg for leg in legs if (ls := _leg_span(leg)) is not None and _within_gap(ls, plan_window, 0)]
    if not anchors:
        return list(legs)
    intervals: list[tuple[Date, Date]] = [(d, d) for d in anchors]
    leg_spans = [(leg, _leg_span(leg)) for leg in legs]
    pool = [ls for _, ls in leg_spans if ls is not None]
    if span is not None:
        pool.append(span)
    # Fixed-point expansion over date intervals within `gap_days` (at most a few dozen legs per session).
    changed = True
    while changed:
        changed = False
        next_pool = []
        for item in pool:
            if any(_within_gap(item, kept, gap_days) for kept in intervals):
                intervals.append(item)
                changed = True
            else:
                next_pool.append(item)
        pool = next_pool
    return [leg for leg, ls in leg_spans if ls is not None and any(_within_gap(ls, kept, gap_days) for kept in intervals)]


def nights(legs: list[tuple], *, booked: set[str] | None = None) -> list[dict]:
    """The nights on the way: for each leg (from, to, YYYY-MM-DD, and "air" or "ground" when known) the first leg
    that leaves the place it reaches, on the same day or later; a later day puts the nights between there. Legs may
    come in any order and hold alternatives (two buses on two days): each arrival is read on its own, and one place and
    check-in is given once. A leg within one place (Newark to JFK, both New York) neither arrives nor leaves: a
    same-day change of airport does not take the night away. `booked` holds the check-in dates the plan already
    sleeps somewhere. A leg's fifth item is the day it arrives, as the host declared it (`arrive` on a links leg); a
    later day than its date is a ride (`ride_nights`)."""
    dated = []
    for leg in legs:
        when = day(leg[2])
        if when is None:
            continue
        by = mode(leg)
        start, there = keys(leg[0], by), keys(leg[1], by)
        if start & there:
            continue
        dated.append((leg[0], leg[1], when, start, there, by, day(leg[4]) if len(leg) > 4 and leg[4] else None))
    if not dated:
        return []
    # on the first day a declared ride's origin is where the trip starts: a leg leaving its destination that day clashes
    home = min(dated, key=lambda leg: (leg[2], not ride(leg)))[3]
    found, seen = [], set()
    # a declared ride first, so its nights on board hold their place and day whatever order the legs came in (a leg
    # sent before without arrive, or spelt another way, reads as arriving that day)
    for origin, destination, arrived, start, there, by, reached in sorted(dated, key=lambda leg: not ride(leg)):
        if not there or there & home:
            continue
        onward = sorted((leg for leg in dated if leg[3] & there and not leg[4] & there and leg[2] >= arrived),
                        key=lambda leg: leg[2])
        if ride((origin, destination, arrived, start, there, by, reached)):
            for each in ride_nights(origin, destination, arrived, reached, by, onward, booked or set()):
                if night_key(each) not in seen:
                    seen.add(night_key(each))
                    found.append(each)
            continue
        if not onward or onward[0][2] == arrived:
            continue
        leaves = onward[0]
        count = (leaves[2] - arrived).days
        if count > MAX_NIGHTS or arrived.isoformat() in (booked or set()):
            continue
        night = dict(place=shown(destination, by), checkin=arrived.isoformat(), checkout=leaves[2].isoformat(), nights=count,
                     arrive=f"{origin} → {destination} {arrived.isoformat()}",
                     leave=f"{leaves[0]} → {leaves[1]} {leaves[2].isoformat()}")
        key = night_key(night)  # CDG, ORY and Paris are one place: one night (2026-12-13 review)
        if key in seen:
            continue
        seen.add(key)
        found.append(night)
    return sorted(found, key=lambda night: night["checkin"])


def same_leg(one: tuple, other: tuple) -> bool:
    """Two legs (from, to, date, by, ...) that are one leg however its places are written ("Wien Hbf" and "Vienna")."""
    by = mode(one)
    return (one[2] == other[2] and by == mode(other) and bool(keys(one[0], by) & keys(other[0], by))
            and bool(keys(one[1], by) & keys(other[1], by)))


def ride(leg: tuple) -> bool:
    """A read leg (`nights`) the host declared to arrive on a later day than it leaves."""
    return bool(leg[6] and leg[6] > leg[2])


def ride_nights(origin: str, destination: str, left: Date, reached: Date, by: str | None, onward: list[tuple],
                booked: set[str]) -> list[dict]:
    """A declared ride's nights, given the legs that leave its place on or after the day it leaves (2026-12-15
    review). The nights up to the day it arrives are on board, whatever comes after (a room there is only the other
    way, so no cap and no `booked`). A next leg that leaves before that day, the day the ride leaves included, is a
    clash: said, not guessed away, every such leg (`clash`, each said once: `to_say`). From the day it arrives to the
    first leg that leaves on or after it is a room, read as any night is, from that day: at most MAX_NIGHTS, none on a
    date the plan already sleeps somewhere. No leg leaving (the host sent the night ride alone, or as the last leg): the
    nights on board all the same, with no leg to leave by (2026-12-15: 10 of 12 hosts that marked the night train sent
    it alone). Whether a night on board needs a room after all (the ride not checked) is the host's call, which the
    step names."""
    early = [leg for leg in onward if leg[2] < reached]
    later = [leg for leg in onward if leg[2] >= reached]
    place = shown(destination, by)
    came = f"{origin} → {destination} {left.isoformat()}"
    board = dict(place=place, checkin=left.isoformat(), checkout=reached.isoformat(), nights=(reached - left).days,
                 arrive=came, **({"leave": f"{later[0][0]} → {later[0][1]} {later[0][2].isoformat()}"} if later else {}),
                 on_board=dict(origin=origin, destination=destination, date=left.isoformat(), arrive=reached.isoformat(),
                               by=by),
                 **({"clash": [f"{leg[0]} → {leg[1]} {leg[2].isoformat()}" for leg in early]} if early else {}))
    made = [board]
    if later and later[0][2] > reached:
        leaves = later[0]
        count = (leaves[2] - reached).days
        if count <= MAX_NIGHTS and reached.isoformat() not in booked:
            made.append(dict(place=place, checkin=reached.isoformat(), checkout=leaves[2].isoformat(), nights=count,
                             arrive=came, leave=f"{leaves[0]} → {leaves[1]} {leaves[2].isoformat()}",
                             reached=reached.isoformat()))
    return made


def clash_key(night: dict, leg: str) -> tuple:
    """What a session remembers of one told clash: the night and the leg that leaves before the ride arrives."""
    return night_key(night) + ("clash", leg)


def said_keys(night: dict) -> list[tuple]:
    """What a session remembers as told when a night is said: the night, and each clash it says."""
    return [night_key(night)] + [clash_key(night, leg) for leg in night.get("clash") or ()]


def to_say(night: dict, told: set, mine: set | frozenset = frozenset()) -> dict | None:
    """A night as it is said now, or None. A clash is said with the legs not told yet or sent in this call: a leg
    stays in the session for 12 hours, so one told clash said again would repeat after the dates are put right, and a
    new clash must not hide behind an old one (2026-12-15 review). Without such a leg, the night as any other: when
    this call's legs make it, or it was not told yet."""
    clash = [leg for leg in night.get("clash") or () if leg in mine or clash_key(night, leg) not in told]
    if clash:
        return dict(night, clash=clash)
    plain = {key: value for key, value in night.items() if key != "clash"}
    if night["arrive"] in mine or plain.get("leave") in mine or night_key(plain) not in told:
        return plain
    return None


GROUND_MODES = {"ground", "bus", "coach", "train", "rail", "railway", "ferry", "boat", "car", "drive", "taxi", "walk",
                "transit"}
AIR_MODES = {"air", "flight", "fly", "plane"}


def mode(leg: tuple) -> str | None:
    """A leg's "air" or "ground", from its fourth item (a links leg's `by`, a plan block's `mode`); None if unknown."""
    said = str(leg[3]).strip().casefold() if len(leg) > 3 and leg[3] else ""
    return "air" if said in AIR_MODES else "ground" if said in GROUND_MODES else None


def plan_legs(plan: dict | None) -> tuple[list[tuple], set[str]]:
    """The stored plan's travel blocks as legs (from, to, the day's date), place IDs read as their names, and the
    dates whose night the plan already places (a day `base`, a stay booking that is not cancelled)."""
    plan = plan or {}
    names = {place["id"]: place.get("name") or place.get("name_local") or place["id"] for place in plan.get("places") or []}
    legs, booked = [], set()
    for entry in plan.get("days") or []:
        when = str(entry.get("date"))
        if entry.get("base"):
            booked.add(when)
        for option in entry.get("plans") or []:
            for track in option.get("tracks") or []:
                for block in track.get("blocks") or []:
                    end = block.get("destination") or block.get("place")
                    if block.get("kind") == "travel" and block.get("origin") and end:
                        legs.append((names.get(block["origin"], block["origin"]), names.get(end, end), when,
                                     block.get("mode")))
    for booking in plan.get("bookings") or []:
        if str(booking.get("kind", "")).casefold() in STAY_KINDS and booking.get("status") != "cancelled":
            booked.add(str(booking.get("date")))
    return legs, booked


@cache
def city_points() -> dict[str, tuple[float, float]]:
    """render/city_coords.tsv (OpenTravelData, generated by scripts/build_city_coords.py): a city code's centre."""
    from importlib.resources import files

    points = {}
    for line in (files("tripwright.render") / "city_coords.tsv").read_text(encoding="utf-8").splitlines():
        if line and not line.startswith("#"):
            code, lat, lon = line.split("\t")
            points[code] = (float(lat), float(lon))
    return points


def point(place: str) -> tuple[float, float] | None:
    """Where a night's place is: its city's centre, an airport's city's ("BVA" is Paris), or None.
    Sourced rail/bus stations in ground_cities.yaml resolve through their city so coordinates are looked up by city."""
    from tripwright.render import links

    places = links.flight_places()["places"]
    station_city = links.ground_station_names().get(links.folded(place))
    if station_city:
        city = links.ground_cities()[station_city]
        canonical = links._ground_canonical(city)
        if ("city", canonical) in places:
            return city_points().get(canonical)
        place = city["names"][0]
    code = resolved(place)
    if code and ("city", code) not in places and ("airport", code) in places:
        code = places[("airport", code)][2]
    return city_points().get(code) if code else None


def trivago(night: dict, adults: int = 1, language: str = "zh") -> dict:
    """The connected trivago tool's call for one night, ready to send: the city's centre from city_coords.tsv (trivago's
    own description asks the caller for the coordinates); a place the table does not know leaves them to the host."""
    found = point(night["place"])
    if found:
        north, east = found
    else:
        north = f"<{night['place']} 市中心的纬度>" if language != "en" else f"<latitude of central {night['place']}>"
        east = f"<{night['place']} 市中心的经度>" if language != "en" else f"<longitude of central {night['place']}>"
    return dict(tool="trivago-accommodation-radius-search", arguments=dict(
        latitude=north, longitude=east, arrival=night["checkin"], departure=night["checkout"], adults=adults, rooms=1))


def claim(night: dict, adults: int = 1, language: str = "zh") -> str:
    if language == "en":
        return (f"<which property>, {night['place']}, check-in {night['checkin']}, check-out {night['checkout']}, "
                f"{adults} adult{'s' if adults > 1 else ''}, <per night or for the stay>")
    return f"<哪家>，{night['place']}，{night['checkin']} 入住、{night['checkout']} 退房，{adults} 人，<每晚价还是总价>"


def listing(night: dict, language: str) -> str:
    """One night as the step lists it. A night on board says so, one or two nights; a room after a night ride is
    checked into on the day the ride arrives; a ride that arrives after the next leg leaves says the dates clash."""
    ride = night.get("on_board")
    if ride:
        first = day(night["checkin"])
        dates = [(first + timedelta(days=step)).isoformat() for step in range(night["nights"])]
        leg = f"{ride['origin']} → {ride['destination']}"
        if language == "en":
            nights = f"the night of {dates[0]}" if len(dates) == 1 else f"the nights of {', '.join(dates[:-1])} and {dates[-1]}"
            said = f"{night['place']}, {nights} planned on board ({leg}, leaves {ride['date']}, arrives {ride['arrive']}"
            if night.get("clash"):
                legs = night["clash"]
                return said + f"; but {', '.join(legs)} {'leaves' if len(legs) == 1 else 'leave'} before that: the dates clash)"
            return said + (f"; leave {night['leave']})" if night.get("leave") else ")")
        nights = f"{dates[0]} 晚" if len(dates) == 1 else f"{'、'.join(dates)} {len(dates)} 晚"
        aboard = "打算在飞机上过" if ride.get("by") == "air" else "打算在车上过"
        said = f"{night['place']} {nights}{aboard}（{leg} {ride['date']} 出发、{ride['arrive']} 到"
        if night.get("clash"):
            return said + f"；可 {'、'.join(night['clash'])} 在那之前就走，日期对不上）"
        return said + (f"；{night['leave']} 走）" if night.get("leave") else "）")
    if night.get("reached"):
        if language == "en":
            return (f"{night['place']}, {night['checkin']} to {night['checkout']} (arrive {night['arrive']} overnight, "
                    f"on {night['reached']}; leave {night['leave']})")
        return (f"{night['place']} {night['checkin']} 入住、{night['checkout']} 退房（{night['arrive']} 出发、"
                f"{night['reached']} 到，{night['leave']} 走）")
    if language == "en":
        return f"{night['place']}, {night['checkin']} to {night['checkout']} (arrive {night['arrive']}, leave {night['leave']})"
    return f"{night['place']} {night['checkin']} 入住、{night['checkout']} 退房（{night['arrive']} 到，{night['leave']} 走）"


def calling(found: list[dict], language: str) -> str:
    """Step 1's trivago call: as given when every night's coordinates are filled in, else with the city centre's."""
    filled = all(isinstance(trivago(night)["arguments"]["latitude"], float) for night in found)
    if language == "en":
        return ("make the night's `trivago` call as given (its arguments are filled in)" if filled else
                "make the night's `trivago` call, first putting the city centre's coordinates where it has angle brackets")
    return "照那一晚的 trivago 原样调（参数已填好）" if filled else "照那一晚的 trivago 调，尖括号里的经纬度先填上那座城中心的"


def aboard(board: list[dict], language: str = "zh", *, alone: bool = True) -> str:
    """The nights planned on board (2026-12-14: a night ride the host marked with `arrive` was still listed as "arrive
    that day, check in that day"), with the premise (2026-12-15: hosts that had not checked the night train skipped
    the room all the same): no room once the ride's times are checked, else the night is priced as another way.
    Alone it carries the steps; after a night with a room it points to them."""
    if language == "en":
        listed = "; ".join(listing(night, language) for night in board)
        if not alone:
            return (f" Planned on board: {listed}. If you have checked that ride's departure and arrival times, the night "
                    "needs no room; if not, take arriving the day before and staying the night as another way: price it "
                    "with steps 1 and 2 and give both ways in the answer.")
        return (f"Before you answer, settle the night on the way; do not offer to look it up later: {listed}. If you have "
                "checked this ride's departure and arrival times, the night needs no room: say so. If not, take arriving "
                "the day before and staying the night as another way, and price that night as usual: 1. With trivago "
                f"connected, {calling(board, language)}; without it, give the night's `links` and say the price is on the "
                "page. 2. Record each room price you quote first: query(kind='web_evidence', "
                "arguments=stay.record.arguments), with the night's `claim`. 3. In the answer give both ways: this ride, "
                "or arriving the day before with two or three rooms.")
    listed = "；".join(listing(night, language) for night in board)
    if not alone:
        return (f"另有打算在车上或飞机上过的夜：{listed}。已核到那一程的班次和到达时间就不用订房；没核到，就把“前一天到、住一晚”"
                "当另一条路，照上面①②查那一晚的房价，回答里两条路并列。")
    return (f"写回答前先定途中这一晚怎么过，不要改成问用户要不要查：{listed}。已核到这一程的班次和到达时间，这一晚就不用订房，"
            "回答里说一句；没核到，就把“前一天到、住一晚”当另一条路，照常查这一晚的房价："
            f"① 连着 trivago：{calling(board, language)}；没连就给那一晚的 links，写明价在页面上。"
            "② 写进回答的每个房价先记一条：query(kind='web_evidence', arguments=stay.record.arguments)，claim 照那一晚的 claim 填。"
            "③ 回答里两条路并列：坐这一程，或前一天到、住一晚（给两三家房价）。")


def say(found: list[dict], language: str = "zh", *, priced: list[dict] | None = None) -> str:
    """The step, as one to do before answering (2026-12-13: told "if the plan sleeps there, price that night too",
    hosts in 10 replays wrote "I haven't priced a hotel, I can if you like" and priced none). It says the trivago call
    is filled in only when it is: a place without coordinates leaves them to the host (2026-12-13 review). Nights
    planned on board come after the step, or alone with their premise and steps (`aboard`); a night whose dates clash
    only asks to check them, with no room to price until they are (2026-12-15 review). Step 1 says the trivago call
    is filled in only when it is for every night it may price (`priced`)."""
    rooms = [night for night in found if not night.get("on_board")]
    board = [night for night in found if night.get("on_board") and not night.get("clash")]
    clashed = [night for night in found if night.get("clash")]
    if board or clashed:
        said = say(rooms, language, priced=rooms + board) if rooms else ""
        if board:
            said += aboard(board, language, alone=not rooms)
        if clashed:
            listed = ("; " if language == "en" else "；").join(listing(night, language) for night in clashed)
            said += (f"{' ' if said else ''}Before you answer, check the dates with the user: {listed}." if language == "en"
                     else f"写回答前先和用户核日期：{listed}。")
        return said
    call = calling(priced or found, language)
    if language == "en":
        listed = "; ".join(listing(night, language) for night in found)
        return (f"Before you answer, price the night on the way; do not offer to look it up later: {listed}. The total "
                f"includes this night. 1. With trivago connected, {call}; without it, give the night's `links` and say "
                "the price is on the page. 2. Record each room price you quote first: query(kind='web_evidence', "
                "arguments=stay.record.arguments), with the night's `claim`. 3. In the answer give two or three rooms, "
                "per night or for the stay, and add the night to the total. Skip a night only when the leg in fact "
                "arrives the next day or after midnight, or the night is spent on a bus or at an airport, and say why "
                "(dates are each leg's departure date).")
    listed = "；".join(listing(night, language) for night in found)
    return (f"写回答前先查途中这一晚的房价，不要改成问用户要不要查：{listed}。总价要把这一晚算进去。"
            f"① 连着 trivago：{call}；没连就给那一晚的 links，写明价在页面上。"
            "② 写进回答的每个房价先记一条：query(kind='web_evidence', arguments=stay.record.arguments)，claim 照那一晚的 claim 填。"
            "③ 回答里给两三家，写每晚价还是总价，总价算进这一晚。只有那一段其实第二天才到、凌晨才到，或这一晚在车上、机场过，"
            "才跳过并说一句为什么（日期按各段的出发日算）。")


def reminder(found: list[dict], language: str = "zh") -> str:
    """What a fare's `say` adds when its recording tells a night: the line hosts follow points to the step. A ride
    that arrives after the next leg leaves asks to check the dates instead (2026-12-15 review)."""
    rooms = [night for night in found if not night.get("on_board")]
    clashes = [night["on_board"] | dict(leave="、".join(night["clash"]) if language != "en" else ", ".join(night["clash"]))
               for night in found if night.get("clash")]
    said = ""
    if rooms:
        listed = ("; " if language == "en" else "；").join(f"{night['place']} {night['checkin']}" for night in rooms)
        said = (f" Before answering, one more step: price the night on the way ({listed}) as `stay` says, and add it to the total."
                if language == "en" else f"写回答前还有一步：照 stay 查途中那一晚（{listed}）的房价、记价，总价算进去。")
    if clashes and language == "en":
        said += " Before answering, check the dates with the user: " + "; ".join(
            f"{each['origin']} → {each['destination']} {each['date']} arrives {each['arrive']}, after {each['leave']} "
            f"{'leave' if ', ' in each['leave'] else 'leaves'}"
            for each in clashes) + " (see `stay`)."
    elif clashes:
        said += "写回答前先和用户核日期：" + "；".join(
            f"{each['origin']} → {each['destination']} {each['date']} 那一程 {each['arrive']} 才到，{each['leave']} 却在那之前就走"
            for each in clashes) + "（见 stay）。"
    return said


def block(found: list[dict], language: str = "zh", *, adults: int = 1, currency: str | None = None) -> dict:
    """`stay`: the step, then each night with its trivago call, its stay links and the claim of its recording call."""
    from tripwright import fares
    from tripwright.render import links

    words = "en" if language == "en" else "zh"
    listed = []
    for night in found:  # a night planned on board too: a room there is the other way when the ride is not checked
        if night.get("clash"):  # but not while its dates clash: they are checked first
            listed.append(dict(night))
            continue
        try:
            rows = links.search_links(place=night["place"], checkin=night["checkin"], checkout=night["checkout"],
                                      adults=adults, currency=currency)
        except ValueError:
            rows = []
        listed.append(dict(night, trivago=trivago(night, adults, words),
                           links=[dict(site=row["site"], url=row["url"]) for row in rows], claim=claim(night, adults, words)))
    # the record template also with nights planned on board only: step 2 records the other way's room with it; with
    # clashes only there is no room to record yet
    to_price = any(not night.get("clash") for night in found)
    return dict(say=say(found, words), nights=listed, **({"record": fares.RECORD[words]} if to_price else {}))
