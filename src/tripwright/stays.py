"""The nights a trip spends on the way, read from dated legs (2026-12-13).

Replays of a question where the user stays an extra day on the way home and never says "hotel" (nine cells, three
builds): hosts priced that night in 1 of 9. A word match cannot tell such a message from a day trip, and a room step
the price block always carries did not move it. What can tell is the itinerary: a leg that arrives somewhere on one day
and the next leg that leaves the same place on a later day put a night there.

Where the service sees dated legs before a host answers: the stored plan's travel blocks (at `turn`), the legs a host
sends to `query(kind="links")`, and the leg each recorded fare's claim names ("MUC→LIS 2027-04-10 …"). In 24 replayed
overnight questions (second round) no host stored a plan, every host recorded its flight fares and sent only the
ground leg to links, so neither alone showed the night; the session's legs together do. A recorded fare's answer
tells a night once; links tells every night its legs and the session's put on the way. The links legs are kept in the
service's memory for 12 hours, like a fare, and never stored.

Only dates and places: no clock times (a links leg has none), no model (principle 8). So a night here is a night the
dates put somewhere; whether the user sleeps there (an arrival after midnight, a night on a bus or at an airport needs no
room) is the host's call, and the step says so. A stay of more than MAX_NIGHTS nights is a trip's destination, not a
stop on the way: whether the user needs a room there is a question of its own, and pricing one in every flight answer
would be noise. A night at the trip's start (the earliest leg's origin), or one the plan already gives a base or a stay
booking, gets nothing.
"""
from __future__ import annotations

import re
from datetime import date as Date

MAX_NIGHTS = 2
STAY_KINDS = {"stay", "hotel", "hostel", "lodging", "accommodation", "room", "apartment", "airbnb", "住宿", "酒店", "民宿", "青旅",
              "旅馆"}


def resolved(text: str) -> str | None:
    """The flight code a place name gives, or the code its first or last words give: a station ("Milano Centrale",
    "Zürich HB") or a name with a word before it ("One-way London Heathrow") is the town it names."""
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


# A recorded fare's claim, as hosts write it (2026-12-13 replays, 85 a build): "MUC→LIS 2027-04-10 06:15 …",
# "TAP TP1369 LHR→LIS, 14 May 2027", "ZRH→LTN / STN→ARN 7 Mar 2027 21:30", "BGY→ARN 12/22 20:05",
# "One-way London Heathrow to Lisbon, 14 May 2027". The leg is the first code (or name) to the last, on the first date.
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


def claim_leg(claim, today: Date) -> tuple | None:
    """The leg a fare's claim describes, (from, to, YYYY-MM-DD, "air" for codes), or None when it names no route or
    no date: codes first ("ZRH→LTN / STN→ARN": ZRH to ARN), else two names around an arrow or "to"."""
    text = str(claim or "")
    when = first_date(text, today)
    if when is None:
        return None
    plain = re.sub(r"\([^()]*\)", " ", text)  # "TIA(W4)", "(Wizz W45190)": what is in brackets is no stop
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
    """The name a night's place is given in the step and the stay links: the city a code or an airport belongs to
    ("BGY" is Milan, "Zürich HB" is Zurich); on a leg by ground a town keeps its own name."""
    from tripwright.render import links

    code = resolved(name)
    places = links.flight_places()
    if not code or ("city", code) not in places["places"] and ("airport", code) not in places["places"]:
        return name
    town = by == "ground" or (by is None and links.ground_names().get(links.folded(name)))
    if ("city", code) not in places["places"]:  # an airport alone (BGY): its city, unless a bus or train went there
        if town:
            return name
        code = places["places"][("airport", code)][2]
    spellings = places["spellings"].get(("city", code))
    return spellings[0] if spellings else name


def night_key(night: dict) -> tuple[str, str]:
    """One night, however its place is written ("Munich", "MUC", "München" are one key)."""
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
    dated = [(leg[0], leg[1], when, keys(leg[0], mode(leg)), keys(leg[1], mode(leg)), mode(leg)) for leg in legs
             if (when := day(leg[2])) is not None]
    if not dated:
        return []
    home = min(dated, key=lambda leg: leg[2])[3]
    found, seen = [], set()
    for origin, destination, arrived, start, there, by in dated:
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
        key = (min(there), arrived)
        if key in seen:
            continue
        seen.add(key)
        found.append(dict(place=shown(destination, by), checkin=arrived.isoformat(), checkout=leaves[2].isoformat(), nights=count,
                          arrive=f"{origin} → {destination} {arrived.isoformat()}",
                          leave=f"{leaves[0]} → {leaves[1]} {leaves[2].isoformat()}"))
    return sorted(found, key=lambda night: night["checkin"])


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


def trivago(night: dict, adults: int = 1, language: str = "zh") -> dict:
    """The connected trivago tool's call for one night, the place's coordinates left for the host (trivago's own
    description: resolve the latitude and longitude yourself; the service has no coordinates for a leg's name)."""
    north = f"<{night['place']} 市中心的纬度>" if language != "en" else f"<latitude of central {night['place']}>"
    east = f"<{night['place']} 市中心的经度>" if language != "en" else f"<longitude of central {night['place']}>"
    return dict(tool="trivago-accommodation-radius-search", arguments=dict(
        latitude=north, longitude=east, arrival=night["checkin"], departure=night["checkout"], adults=adults, rooms=1))


def claim(night: dict, adults: int = 1, language: str = "zh") -> str:
    if language == "en":
        return (f"<which property>, {night['place']}, check-in {night['checkin']}, check-out {night['checkout']}, "
                f"{adults} adult{'s' if adults > 1 else ''}, <per night or for the stay>")
    return f"<哪家>，{night['place']}，{night['checkin']} 入住、{night['checkout']} 退房，{adults} 人，<每晚价还是总价>"


def say(found: list[dict], language: str = "zh") -> str:
    """The step: which nights, when to skip one, how to price and record each."""
    if language == "en":
        listed = "; ".join(f"{night['place']}, {night['checkin']} to {night['checkout']} (arrive {night['arrive']}, "
                           f"leave {night['leave']})" for night in found)
        return (f"These legs put a night on the way (read from each leg's departure date): {listed}. If the plan sleeps "
                "there, price that night too, before answering (not when the leg in fact arrives the next day or after "
                "midnight, nor for a night on a bus or at an airport): with trivago connected, "
                "make the night's `trivago` call (fill in the coordinates); without it, give the night's `links`. "
                "Record each room price you quote first: query(kind='web_evidence', arguments=stay.record.arguments), "
                "with the night's `claim`.")
    listed = "；".join(f"{night['place']} {night['checkin']} 入住、{night['checkout']} 退房（{night['arrive']} 到，"
                       f"{night['leave']} 走）" for night in found)
    return (f"这些段之间要在途中过夜（按各段的出发日算）：{listed}。方案真在那里过夜的，回答前那一晚也查房价"
            "（那一段其实第二天才到、凌晨才到，或在车上、机场过夜的不算）："
            "连着 trivago 就照那一晚的 trivago 调（填上经纬度），没有就给那一晚的 links；写进回答的每个房价先记一条："
            "query(kind='web_evidence', arguments=stay.record.arguments)，claim 照那一晚的 claim 填。")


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
