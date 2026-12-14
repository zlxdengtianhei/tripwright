"""Multi-trip catalog and deterministic trip matching (no model calls, principle 8).

A Tripwright repository holds one folder per trip under `trips/<id>/`, while the SQLite index follows one active trip
at a time. Without visibility into all stored trips, a host cannot tell whether another trip already fits the user's
message (leading to fares recorded under the wrong trip or duplicate trips created when saving). This module:

1. Reads the compact catalog of every trip in a repository (`trips/*/trip.yaml` plus committed day filenames, overlaid
   with the active trip's in-memory plan so uncommitted changes are visible immediately).
2. Extracts dates and canonical city/place keys from a message or fare claim using the checked-in city/airport table
   (`render.links.flight_places`) and curated place names (`recall.table()["names"]`), ignoring clock-framing prefixes
   ("现在是 2027-01-10，伦敦时间", "Today is 2027-03-14 in Paris."), fetch timestamps, cancellation deadlines, and past
   ticket-purchase dates.
3. Classifies which trip a message refers to (`current`, `other`, `none`, `ambiguous`) and checks whether a proposed
   new trip ID overlaps an existing trip so the service can switch cleanly on unambiguous matches, warn or hold
   mismatched fares without polluting the wrong trip, and ask the user instead of creating a duplicate trip.
"""
from __future__ import annotations

import re
from datetime import date as Date
from functools import cache
from pathlib import Path
from typing import Any

from tripwright import recall
from tripwright.render import links
from tripwright.repo import layout

MONTH_PAT = r"(jan(?:uary)?|feb(?:ruary)?|mar(?:ch)?|apr(?:il)?|may|june?|july?|aug(?:ust)?|sept?(?:ember)?|oct(?:ober)?|nov(?:ember)?|dec(?:ember)?)"
_ANY_DATE = (
    rf"(?:\d{{4}}[-/]\d{{1,2}}[-/]\d{{1,2}}"
    rf"|(?:\d{{4}}\s*年\s*)?\d{{1,2}}\s*月\s*\d{{1,2}}\s*[日号]"
    rf"|\d{{1,2}}(?:st|nd|rd|th)?\s+{MONTH_PAT}\.?(?:,?\s+\d{{4}})?"
    rf"|{MONTH_PAT}\.?\s+\d{{1,2}}(?:st|nd|rd|th)?(?:,?\s+\d{{4}})?)"
)

# Clock/timezone prefixes ("现在是 2027-01-10，伦敦时间。", "现在是 2027-01-10 16:00（星期日，伦敦时间，UTC+01:00）。",
# "As of 2027-01-10, London time.", "Today is 2027-03-14 in Paris.") and fetch timestamps are about "now", never about
# the trip's dates or destination.
CLOCK_PREFIX = re.compile(
    r"(?:现在是|当前(?:时间)?是?|今天是|目前是|as of|now is|today is)\s*[^。\n;；,，.]*?"
    r"(?:\d{4}[-/年]\s*\d{1,2}[-/月]\s*\d{1,2}(?:\s*日)?|\d{1,2}:\d{2})"
    r"(?:\s*\d{1,2}:\d{2}(?::\d{2})?)?"
    r"(?:\s*[（(][^）)\n]{0,80}[）)])?"
    r"(?:\s+(?:in|at)\s+[A-Za-zÀ-Þ][A-Za-zÀ-Þ'’-]*(?:\s+[A-Za-zÀ-Þ][A-Za-zÀ-Þ'’-]*){0,2})?"
    r"(?:\s*[,，]?\s*[^。\n;；,，]{0,24}?(?:时间|time|UTC|GMT|CET|CEST|BST|EST|PST)(?:[+-]\d{1,2}:?\d{2})?)*"
    r"[。.,，;；]?\s*",
    re.IGNORECASE,
)
STAMP = re.compile(
    r"\d{4}-\d{2}-\d{2}[T ]\d{2}:\d{2}(?::\d{2})?(?:\s*(?:UTC|GMT|CET|CEST|BST|EST|PST|[+-]\d{2}:?\d{2}))?",
    re.IGNORECASE,
)
DEADLINE = re.compile(
    rf"(?:在|于|截至|截止到?)?\s*{_ANY_DATE}(?:\s*\d{{1,2}}:\d{{2}})?\s*"
    rf"(?:之?前|以前|为止|截止)\s*(?:可|可以|能|均可|支持|需要|须)?\s*(?:免费|全额|无损)?\s*"
    rf"(?:取消|退订|退款|退改|退|变更|不用付款|无需付款|免付款|付款|支付|扣款)"
    rf"|(?:免费取消|取消|退订|退款|付款|支付|扣款)(?:截止|期限|截至)?(?:至|到|于|为|：|:)\s*{_ANY_DATE}"
    rf"|(?:free cancellation|refundable|cancel(?:lation)?|pay(?:ment)?|no prepayment|charge(?:d)?|due)"
    rf"\s+(?:before|until|by|up to|through|on or before)\s+{_ANY_DATE}"
    rf"|(?:before|until|by)\s+{_ANY_DATE}\s+(?:for\s+)?(?:free cancellation|full refund|cancellation|payment)",
    re.IGNORECASE,
)
# Past action dates on which a ticket/pass was purchased ("我 2027-03-14 买了音乐会门票",
# "2027-03-14 在巴黎机场买的欧铁通票，现在还能用吗", "bought tickets on 2027-03-14") describe when the user paid,
# not when the trip takes place.
PURCHASE_DATE = re.compile(
    rf"(?:在|于)?\s*{_ANY_DATE}\s*(?:在[^，。,.\n]{{1,12}})?\s*(?:买了|买过|买的|购买了|购买的|下单了?|付了款?|付款了?|支付了?)"
    rf"|(?:在|于)?\s*{_ANY_DATE}\s*(?:订了|预订了|购了)"
    rf"|\b(?:bought|purchased|ordered|paid(?:\s+for)?)\b[^.,;\n]{{0,40}}\bon\s+{_ANY_DATE}",
    re.IGNORECASE,
)
TZ_PHRASE = re.compile(r"[\u4e00-\u9fff]{2,6}时间|\b[A-Z][a-z]+(?:\s+[A-Z][a-z]+)?\s+time\b")
CJK_RUN = re.compile(r"[\u4e00-\u9fff]+")
IATA_TOKEN = re.compile(r"(?<![A-Za-z])[A-Z]{3}(?![A-Za-z])")
LATIN_WORD = re.compile(r"[A-Za-zÀ-Þ][A-Za-zÀ-Þ'’-]*")
# Trip folder slugs starting with YYYY-MM- (excluding bare ISO dates like 2027-03-14).
SLUG_ID = re.compile(
    r"(?<![0-9A-Za-z._-])\d{4}-\d{2}-(?!\d{2}(?![0-9A-Za-z._-]))[0-9A-Za-z][0-9A-Za-z._-]*(?![0-9A-Za-z._-])"
)
ISO_DATE = re.compile(
    r"(?<!\d)(\d{4})-(\d{1,2})-(\d{1,2})(?!\d)"
    r"(?:\s*(?:至|到|[-–—~]|\.{2}|/|\bto\b)\s*(?:(\d{4})-)?(?:(\d{1,2})-)?(\d{1,2})(?!\d))?",
    re.IGNORECASE,
)
CN_DATE = re.compile(
    r"(\d{4})\s*年\s*(\d{1,2})\s*月\s*(\d{1,2})"
    r"(?:"
    r"\s*[日号](?:[^。.\n]{0,18}?(?:至|到|、|和|[-–—~])\s*(?:(\d{1,2})\s*月\s*)?(\d{1,2})\s*[日号])?"
    r"|\s*(?:至|到|[-–—~])\s*(?:(\d{1,2})\s*月\s*)?(\d{1,2})\s*[日号]"
    r")"
)
CN_YM = re.compile(r"(\d{4})\s*年\s*(\d{1,2})\s*月(?!\s*\d)")
ISO_YM = re.compile(r"(?<!\d)(20\d{2})-(\d{2})(?!-\d|\d)")
CN_MD = re.compile(
    r"(?<!\d)(\d{1,2})\s*月\s*(\d{1,2})"
    r"(?:"
    r"\s*[日号](?:[^。.\n]{0,18}?(?:至|到|、|和|[-–—~])\s*(?:(\d{1,2})\s*月\s*)?(\d{1,2})\s*[日号])?"
    r"|\s*(?:至|到|[-–—~])\s*(?:(\d{1,2})\s*月\s*)?(\d{1,2})\s*[日号]"
    r")"
)
ISO_MD = re.compile(
    r"(?<![\d-])(0[1-9]|1[0-2])-(0[1-9]|[12]\d|3[01])(?![\d-])"
    r"(?:\s*(?:至|到|[-–—~]|\.{2}|/|\bto\b)\s*(?:(0[1-9]|1[0-2])-)?(0[1-9]|[12]\d|3[01])(?![\d-]))?",
    re.IGNORECASE,
)
MONTHS = {
    name: num for num, names in enumerate((
        ("jan", "january"), ("feb", "february"), ("mar", "march"), ("apr", "april"),
        ("may",), ("jun", "june"), ("jul", "july"), ("aug", "august"),
        ("sep", "sept", "september"), ("oct", "october"), ("nov", "november"), ("dec", "december"),
    ), 1) for name in names
}
EN_DMY = re.compile(
    rf"(?<!\d)(\d{{1,2}})(?:st|nd|rd|th)?(?:\s*(?:to|[-–—~])\s*(\d{{1,2}})(?:st|nd|rd|th)?)?\s+{MONTH_PAT}\.?,?\s+(\d{{4}})(?!\d)",
    re.IGNORECASE,
)
EN_MDY = re.compile(
    rf"\b{MONTH_PAT}\.?\s+(\d{{1,2}})(?:st|nd|rd|th)?(?:\s*(?:to|[-–—~])\s*(\d{{1,2}})(?:st|nd|rd|th)?)?,?\s+(\d{{4}})(?!\d)",
    re.IGNORECASE,
)
EN_MY = re.compile(rf"\b{MONTH_PAT}\.?\s+(20\d{{2}})\b", re.IGNORECASE)
EN_DM = re.compile(
    rf"(?<!\d)(\d{{1,2}})(?:st|nd|rd|th)?(?:\s*(?:to|[-–—~])\s*(\d{{1,2}})(?:st|nd|rd|th)?)?\s+{MONTH_PAT}\.?(?!\s*,?\s*\d{{4}})(?![A-Za-z])",
    re.IGNORECASE,
)
EN_MD = re.compile(
    rf"\b{MONTH_PAT}\.?\s+(\d{{1,2}})(?:st|nd|rd|th)?(?:\s*(?:to|[-–—~])\s*(\d{{1,2}})(?:st|nd|rd|th)?)?(?!\s*,?\s*\d{{4}})(?!\d)",
    re.IGNORECASE,
)
EXPLICIT_NEW = re.compile(
    r"新行程|新一趟|新开一?趟|另开一?趟|另建一?趟|单独开|分开存|建一个?新|开一个?新"
    r"|\b(?:new trip|separate trip|another trip|create a new|start a new|open a new)\b",
    re.IGNORECASE,
)
SWITCH_VERB = re.compile(
    r"切到|切回|切换(?:到|回)?|换到|转到"
    r"|\bswitch(?:\s+from\s+[^,.\n]{1,30}?)?\s+(?:back\s+)?to\b",
    re.IGNORECASE,
)
RETURN_VERB = re.compile(r"回到|\bgo\s+back\s+to\b", re.IGNORECASE)
SAVE_INTO_VERB = re.compile(
    r"存进|存到|写进|放进"
    r"|\bsave(?:\s+(?:this|it|these|them|the\s+(?:price|prices|quote|quotes|fare|fares|note|notes|hotel|hotels)))?\s+(?:into|to)\b",
    re.IGNORECASE,
)
NEGATE_BEFORE = re.compile(r"(?:不要|别|不用|不必|无须|无需|不是|不|\b(?:don't|do not|not to|never))\s*$", re.IGNORECASE)
CLAUSE_BREAK = re.compile(r"[，。,.\n;；!?！？]")
CURRENT_ANCHOR = re.compile(
    r"这次|这趟|这一趟|本趟|本次|当前这趟|现在这趟|\b(?:this time|this trip|for this one|this stay)\b",
    re.IGNORECASE,
)
# Past-trip / anaphoric cues (never bare "对比" or "参考", which routinely appear in compare/price-check turns).
PAST_REF = re.compile(
    r"上次|上趟|那次|那趟|之前那?[次趟家]|以前那?[次趟家]|往期|像[^，。,.\n]{1,30}?那样"
    r"|\b(?:last time|previous|earlier|past trip|same as)\b",
    re.IGNORECASE,
)
CROSS_TRIP_COMPARE = re.compile(
    r"(?:跟|和|与)\s*[^，。,.\n]{1,40}?(?:那趟|那次|上次|上趟|之前|以前|\d{4}-\d{2}-[0-9A-Za-z])\s*[^，。,.\n]{0,12}?(?:相比|对比|比(?!价))"
    r"|(?:参考|照着)\s*[^，。,.\n]{0,30}?(?:上次|上趟|那次|那趟|之前|以前|住过?的|那家)"
    r"|\b(?:compared\s+(?:to|with)|unlike)\s+(?:our|my|the)\s+[^,.\n]{0,30}?\b(?:last|previous|earlier|past|trip|hotel|stay|\d{4})\b"
    r"|\b(?:compared\s+(?:to|with)|unlike)\s+(?:last|previous|earlier|past|\d{4})\b"
    r"|\blike\s+the\s+(?:hotel|place|stay|trip|one)\b"
    r"|\bremember\s+the\b",
    re.IGNORECASE,
)
PAST_STAY_ZH = re.compile(r"(?:住过?的|去过?的)\s*(?:那家|那个|酒店|民宿|旅馆)|那次的(?:酒店|民宿|旅馆|餐厅|行程)")
TRANSFER_CUE_ZH = re.compile(r"类似|风格|一样|同款|也(?:找|要|含|选|订|看|带|有)|希望|想找")
PAST_EVAL_EN = re.compile(
    r"\b(?:was|were)\s+(?:great|good|nice|quiet|lovely|amazing|awesome|convenient|comfortable|cozy|clean|cheap|expensive|noisy)\b",
    re.IGNORECASE,
)
TRANSFER_CUE_EN = re.compile(r"\b(?:similar|same|like\s+that|also\s+want|vibe|style)\b", re.IGNORECASE)
PAST_MENTION = re.compile(
    r"上次|上趟|之前那?[次趟家]|以前那?[次趟家]|往期|\b(?:last time|previous trip|earlier trip|past trip)\b",
    re.IGNORECASE,
)

IATA_STOP = frozenset({
    "EUR", "GBP", "USD", "SEK", "CHF", "JPY", "CNY", "AUD", "CAD", "NOK", "DKK", "PLN", "CZK", "HUF",
    "UTC", "GMT", "CET", "CEST", "BST", "EST", "PST", "CST", "EDT", "PDT",
    "ETA", "VIP", "APP", "URL", "PDF", "API", "FAQ", "TAX", "MAX", "MIN", "STD", "ONE", "TWO", "DAY",
    "ALL", "NEW", "NOW", "TOP", "END", "AIR", "BUS", "CAR", "VIA", "FOR", "NOT", "AND", "THE", "YOU",
    "ARE", "HAS", "WAS", "ITS", "MAY", "CAN", "USE", "OUT", "SET", "GET", "ADD", "TRY", "RUN", "WAY",
    "WHO", "YES", "SEE", "PER", "AGO", "OWN", "TOO", "ANY", "FEW", "OFF", "FAR", "OLD", "BIG", "RED",
    "SUN", "SAT", "MON", "TUE", "WED", "THU", "FRI", "JAN", "FEB", "MAR", "APR", "JUN", "JUL", "AUG",
    "SEP", "OCT", "NOV", "DEC", "PRO", "WEB", "MCP", "CLI", "SSH", "VPS", "MAC", "RTN", "RER",
})

LATIN_STOP = frozenset({
    "nice", "bath", "reading", "orange", "mobile", "normal", "deal", "victoria", "york",
    "saint", "santa", "north", "south", "east", "west", "central", "airport", "station",
    "terminal", "hotel", "hostel", "coach", "train", "flight", "ticket", "price", "prices",
    "fare", "fares", "night", "nights", "adult", "adults", "person", "people", "travel",
    "traveler", "traveller", "booking", "bookings", "return", "direct", "budget", "single",
    "double", "standard", "classic", "deluxe", "apartment", "room", "rooms", "breakfast",
    "garden", "bridge", "street", "square", "market", "palace", "castle", "park", "port",
    "city", "town", "island", "mount", "lake", "river", "beach", "hill", "valley", "forest",
    "green", "white", "black", "blue", "gold", "silver", "grand", "royal", "union", "liberty",
    "metro", "express", "center", "centre", "europe", "world", "example", "area", "plan",
    "trip", "save", "saved", "note", "notes", "stay", "page", "time", "date", "cost", "best",
    "last", "next", "more", "home", "work", "free", "only", "same", "both", "each", "just",
    "from", "into", "over", "with", "that", "this", "have", "will", "what", "when", "where",
    "also", "base", "rain", "food", "walk", "rail", "main", "real", "open", "cheap", "cheaper",
    "cheapest", "check", "search", "quote", "quoted", "please", "thank", "thanks", "would",
    "could", "should", "about", "there", "their", "which", "these", "those", "under", "after",
    "before", "between", "through", "during", "without", "within", "along", "across", "around",
    "today", "tomorrow", "tonight", "morning", "evening", "afternoon", "minute", "minutes",
    "hour", "hours", "week", "weeks", "month", "months", "year", "years", "first", "second",
    "third", "other", "another", "still", "already", "since", "until", "while", "going",
    "leaving", "arriving", "depart", "departure", "arrival", "round", "total", "local",
    "online", "offline", "change", "update", "remove", "delete", "create", "start", "close",
    "place", "places", "anchor", "anchors", "block", "blocks", "track", "tracks", "draft",
    "version", "history", "memory", "profile", "record", "records", "query", "state", "turn",
    "propose", "commit", "result", "explain", "links", "transit", "weather", "opening", "nearby",
    "skyscanner", "edreams", "vueling", "easyjet", "flixbus", "eurostar", "trivago", "airbnb",
    "omio", "kiwi", "blablacar", "hostelworld",
})


@cache
def _place_tables() -> dict[str, Any]:
    """Indexed city/airport spellings from render.links.flight_places:
    - `cjk`: Chinese/CJK spelling (len >= 2) -> canonical city code
    - `latin`: folded single/multi-word Latin city spelling -> canonical city code
    - `iata`: 3-letter uppercase IATA city/airport code -> canonical city code (rank > 0 cities only)
    - `labels`: canonical city code -> preferred display name
    - `city_ranks`: canonical city code -> popularity rank
    """
    fp = links.flight_places()
    places = fp["places"]
    spellings = fp["spellings"]
    cjk_ranks: dict[str, tuple[float, str]] = {}
    latin_ranks: dict[str, tuple[float, str]] = {}
    city_ranks: dict[str, float] = {}
    iata: dict[str, str] = {}
    labels: dict[str, str] = {}

    for (kind, code), (_, rank, city_code, canon) in places.items():
        if kind == "city":
            city_ranks[city_code] = max(city_ranks.get(city_code, 0.0), rank)
            labels.setdefault(city_code, canon)
    for (kind, code), (_, rank, city_code, canon) in places.items():
        if city_ranks.get(city_code, 0.0) <= 0.0:
            continue
        if kind == "city":
            iata[code] = city_code
        elif kind == "airport" and code not in iata:
            iata[code] = city_code

    for (kind, code), names in spellings.items():
        if kind != "city":
            continue
        _, rank, city_code, _ = places[(kind, code)]
        for raw in names:
            name = raw.strip()
            if not name:
                continue
            if CJK_RUN.search(name):
                if len(name) >= 2 and (name not in cjk_ranks or rank > cjk_ranks[name][0]):
                    cjk_ranks[name] = (rank, city_code)
            else:
                # Keep space-separated folded form so multi-word names ("new york") match cleanly.
                norm = " ".join(links.folded(part) for part in LATIN_WORD.findall(name) if links.folded(part))
                if not norm:
                    continue
                if " " not in norm and (len(norm) < 4 or norm in LATIN_STOP):
                    continue
                if norm not in latin_ranks or rank > latin_ranks[norm][0]:
                    latin_ranks[norm] = (rank, city_code)

    cjk = {key: code for key, (_, code) in cjk_ranks.items()}
    latin = {key: code for key, (_, code) in latin_ranks.items()}

    # Curated place/region names from recall.yaml (no raw 3-letter IATA aliases that collide with "per", "day", "bus").
    curated_cjk: dict[str, str] = {}
    curated_latin: dict[str, str] = {}
    curated_cities: set[str] = set()
    for name_key, forms in (recall.table().get("names") or {}).items():
        city_code = latin.get(links.folded(name_key))
        if not city_code:
            for form in forms or []:
                f = str(form).strip()
                if f in cjk:
                    city_code = cjk[f]
                    break
                norm = " ".join(links.folded(p) for p in LATIN_WORD.findall(f) if links.folded(p))
                if norm in latin:
                    city_code = latin[norm]
                    break
        if city_code:
            curated_cities.add(city_code)
        for form in [name_key, *(forms or [])]:
            f = str(form).strip()
            if not f:
                continue
            if CJK_RUN.search(f):
                if len(f) >= 2 and f not in cjk:
                    curated_cjk.setdefault(f, name_key)
            else:
                norm = " ".join(links.folded(p) for p in LATIN_WORD.findall(f) if links.folded(p))
                if not norm or (" " not in norm and (len(norm) < 4 or norm in LATIN_STOP)):
                    continue
                if norm not in latin:
                    curated_latin.setdefault(norm, name_key)

    longest_cjk = max((len(key) for key in (*cjk, *curated_cjk)), default=0)
    return dict(
        cjk=cjk,
        latin=latin,
        curated_cjk=curated_cjk,
        curated_latin=curated_latin,
        curated_cities=frozenset(curated_cities),
        iata=iata,
        labels=labels,
        city_ranks=city_ranks,
        longest_cjk=longest_cjk,
    )


def _safe_date(year: int, month: int, day: int) -> Date | None:
    try:
        return Date(year, month, day)
    except ValueError:
        return None


def clean_text(text: str | None) -> str:
    """Remove clock-framing prefixes, fetch timestamps, cancellation/payment deadlines, past purchase dates and
    timezone labels so only the trip's own dates and places remain."""
    cleaned = str(text or "")
    cleaned = CLOCK_PREFIX.sub(" ", cleaned)
    cleaned = STAMP.sub(" ", cleaned)
    cleaned = DEADLINE.sub(" ", cleaned)
    cleaned = PURCHASE_DATE.sub(" ", cleaned)
    cleaned = TZ_PHRASE.sub(" ", cleaned)
    return cleaned


def _add_md(target: set[tuple[int, int]], month: int, day: int) -> None:
    if _safe_date(2028, month, day) is not None:
        target.add((month, day))


def extract_dates(text: str) -> dict[str, Any]:
    """Extract explicit full dates (`YYYY-MM-DD`), explicit `YYYY-MM` months, and (only when no full date is present)
    year-less `(month, day)` pairs."""
    dates: set[Date] = set()
    months: set[str] = set()
    md_only: set[tuple[int, int]] = set()

    for match in ISO_DATE.finditer(text):
        y1, m1, d1 = int(match[1]), int(match[2]), int(match[3])
        first = _safe_date(y1, m1, d1)
        if first:
            dates.add(first)
            months.add(f"{first:%Y-%m}")
            if match[6]:
                y2 = int(match[4]) if match[4] else y1
                m2 = int(match[5]) if match[5] else m1
                d2 = int(match[6])
                second = _safe_date(y2, m2, d2)
                if second:
                    dates.add(second)
                    months.add(f"{second:%Y-%m}")

    for match in CN_DATE.finditer(text):
        y1, m1, d1 = int(match[1]), int(match[2]), int(match[3])
        first = _safe_date(y1, m1, d1)
        if first:
            dates.add(first)
            months.add(f"{first:%Y-%m}")
            m2_raw = match[4] or match[6]
            d2_raw = match[5] or match[7]
            if d2_raw:
                m2 = int(m2_raw) if m2_raw else m1
                d2 = int(d2_raw)
                second = _safe_date(y1, m2, d2)
                if second:
                    dates.add(second)
                    months.add(f"{second:%Y-%m}")

    for match in EN_DMY.finditer(text):
        d1, d2, mon, year = int(match[1]), match[2], MONTHS[match[3].casefold()], int(match[4])
        first = _safe_date(year, mon, d1)
        if first:
            dates.add(first)
            months.add(f"{first:%Y-%m}")
        if d2:
            second = _safe_date(year, mon, int(d2))
            if second:
                dates.add(second)
                months.add(f"{second:%Y-%m}")

    for match in EN_MDY.finditer(text):
        mon, d1, d2, year = MONTHS[match[1].casefold()], int(match[2]), match[3], int(match[4])
        first = _safe_date(year, mon, d1)
        if first:
            dates.add(first)
            months.add(f"{first:%Y-%m}")
        if d2:
            second = _safe_date(year, mon, int(d2))
            if second:
                dates.add(second)
                months.add(f"{second:%Y-%m}")

    for match in CN_YM.finditer(text):
        y, m = int(match[1]), int(match[2])
        if 1 <= m <= 12:
            months.add(f"{y:04d}-{m:02d}")
    for match in ISO_YM.finditer(text):
        y, m = int(match[1]), int(match[2])
        if 1 <= m <= 12:
            months.add(f"{y:04d}-{m:02d}")
    for match in EN_MY.finditer(text):
        months.add(f"{int(match[2]):04d}-{MONTHS[match[1].casefold()]:02d}")

    if not dates:
        for match in CN_MD.finditer(text):
            m1, d1 = int(match[1]), int(match[2])
            _add_md(md_only, m1, d1)
            m2_raw = match[3] or match[5]
            d2_raw = match[4] or match[6]
            if d2_raw:
                _add_md(md_only, int(m2_raw) if m2_raw else m1, int(d2_raw))
        # Mask out trip slugs (e.g. 2027-03-paris) and YYYY-MM before scanning bare MM-DD ranges like 04-02—05.
        md_text = ISO_YM.sub(" ", SLUG_ID.sub(" ", text))
        for match in ISO_MD.finditer(md_text):
            m1, d1 = int(match[1]), int(match[2])
            _add_md(md_only, m1, d1)
            if match[4]:
                m2 = int(match[3]) if match[3] else m1
                _add_md(md_only, m2, int(match[4]))
        for match in EN_DM.finditer(md_text):
            mon = MONTHS[match[3].casefold()]
            _add_md(md_only, mon, int(match[1]))
            if match[2]:
                _add_md(md_only, mon, int(match[2]))
        for match in EN_MD.finditer(md_text):
            mon = MONTHS[match[1].casefold()]
            _add_md(md_only, mon, int(match[2]))
            if match[3]:
                _add_md(md_only, mon, int(match[3]))

    return dict(dates=sorted(dates), months=sorted(months), md=sorted(md_only))


def extract_places(text: str) -> dict[str, str]:
    """Extract canonical place keys -> display label from `text`, using the checked-in city/airport tables and
    general place names in recall.yaml / place_aliases.yaml."""
    tables = _place_tables()
    found: dict[str, str] = {}

    for run in CJK_RUN.findall(text):
        pos = 0
        while pos < len(run):
            hit = None
            for length in range(min(tables["longest_cjk"], len(run) - pos), 1, -1):
                piece = run[pos:pos + length]
                code = tables["cjk"].get(piece)
                if code:
                    hit = (length, f"city:{code}", piece)
                    break
                curated = tables["curated_cjk"].get(piece)
                if curated:
                    hit = (length, f"name:{curated}", piece)
                    break
            if hit:
                length, key, label = hit
                found.setdefault(key, label)
                pos += length
            else:
                pos += 1

    # Uppercase 3-letter airport/city IATA codes (LHR, CDG, ORY, LTN, VIE, JFK, ...)
    for code in IATA_TOKEN.findall(text):
        if code in IATA_STOP:
            continue
        city = tables["iata"].get(code)
        if city:
            found.setdefault(f"city:{city}", tables["labels"].get(city, city))

    # Latin single and multi-word city/curated place names (Paris, London, Vienna, New York, Interlaken, ...)
    raw_words = LATIN_WORD.findall(text)
    folded_words = [links.folded(word) for word in raw_words]
    i = 0
    while i < len(folded_words):
        matched_multi = False
        for span in (3, 2):
            if i + span <= len(folded_words):
                phrase = " ".join(folded_words[i:i + span])
                code = tables["latin"].get(phrase)
                if code:
                    found.setdefault(f"city:{code}", " ".join(raw_words[i:i + span]))
                    i += span
                    matched_multi = True
                    break
                curated = tables["curated_latin"].get(phrase)
                if curated:
                    found.setdefault(f"name:{curated}", " ".join(raw_words[i:i + span]))
                    i += span
                    matched_multi = True
                    break
        if matched_multi:
            continue
        word = folded_words[i]
        code = tables["latin"].get(word)
        if code:
            found.setdefault(f"city:{code}", raw_words[i])
        else:
            curated = tables["curated_latin"].get(word)
            if curated:
                found.setdefault(f"name:{curated}", raw_words[i])
        i += 1

    return found


def signals(text: str | None, points: list[dict] | None = None) -> dict[str, Any]:
    """Dates, months, canonical places, and explicit trip slugs mentioned in a message (and its points)."""
    parts = [str(text or "")]
    for point in points or []:
        if isinstance(point, dict):
            for field in ("said", "place"):
                if point.get(field):
                    parts.append(str(point[field]))
    raw = " ".join(parts)
    cleaned = clean_text(raw)
    date_info = extract_dates(cleaned)
    places = extract_places(cleaned)
    slugs = sorted(set(SLUG_ID.findall(cleaned)))
    return dict(
        dates=date_info["dates"],
        months=date_info["months"],
        md=date_info["md"],
        places=places,
        slugs=slugs,
        cleaned=cleaned,
    )


def catalog(repository, *, current_trip: str | None = None, current_plan: dict | None = None) -> list[dict[str, Any]]:
    """Compact summary of every trip folder under `trips/` in `repository`, overlaid with the active trip's
    in-memory `current_plan` so uncommitted edits are visible immediately."""
    if repository is None:
        return []
    trips_root: Path = repository.root / layout.TRIPS
    entries: dict[str, dict[str, Any]] = {}
    if trips_root.is_dir():
        for folder in sorted(trips_root.iterdir()):
            if not folder.is_dir():
                continue
            trip_file = folder / "trip.yaml"
            if not trip_file.is_file():
                continue
            try:
                meta = layout.parse("trip.yaml", trip_file.read_text(encoding="utf-8")) or {}
            except (OSError, ValueError):
                meta = {}
            trip_id = str(meta.get("id") or folder.name)
            days_dir = folder / "plan" / "days"
            days = sorted(path.stem for path in days_dir.glob("*.yaml")) if days_dir.is_dir() else []
            entries[trip_id] = dict(
                id=trip_id,
                title=meta.get("title"),
                start=str(meta["start"]) if meta.get("start") else (days[0] if days else None),
                end=str(meta["end"]) if meta.get("end") else (days[-1] if days else None),
                areas=list(meta.get("areas") or []),
                days=days,
                current=(trip_id == current_trip),
            )
    if current_trip:
        existing = entries.get(current_trip) or dict(
            id=current_trip, title=None, start=None, end=None, areas=[], days=[], current=True
        )
        if current_plan and (current_plan.get("id") in (None, current_trip)):
            days = [str(day["date"]) for day in current_plan.get("days") or [] if day.get("date")]
            existing = dict(
                id=current_trip,
                title=current_plan.get("title"),
                start=str(current_plan["start"]) if current_plan.get("start") else (days[0] if days else None),
                end=str(current_plan["end"]) if current_plan.get("end") else (days[-1] if days else None),
                areas=list(current_plan.get("areas") or []),
                days=days,
                current=True,
            )
        else:
            existing = dict(existing, current=True)
        entries[current_trip] = existing
    for trip_id, entry in entries.items():
        entry["current"] = (trip_id == current_trip)
    return sorted(entries.values(), key=lambda item: (item["start"] or item["id"], item["id"]))


def _trip_signals(entry: dict[str, Any]) -> dict[str, Any]:
    """Dates, months and canonical places belonging to one stored trip entry."""
    start = Date.fromisoformat(entry["start"]) if entry.get("start") else None
    end = Date.fromisoformat(entry["end"]) if entry.get("end") else start
    months: set[str] = set()
    if start and end:
        cur = Date(start.year, start.month, 1)
        limit = Date(end.year, end.month, 1)
        while cur <= limit:
            months.add(f"{cur:%Y-%m}")
            cur = Date(cur.year + (1 if cur.month == 12 else 0), (cur.month % 12) + 1, 1)
    for match in ISO_YM.finditer(entry["id"]):
        months.add(f"{int(match[1]):04d}-{int(match[2]):02d}")
    # Split trip slug separators so "2027-03-paris" yields "paris" cleanly.
    slug_words = re.sub(r"[-_.]+", " ", entry["id"])
    text = " ".join(filter(None, [slug_words, entry.get("title") or "", " ".join(entry.get("areas") or [])]))
    places = extract_places(text)
    md_days: set[tuple[int, int]] = set()
    if start and end and (end - start).days <= 62:
        cur = start
        while cur <= end:
            md_days.add((cur.month, cur.day))
            cur = Date.fromordinal(cur.toordinal() + 1)
    return dict(start=start, end=end, months=months, places=places, md_days=md_days)


def _md_gap(a: tuple[int, int], b: tuple[int, int]) -> int:
    da, db = Date(2028, a[0], a[1]), Date(2028, b[0], b[1])
    diff = abs((da - db).days)
    return min(diff, 366 - diff)


def _id_mentioned(trip_id: str, msg: dict[str, Any]) -> bool:
    if trip_id in msg["slugs"]:
        return True
    cleaned = msg.get("cleaned") or ""
    if not cleaned or trip_id not in cleaned:
        return False
    return bool(re.search(rf"(?<![0-9A-Za-z._-]){re.escape(trip_id)}(?![0-9A-Za-z._-])", cleaned))


def _score(msg: dict[str, Any], entry: dict[str, Any], trip_sig: dict[str, Any]) -> dict[str, Any]:
    """Compare message signals against one stored trip."""
    id_hit = _id_mentioned(entry["id"], msg)
    date_in_range = 0
    date_conflict = False
    if msg["dates"] and trip_sig["start"] and trip_sig["end"]:
        in_range = [d for d in msg["dates"] if trip_sig["start"] <= d <= trip_sig["end"]]
        date_in_range = len(in_range)
        if not in_range:
            # Explicit full date(s) outside this trip's [start, end]
            min_gap = min(
                min(abs((d - trip_sig["start"]).days), abs((d - trip_sig["end"]).days))
                for d in msg["dates"]
            )
            date_conflict = min_gap >= 2
    elif msg["dates"] and trip_sig["months"]:
        # Unplanned trip (only trip.yaml with YYYY-MM in its slug)
        if any(f"{d:%Y-%m}" in trip_sig["months"] for d in msg["dates"]):
            date_in_range = 0  # counted via month_hit below
        else:
            date_conflict = True
    elif msg["months"] and trip_sig["months"] and not (set(msg["months"]) & trip_sig["months"]):
        date_conflict = True

    md_hit = sum(1 for md in msg["md"] if md in trip_sig["md_days"])
    if msg["md"] and not msg["dates"] and not date_conflict:
        if trip_sig["md_days"] and not md_hit:
            min_md_gap = min(_md_gap(md, tmd) for md in msg["md"] for tmd in trip_sig["md_days"])
            if min_md_gap >= 2:
                date_conflict = True
        elif not trip_sig["md_days"] and trip_sig["months"]:
            trip_month_nums = {int(ym.split("-")[1]) for ym in trip_sig["months"]}
            md_hit = sum(1 for month, _ in msg["md"] if month in trip_month_nums)
            if not md_hit:
                date_conflict = True

    month_hit = len(set(msg["months"]) & trip_sig["months"])
    place_hits = len(set(msg["places"]) & set(trip_sig["places"]))

    # Clear match score tuple for ranking (higher is better)
    rank = (
        1 if id_hit else 0,
        1 if (date_in_range > 0 and place_hits > 0) else 0,
        date_in_range,
        1 if (md_hit > 0 and place_hits > 0) else 0,
        md_hit,
        1 if (month_hit > 0 and place_hits > 0) else 0,
        place_hits,
        month_hit,
    )
    matched = bool(id_hit or (not date_conflict and (date_in_range or md_hit or place_hits or month_hit)))
    return dict(
        id=entry["id"],
        id_hit=id_hit,
        date_in_range=date_in_range,
        md_hit=md_hit,
        month_hit=month_hit,
        place_hits=place_hits,
        date_conflict=date_conflict,
        matched=matched,
        rank=rank,
    )


def _has_signal(sig: dict[str, Any]) -> bool:
    return bool(sig["slugs"] or sig["dates"] or sig["md"] or sig["months"] or sig["places"])


def _explicit_switch_target(raw_text: str, cleaned: str) -> tuple[bool, str | None, str | None]:
    """Detect explicit trip-switch or save-into-trip phrasing and isolate the target clause after the verb so source
    cities in '从维也纳切回巴黎' / 'Switch from Vienna back to Paris' do not tie with or block the destination."""
    if not cleaned or EXPLICIT_NEW.search(raw_text):
        return False, None, None
    for kind, pattern in (("switch", SWITCH_VERB), ("return", RETURN_VERB), ("save", SAVE_INTO_VERB)):
        for match in pattern.finditer(cleaned):
            if NEGATE_BEFORE.search(cleaned[:match.start()]):
                continue
            after = cleaned[match.end():]
            first_clause = CLAUSE_BREAK.split(after, maxsplit=1)[0]
            if _has_signal(signals(first_clause)):
                return True, first_clause, after
            if _has_signal(signals(after)):
                return True, after, after
            if kind == "switch":
                before = cleaned[:match.start()]
                if _has_signal(signals(before)):
                    return True, before, before
                return True, None, None
    return False, None, None


def _reference_flags(text: str, *, is_fare: bool = False, explicit_switch: bool = False) -> tuple[bool, bool]:
    """Detect whether a conversational message mentions another trip only as a past/comparative reference while
    talking about the current trip (`is_current_comparison`), or carries a retrospective cue (`is_past_mention`) that
    should never trigger silent auto-switching. Never applied to fare claims or explicit switch requests."""
    if not text or is_fare or explicit_switch:
        return False, False
    is_current_comparison = bool(
        (CURRENT_ANCHOR.search(text) and PAST_REF.search(text))
        or CROSS_TRIP_COMPARE.search(text)
        or (PAST_STAY_ZH.search(text) and TRANSFER_CUE_ZH.search(text))
        or (PAST_EVAL_EN.search(text) and TRANSFER_CUE_EN.search(text))
    )
    is_past_mention = bool(PAST_MENTION.search(text))
    return is_current_comparison, is_past_mention


def format_list(trips: list[dict[str, Any]], language: str = "zh") -> str:
    """One-line human- and host-readable listing of stored trips."""
    parts = []
    for item in trips:
        span = f"{item['start']}..{item['end']}" if item.get("start") and item.get("end") else (item.get("start") or "")
        detail = "，".join(filter(None, [item.get("title"), span])) if language != "en" else ", ".join(filter(None, [item.get("title"), span]))
        mark = ("（当前）" if language != "en" else " (current)") if item.get("current") else ""
        parts.append(f"{item['id']}（{detail}）{mark}" if detail and language != "en" else
                     f"{item['id']} ({detail}){mark}" if detail else f"{item['id']}{mark}")
    return ("、".join(parts) if language != "en" else "; ".join(parts))


def _mentioned(sig: dict[str, Any]) -> dict[str, Any]:
    return dict(
        dates=[d.isoformat() for d in sig["dates"]],
        months=sig["months"],
        md=[f"{m:02d}-{d:02d}" for m, d in sig["md"]],
        places=sorted(set(sig["places"].values())),
    )


def match(
    trips: list[dict[str, Any]],
    current_trip: str | None,
    text: str | None,
    *,
    points: list[dict] | None = None,
    scenario: str = "plan",
    recent_matched_current: bool = False,
    language: str = "zh",
    strict_place: bool = False,
    is_fare: bool = False,
) -> dict[str, Any]:
    """Determine which trip in `trips` a message (or fare claim when `is_fare=True`) refers to.

    Returns `{status, current, target?, matched, mentioned, auto_switch, say}` where `status` is one of:
    - `current`: fits the current trip (or no conflicting signal).
    - `other`: uniquely matches another existing trip (`auto_switch=True` on explicit switch phrasing, exact trip ID,
      or non-retrospective date/month + place, never bare dates or retrospective references).
    - `none`: message names explicit dates/places that fit no stored trip (e.g. a Vienna stay while only Paris exists).
    - `ambiguous`: multiple trips match equally, an explicit switch has no target/ties, or a planning/saving message
      names no trip/date/place while multiple trips exist and the current trip was not recently matched.
    """
    if not trips:
        return dict(status="current", current=current_trip, matched=[], mentioned={}, auto_switch=False, say=None)

    raw_text = str(text or "")
    msg = signals(text, points)
    explicit_switch, switch_target, switch_after = (False, None, None) if is_fare else _explicit_switch_target(raw_text, msg["cleaned"])
    score_msg = signals(switch_target) if (explicit_switch and switch_target) else msg

    trip_sigs = {entry["id"]: _trip_signals(entry) for entry in trips}
    scores = {entry["id"]: _score(score_msg, entry, trip_sigs[entry["id"]]) for entry in trips}
    matched_ids = [tid for tid, s in scores.items() if s["matched"]]
    if explicit_switch and switch_after and switch_after != switch_target and len(matched_ids) > 1:
        best_rank = max(scores[tid]["rank"] for tid in matched_ids)
        if sum(1 for tid in matched_ids if scores[tid]["rank"] == best_rank) > 1:
            wider_msg = signals(switch_after)
            wider_scores = {entry["id"]: _score(wider_msg, entry, trip_sigs[entry["id"]]) for entry in trips}
            wider_matched = [tid for tid, s in wider_scores.items() if s["matched"]]
            if wider_matched:
                score_msg, scores, matched_ids = wider_msg, wider_scores, wider_matched

    mentioned = _mentioned(score_msg)
    cur_score = scores.get(current_trip) if current_trip else None
    cur_ts = trip_sigs.get(current_trip) if current_trip else None
    cur_has_identity = bool(cur_ts and (cur_ts["start"] or cur_ts["months"] or cur_ts["places"]))
    has_signal = _has_signal(score_msg)
    is_current_comparison, is_past_mention = _reference_flags(raw_text, is_fare=is_fare, explicit_switch=explicit_switch)
    listed = format_list(trips, language)
    en = language == "en"

    # 1. Any explicit match against stored trips?
    if matched_ids:
        best_rank = max(scores[tid]["rank"] for tid in matched_ids)
        winners = [tid for tid in matched_ids if scores[tid]["rank"] == best_rank]
        if len(winners) == 1:
            winner = winners[0]
            ws = scores[winner]
            if winner == current_trip:
                return dict(status="current", current=current_trip, target=current_trip, matched=[winner],
                            mentioned=mentioned, auto_switch=False, say=None)
            # Comparative/retrospective reference anchored to the current trip ("2027年3月在巴黎那次…这次找类似的",
            # "跟 2027-03-paris 那趟比，这次…"): keep the current trip active without nagging to switch.
            if current_trip and is_current_comparison:
                return dict(status="current", current=current_trip, target=current_trip, matched=[current_trip],
                            mentioned=mentioned, auto_switch=False, say=None)
            # Another single trip strictly won. Auto-switch on explicit switch phrasing, or clear non-retrospective
            # signals (exact trip ID, or full date/YYYY-MM + matching place) with zero hits on the current trip.
            cur_zero = (cur_score is None) or (
                cur_score["date_in_range"] == 0
                and cur_score["md_hit"] == 0
                and cur_score["place_hits"] == 0
                and not cur_score["id_hit"]
            )
            strong = bool(
                not is_past_mention
                and (
                    ws["id_hit"]
                    or (ws["date_in_range"] > 0 and ws["place_hits"] > 0)
                    or (ws["month_hit"] > 0 and ws["place_hits"] > 0)
                )
            )
            auto = bool(explicit_switch or (cur_zero and strong))
            say = (
                f"This message mentions existing trip {winner} (current is {current_trip}). Stored trips: {listed}. "
                f"If you mean to look up or save into {winner}, switch with turn(trip='{winner}') first; "
                f"if it is only a reference or comparison, stay on {current_trip}."
                if en else
                f"这条消息提到已有行程 {winner}（当前是 {current_trip}）。已有行程：{listed}。"
                f"如果确认要查或存进 {winner}，先用 turn(trip='{winner}') 切过去；如果只是顺带提及或对比，留在 {current_trip}。"
            )
            return dict(status="other", current=current_trip, target=winner, matched=[winner],
                        mentioned=mentioned, auto_switch=auto, say=say)

        # Tie between multiple trips (e.g. two Paris trips, message says "Paris" without date)
        if current_trip and is_current_comparison:
            return dict(status="current", current=current_trip, target=current_trip, matched=[current_trip],
                        mentioned=mentioned, auto_switch=False, say=None)
        if current_trip in winners and recent_matched_current and not score_msg["dates"] and not explicit_switch:
            return dict(status="current", current=current_trip, target=current_trip, matched=winners,
                        mentioned=mentioned, auto_switch=False, say=None)
        tied = format_list([item for item in trips if item["id"] in winners], language)
        say = (
            f"Multiple trips match ({tied}); current is {current_trip}. If the conversation makes it clear, call "
            f"turn(trip='<id>'); otherwise ask the user which trip to use instead of creating a new one."
            if en else
            f"有几趟行程都匹配（{tied}），当前是 {current_trip}。能从对话确定就调 turn(trip='<id>') 切过去；认不出先问用户存哪一趟，不要另建一趟。"
        )
        return dict(status="ambiguous", current=current_trip, matched=winners, mentioned=mentioned, auto_switch=False, say=say)

    # 2. No stored trip matched — check whether the message explicitly refers to a DIFFERENT date/place (status="none").
    # Only flag mismatch when the active trip has known dates/months/places (not a brand-new blank placeholder).
    if has_signal and cur_has_identity and not is_current_comparison:
        tables = _place_tables()
        any_conflict = any(s["date_conflict"] for s in scores.values())
        has_foreign_major_city = bool(
            (strict_place or is_fare)
            and cur_ts
            and cur_ts["places"]
            and any(
                key.startswith("city:") and (
                    tables["city_ranks"].get(key.removeprefix("city:"), 0.0) >= 0.04
                    or key.removeprefix("city:") in tables["curated_cities"]
                )
                for key in score_msg["places"]
            )
        )
        if (
            any_conflict
            or (score_msg["dates"] and score_msg["places"])
            or (score_msg["md"] and score_msg["places"])
            or (score_msg["months"] and score_msg["places"])
            or has_foreign_major_city
            or (explicit_switch and bool(score_msg["places"] or score_msg["slugs"]))
        ):
            when_parts = mentioned["dates"] or mentioned["months"] or mentioned["md"]
            about = "、".join(filter(None, [
                "、".join(mentioned["places"]),
                "、".join(when_parts),
            ])) if not en else ", ".join(filter(None, [
                ", ".join(mentioned["places"]),
                ", ".join(when_parts),
            ]))
            say = (
                f"Current trip is {current_trip}, which does not match {about}, and no stored trip matches ({listed}). "
                f"Answer and cite normally, but do not mix these records into {current_trip}; if the user wants to save "
                f"them into a trip, ask whether to open a new trip first, then call turn(new_trip='YYYY-MM-name')."
                if en else
                f"当前行程是 {current_trip}，和这条消息说的 {about} 对不上，仓库里也没有匹配的行程（已有：{listed}）。"
                f"先正常查价回答，不要把这趟的记录混进 {current_trip}；如果用户后面要存进行程，先问要不要新开一趟，再用 turn(new_trip='YYYY-MM-name') 开新行程。"
            )
            return dict(status="none", current=current_trip, matched=[], mentioned=mentioned, auto_switch=False, say=say)

    # 3. No date/place/id signal in the message: ask when explicitly switching with no target, or saving/planning with
    # 2+ trips and no recent match on current.
    if len(trips) >= 2 and ((explicit_switch and not switch_target) or (scenario in ("plan", "replan") and not recent_matched_current)):
        say = (
            f"This repository holds {len(trips)} trips: {listed}. This message does not say which trip to save into: "
            f"if the conversation makes it clear, switch with turn(trip='<id>') first (or keep {current_trip} if it fits); "
            f"if unsure, ask the user which trip to save into (listing them) instead of creating a new trip."
            if en else
            f"仓库里有 {len(trips)} 趟行程：{listed}。这条消息没说明要存进哪一趟：能从前文确定是哪一趟就先调 turn(trip='<id>') 切过去再存"
            f"（已在那趟就直接存）；认不出时先问用户存进哪一趟（列出这几趟），不要直接另建一趟。"
        )
        return dict(status="ambiguous", current=current_trip, matched=[], mentioned=mentioned, auto_switch=False, say=say)

    return dict(status="current", current=current_trip, target=current_trip, matched=[current_trip] if current_trip else [],
                mentioned=mentioned, auto_switch=False, say=None)


def overlap(trips: list[dict[str, Any]], new_id: str, text: str | None = None) -> list[dict[str, Any]]:
    """Existing trips that strongly overlap a proposed non-existent `new_id` (same YYYY-MM and shared canonical place,
    or a month-less slug sharing a canonical place with no conflicting date in `text`), unless `text` explicitly asks
    to create a new/separate trip."""
    if not trips or EXPLICIT_NEW.search(str(text or "")):
        return []
    slug_text = re.sub(r"[-_.]+", " ", new_id)
    new_months = {f"{int(m[1]):04d}-{int(m[2]):02d}" for m in ISO_YM.finditer(new_id)}
    new_places = set(extract_places(slug_text))
    if not new_places:
        return []
    msg = signals(text)
    hits = []
    for entry in trips:
        if entry["id"] == new_id:
            continue
        ts = _trip_signals(entry)
        shared_places = new_places & set(ts["places"])
        if not shared_places:
            continue
        shared_months = new_months & ts["months"]
        if shared_months:
            hits.append(entry)
        elif not new_months and not _score(msg, entry, ts)["date_conflict"]:
            hits.append(entry)
    return hits


def fare_fits_trip(claim: str | None, entry: dict[str, Any]) -> bool:
    """Whether an unattached session fare's claim fits a newly opened or switched-to trip `entry`."""
    if not claim or not entry:
        return False
    msg = signals(claim)
    ts = _trip_signals(entry)
    scored = _score(msg, entry, ts)
    if scored["date_conflict"]:
        return False
    return bool(scored["date_in_range"] or scored["md_hit"] or scored["place_hits"] or scored["month_hit"])


def switched_say(old_trip: str | None, new_trip: str, trips: list[dict[str, Any]], language: str = "zh") -> str:
    listed = format_list(trips, language)
    if language == "en":
        return f"Switched active trip from {old_trip} to {new_trip} because this message matches {new_trip}. Stored trips: {listed}."
    return f"已按这条消息自动从 {old_trip} 切到已有行程 {new_trip}。仓库里的行程：{listed}。"
