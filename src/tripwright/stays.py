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
The links legs are kept in the service's memory for 12 hours, like a fare, and never stored. A place the legs only
leave, which the user's own words say to stay in ("stay a day in Vienna, fly home in the evening"), gets the night
before that departure (`stated`): in a replayed question hosts gave only the flight home to the service.

Only dates and places: no clock times (a links leg has none), no model (principle 8). So a night here is a night the
dates put somewhere; whether the user sleeps there (an arrival after midnight, a night on a bus or at an airport needs no
room) is the host's call, and the step says so. A stay of more than MAX_NIGHTS nights is a trip's destination, not a
stop on the way: whether the user needs a room there is a question of its own, and pricing one in every flight answer
would be noise. A night at the trip's start (the earliest leg's origin), or one the plan already gives a base or a stay
booking, gets nothing.
"""
from __future__ import annotations

import re
from datetime import date as Date, timedelta
from functools import cache

MAX_NIGHTS = 2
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

    words = text.split()
    while len(words) > 1 and links.station_word(words[-1]):
        words = words[:-1]  # "Basel SBB" is Basel: a railway's short name is no airport code
    text = " ".join(words)
    try:
        return links.code(text)
    except ValueError:
        pass
    # the first words, longest first (a station: "Paris Gare de Lyon" is Paris, not Lyon), then the last words
    # ("One-way London Heathrow")
    for part in [words[:size] for size in range(len(words) - 1, 0, -1)] + \
            [words[-size:] for size in range(len(words) - 1, 0, -1)]:
        found = named(" ".join(part))
        if found:
            return found
    return None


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
    found = {"name:" + links.folded(text)}
    ground = links.ground_names().get(links.folded(text))
    if ground:
        found.add("ground:" + ground)
    code = resolved(text)
    if code:
        places = links.flight_places()["places"]
        found.add("code:" + code)
        town = by == "ground" or (by is None and ground)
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


def unpriced(found: list[dict], rooms: list[tuple[str, str]]) -> list[dict]:
    """The nights no recorded room fare prices: a room fare (check-in day, claim) prices the night of its day whose
    place its claim names, or the only night of that day when it names none (2026-12-13 review: Munich's room took
    away the reminder for Zürich, the other town the same night)."""
    def priced(night: dict) -> bool:
        same = [claim.casefold() for day, claim in rooms if day == night["checkin"]]
        if not same:
            return False
        if any(name.casefold() in claim for claim in same for name in names(night["place"]) if len(name) >= 2):
            return True
        return not any(other["checkin"] == night["checkin"] and other is not night for other in found)

    return [night for night in found if not priced(night)]


def claim_leg(claim, today: Date) -> tuple | None:
    """The leg a fare's claim describes, (from, to, YYYY-MM-DD, "air" for codes), or None when it names no route or
    no date: codes first ("CDG→LGW / STN→VIE": CDG to VIE), else two names around an arrow or "to". A round trip
    counts its way out only ("LHR→VIE 14 Jun, return VIE→LHR 22 Jun": in replays the return's codes with the way
    out's date put a night where there was none)."""
    text = RETURN.split(str(claim or ""), maxsplit=1)[0]
    when = first_date(text, today)
    if when is None:
        return None
    plain = re.sub(r"\([^()]*\)", " ", text)  # "KEF(FI)", "(Icelandair FI451)": what is in brackets is no stop
    chains = CODE_CHAIN.findall(plain)
    if chains:
        codes = [code for chain in chains for code in CODE.findall(chain)]
        if codes[0] != codes[-1]:
            # through a stop ("LHR→KEF→JFK"), the first date is the way out's: the arrival may be the next day
            return (codes[0], codes[-1], when.isoformat(), "air") + (("via",) if len(codes) > 2 else ())
    named = NAME_LEG.search(plain)
    if named and resolved(named[1]) and resolved(named[2]):
        return named[1], named[2], when.isoformat(), None
    return None


def shown(name: str, by: str | None = None) -> str:
    """The name a night's place is given in the step and the stay links: the city a code or an airport belongs to
    ("BVA" is Paris, "Wien Hbf" is Vienna); on a leg by ground a town keeps its own name."""
    from tripwright.render import links

    code = resolved(name)
    places = links.flight_places()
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


def day(value) -> Date | None:
    try:
        return Date.fromisoformat(str(value))
    except ValueError:
        return None  # YYYY-MM, a month of prices: no night to read


def nights(legs: list[tuple], *, booked: set[str] | None = None) -> list[dict]:
    """The nights on the way: for each leg (from, to, YYYY-MM-DD, and "air" or "ground" when known) the first leg
    that leaves the place it reaches, on the same day or later; a later day puts the nights between there. Legs may
    come in any order and hold alternatives (two buses on two days): each arrival is read on its own, and one place and
    check-in is given once. A leg within one place (Newark to JFK, both New York) neither arrives nor leaves: a
    same-day change of airport does not take the night away. `booked` holds the check-in dates the plan already
    sleeps somewhere."""
    dated = [(leg[0], leg[1], when, keys(leg[0], mode(leg)), keys(leg[1], mode(leg)), mode(leg),
              len(leg) > 4 and leg[4] == "via") for leg in legs if (when := day(leg[2])) is not None]
    if not dated:
        return []
    home = min(dated, key=lambda leg: leg[2])[3]
    found, seen = [], set()
    for origin, destination, arrived, start, there, by, unsure in dated:
        if not there or there & home or there & start:
            continue
        onward = sorted((leg for leg in dated if leg[3] & there and not leg[4] & there and leg[2] >= arrived),
                        key=lambda leg: leg[2])
        if not onward or onward[0][2] == arrived:
            continue
        leaves = onward[0]
        count = (leaves[2] - arrived).days
        if count > MAX_NIGHTS or arrived.isoformat() in (booked or set()):
            continue
        night = dict(place=shown(destination, by), checkin=arrived.isoformat(), checkout=leaves[2].isoformat(), nights=count,
                     arrive=f"{origin} → {destination} {arrived.isoformat()}",
                     leave=f"{leaves[0]} → {leaves[1]} {leaves[2].isoformat()}")
        if by == "air" and leaves[5] == "air" and resolved(str(destination)) == resolved(str(leaves[0])):
            night["change"] = True  # flown in and out of one airport: a change of planes, maybe a night at the airport
        key = night_key(night)  # CDG, ORY and Paris are one place: one night (2026-12-13 review)
        if key in seen:
            continue
        seen.add(key)
        found.append(dict(night, unsure=True) if unsure else night)
    # an arrival through a stop on the way out's date yields to a night the legs put on that date for sure
    sure = {night["checkin"] for night in found if not night.get("unsure")}
    found = [{key: value for key, value in night.items() if key != "unsure"} for night in found
             if not (night.get("unsure") and night["checkin"] in sure)]
    return sorted(found, key=lambda night: night["checkin"])


STAY_WORDS = re.compile(r"留|住|待|呆|玩|过夜|過夜|一晚|一天|两天|兩天|\bstay|\bspend|\bnight|\bsleep|\bday\b",
                        re.IGNORECASE)


def names(place: str) -> list[str]:
    """The names the table gives a place's city ("BVA" is Paris: Paris, Parigi, 巴黎, …), and the name as written."""
    from tripwright.render import links

    code = resolved(place)
    places = links.flight_places()
    if code and ("city", code) not in places["places"] and ("airport", code) in places["places"]:
        code = places["places"][("airport", code)][2]
    return [place] + list(places["spellings"].get(("city", code), [])) if code else [place]


def said(words: list[str], place: str) -> str | None:
    """The user's words that name a place next to a word of staying ("米兰我觉得可以稍微留一天", "a day in Vienna"), or
    None. A Latin name counts as a whole word; the stay word is within 12 characters before or after it."""
    for text in reversed(words or []):
        folded = text.casefold()
        for name in sorted({name for name in names(place) if len(name) >= 2}, key=len, reverse=True):
            pattern = re.escape(name.casefold())
            if name.isascii():
                pattern = rf"(?<![a-z]){pattern}(?![a-z])"
            for hit in re.finditer(pattern, folded):
                start, end = max(0, hit.start() - 12), hit.end() + 12
                if STAY_WORDS.search(folded[start:hit.start()]) or STAY_WORDS.search(folded[hit.end():end]):
                    return clause(text, hit.start(), hit.end())
    return None


def clause(text: str, start: int, end: int, reach: int = 40) -> str:
    """The clause of `text` around [start, end): from the sentence mark before it to the one after, at most `reach`
    characters each way."""
    marks = "。！？!?；;\n"
    left = max([text.rfind(mark, max(0, start - reach), start) for mark in marks + "."] + [max(0, start - reach) - 1]) + 1
    rights = [found for mark in marks + "." if (found := text.find(mark, end, end + reach)) >= 0]
    return text[left:min(rights) if rights else min(len(text), end + reach)].strip()


def stated(legs: list[tuple], words: list[str], found: list[dict], *, booked: set[str] | None = None) -> list[dict]:
    """Nights the user's words put where the legs only leave: a place a leg leaves on day D, no leg reaches, and the
    user's recent words name it next to a word of staying, gets the night before D (2026-12-13: a user said "stay a
    day in that city, take a bus there or a night bus, fly home in the evening"; two hosts of three gave the service
    only the flight home, so no leg reached the city and no night showed). Whether the user sleeps there or on a night
    bus is the host's call, as for any night here."""
    dated = [(leg[0], leg[1], when, keys(leg[0], mode(leg)), keys(leg[1], mode(leg)), mode(leg)) for leg in legs
             if (when := day(leg[2])) is not None]
    if not dated or not words:
        return []
    home = min(dated, key=lambda leg: leg[2])[3]
    out, seen, done = [], {night_key(night) for night in found}, []
    # the last leg that leaves a place: "stay a day there, then fly home" is the night before the way home
    for origin, destination, left, start, there, by in sorted(dated, key=lambda leg: leg[2], reverse=True):
        if not start or start & home or start & there or any(leg[4] & start for leg in dated) or \
                any(start & place for place in done):
            continue
        done.append(start)
        words_said = said(words, str(origin))
        checkin = (left - timedelta(days=1)).isoformat()
        if not words_said or checkin in (booked or set()):
            continue
        night = dict(place=shown(origin, by), checkin=checkin, checkout=left.isoformat(), nights=1, said=words_said,
                     arrive="", leave=f"{origin} → {destination} {left.isoformat()}")
        if night_key(night) in seen:
            continue
        seen.add(night_key(night))
        out.append(night)
    return sorted(out, key=lambda night: night["checkin"])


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
    """Where a night's place is: its city's centre, an airport's city's ("BVA" is Paris), or None."""
    from tripwright.render import links

    code = resolved(place)
    places = links.flight_places()["places"]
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
    """One night as the step lists it."""
    if language == "en":
        how = (f"the way there was not given; the user said “{night['said']}”; leave {night['leave']}" if night.get("said")
               else f"arrive {night['arrive']}, leave {night['leave']}")
        change = "; a change of planes at one airport: no room if it lands after midnight or a few hours before the next flight" \
            if night.get("change") else ""
        return f"{night['place']}, {night['checkin']} to {night['checkout']} ({how}{change})"
    how = (f"到那里的一段没交给服务，用户说“{night['said']}”；{night['leave']} 走" if night.get("said")
           else f"{night['arrive']} 到，{night['leave']} 走")
    change = "；同一机场转机：过了午夜才到、或离下一班只有几个小时的，不用订房" if night.get("change") else ""
    return f"{night['place']} {night['checkin']} 入住、{night['checkout']} 退房（{how}{change}）"


def say(found: list[dict], language: str = "zh") -> str:
    """The step, as one to do before answering (2026-12-13: told "if the plan sleeps there, price that night too",
    hosts in 10 replays wrote "I haven't priced a hotel, I can if you like" and priced none). It says the trivago call
    is filled in only when it is: a place without coordinates leaves them to the host (2026-12-13 review)."""
    filled = all(isinstance(trivago(night)["arguments"]["latitude"], float) for night in found)
    if language == "en":
        listed = "; ".join(listing(night, language) for night in found)
        call = ("make the night's `trivago` call as given (its arguments are filled in)" if filled else
                "make the night's `trivago` call, first putting the city centre's coordinates where it has angle brackets")
        return (f"Before you answer, price the night on the way; do not offer to look it up later: {listed}. The total "
                f"includes this night. 1. With trivago connected, {call}; without it, give the night's `links` and say "
                "the price is on the page. 2. Record each room price you quote first: query(kind='web_evidence', "
                "arguments=stay.record.arguments), with the night's `claim`. 3. In the answer give two or three rooms, "
                "per night or for the stay, and add the night to the total. Skip a night only when the leg in fact "
                "arrives the next day or after midnight, or the night is spent on a bus or at an airport, and say why "
                "(dates are each leg's departure date).")
    listed = "；".join(listing(night, language) for night in found)
    call = "照那一晚的 trivago 原样调（参数已填好）" if filled else "照那一晚的 trivago 调，尖括号里的经纬度先填上那座城中心的"
    return (f"写回答前先查途中这一晚的房价，不要改成问用户要不要查：{listed}。总价要把这一晚算进去。"
            f"① 连着 trivago：{call}；没连就给那一晚的 links，写明价在页面上。"
            "② 写进回答的每个房价先记一条：query(kind='web_evidence', arguments=stay.record.arguments)，claim 照那一晚的 claim 填。"
            "③ 回答里给两三家，写每晚价还是总价，总价算进这一晚。只有那一段其实第二天才到、凌晨才到，或这一晚在车上、机场过，"
            "才跳过并说一句为什么（日期按各段的出发日算）。")


def reminder(found: list[dict], language: str = "zh") -> str:
    """What a fare's `say` adds when its recording tells a night: the line hosts follow points to the step."""
    listed = ("; " if language == "en" else "；").join(f"{night['place']} {night['checkin']}" for night in found)
    if language == "en":
        return f" Before answering, one more step: price the night on the way ({listed}) as `stay` says, and add it to the total."
    return f"写回答前还有一步：照 stay 查途中那一晚（{listed}）的房价、记价，总价算进去。"


def block(found: list[dict], language: str = "zh", *, adults: int = 1, currency: str | None = None) -> dict:
    """`stay`: the step, then each night with its trivago call, its stay links and the claim of its recording call."""
    from tripwright import fares
    from tripwright.render import links

    words = "en" if language == "en" else "zh"
    listed = []
    for night in found:
        try:
            rows = links.search_links(place=night["place"], checkin=night["checkin"], checkout=night["checkout"],
                                      adults=adults, currency=currency)
        except ValueError:
            rows = []
        listed.append(dict(night, trivago=trivago(night, adults, words),
                           links=[dict(site=row["site"], url=row["url"]) for row in rows], claim=claim(night, adults, words)))
    return dict(say=say(found, words), nights=listed, record=fares.RECORD[words])
