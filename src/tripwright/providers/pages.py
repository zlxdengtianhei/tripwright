"""One fetch of a web page to see whether a quoted sentence is on it (A5 web evidence), plus deterministic
opening-hours/price excerpting and date compatibility checks for Route A (PR #48).

The host reads rules, opening hours and events on the web and records them with the sentence it read. With network,
the service may fetch the page once and say whether that sentence is there: `true`, `false`, or `unchecked` with the
reason (no network, a page that needs scripts, a PDF). Only http and https to public addresses; private, loopback and
link-local addresses are refused, redirects included, so a remote service cannot be pointed at its own network.
"""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from dataclasses import dataclass
from datetime import date as Date
import re
import unicodedata
from html.parser import HTMLParser
from urllib.parse import urljoin, urlsplit

import httpx

from .common import user_agent
from .public_fetch import NO_ANSWER, Pinned, pin_public_address


class PageUnavailable(Exception):
    """The page could not be read; `reason` is shown with `quote_found: unchecked`."""

    def __init__(self, reason: str):
        super().__init__(reason)
        self.reason = reason


@dataclass(frozen=True)
class FetchedPage:
    """One fetched HTML or text page with its extracted visible text, same-page links, and JS-only signal."""

    url: str
    final_url: str
    text: str
    links: tuple[tuple[str, str], ...] = ()
    js_only: bool = False


def public_url(url: str) -> tuple[str, int]:
    parts = urlsplit(url)
    if parts.scheme not in ("http", "https") or not parts.hostname:
        raise ValueError("must be an http or https address with a host")
    try:
        port = parts.port
    except ValueError:
        raise ValueError("must use a valid port (only ports 80 and 443 are permitted)") from None
    resolved = port if port is not None else (443 if parts.scheme == "https" else 80)
    if resolved not in (80, 443):
        raise ValueError(f"port {resolved} is not allowed; only ports 80 and 443 are permitted")
    return parts.hostname, resolved


_OTA_OR_AGGREGATOR_HOSTS = (
    "booking.com", "skyscanner.", "trivago.", "airbnb.", "expedia.", "omio.", "flixbus.",
    "kiwi.", "google.", "goo.gl", "maps.apple.", "tripadvisor.", "viator.", "getyourguide.",
    "klook.", "wikipedia.org", "openstreetmap.org", "hotels.com", "agoda.com", "hostelworld.com",
    "vio.com", "kayak.", "momondo.", "virail.", "priceline.", "lastminute.", "super.com",
)
_DYNAMIC_SEARCH_PARAMS = frozenset({
    "checkin", "checkout", "check_in", "check_out", "outbounddate", "inbounddate",
    "depart", "departure", "return", "returndate", "adults", "passengers", "rooms", "group_adults",
})


def is_aggregator_host(url_or_host: str) -> bool:
    """Whether `url_or_host` belongs to an OTA, fare aggregator, map, or encyclopedia domain (D-14)."""
    raw = str(url_or_host or "").strip()
    if "://" in raw:
        host = (urlsplit(raw).hostname or "").lower()
    else:
        host = raw.split("/", 1)[0].split(":", 1)[0].lower()
    host = host.removeprefix("www.")
    if not host:
        return False
    return any(
        host == bad.rstrip(".")
        or host.endswith("." + bad.rstrip("."))
        or (bad.endswith(".") and (host.startswith(bad) or f".{bad}" in host))
        for bad in _OTA_OR_AGGREGATOR_HOSTS
    )


def is_fare_results_url(url: str | None) -> bool:
    """Whether a `type='fare'` URL is a dynamic search-results / OTA page the service must not fetch (D-14, W-01)."""
    if not url:
        return True
    if is_aggregator_host(url):
        return True
    query = urlsplit(url).query
    if query:
        keys = {part.split("=", 1)[0].strip().lower() for part in query.split("&") if part}
        if keys & _DYNAMIC_SEARCH_PARAMS:
            return True
    return False


async def _public_addresses(url: str) -> list[Pinned]:
    try:
        return await asyncio.to_thread(pin_public_address, httpx.URL(url))
    except ValueError as error:
        problem = "is not a public address" if "public" in str(error) else "does not resolve"
        raise PageUnavailable(f"{urlsplit(url).hostname} {problem}; the page was not fetched") from None


class Text(HTMLParser):
    SKIP = {"script", "style", "noscript", "template", "svg"}

    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.parts: list[str] = []
        self.skipping = 0

    def handle_starttag(self, tag, attrs):
        if tag in self.SKIP:
            self.skipping += 1

    def handle_endtag(self, tag):
        if tag in self.SKIP and self.skipping:
            self.skipping -= 1

    def handle_data(self, data):
        if not self.skipping:
            self.parts.append(data)


class _PageContent(Text):
    """HTML text extractor that also collects anchor links and script/noscript hints for JS-only detection."""

    def __init__(self):
        super().__init__()
        self.links: list[tuple[str, str]] = []
        self._href: str | None = None
        self._anchor: list[str] = []
        self.script_count = 0
        self.noscript_parts: list[str] = []
        self._in_noscript = 0

    def handle_starttag(self, tag, attrs):
        if tag == "script":
            self.script_count += 1
        elif tag == "noscript":
            self._in_noscript += 1
        elif tag == "a" and not self.skipping:
            href = dict(attrs).get("href")
            if href:
                self._href = href.strip()
                self._anchor = []
        super().handle_starttag(tag, attrs)

    def handle_endtag(self, tag):
        if tag == "noscript" and self._in_noscript:
            self._in_noscript -= 1
        elif tag == "a" and self._href is not None:
            label = re.sub(r"\s+", " ", "".join(self._anchor)).strip()
            self.links.append((self._href, label))
            self._href = None
            self._anchor = []
        super().handle_endtag(tag)

    def handle_data(self, data):
        if self._in_noscript:
            self.noscript_parts.append(data)
        if not self.skipping:
            self.parts.append(data)
            if self._href is not None:
                self._anchor.append(data)


def page_text(body: str, content_type: str) -> str:
    if "html" not in content_type:
        return body
    parser = Text()
    parser.feed(body)
    parser.close()
    return " ".join(parser.parts)


_JS_NEEDED_RE = re.compile(r"enable\s+javascript|javascript\s+(?:is\s+)?required|requires\s+javascript|ohne\s+javascript", re.I)


def parse_page(url: str, body: str, content_type: str, *, final_url: str | None = None) -> FetchedPage:
    """Parse raw HTML/text into a FetchedPage with visible text, links, and JS-only shell detection."""
    resolved = final_url or url
    if "html" not in content_type:
        return FetchedPage(url=url, final_url=resolved, text=body, links=(), js_only=False)
    parser = _PageContent()
    parser.feed(body)
    parser.close()
    visible = " ".join(parser.parts)
    compact = re.sub(r"\s+", " ", visible).strip()
    noscript = " ".join(parser.noscript_parts)
    js_only = (
        len(compact) < 80
        and (parser.script_count > 0 or bool(_JS_NEEDED_RE.search(noscript)) or bool(_JS_NEEDED_RE.search(body)))
    )
    return FetchedPage(url=url, final_url=resolved, text=visible, links=tuple(parser.links), js_only=js_only)


SAME = str.maketrans({"‘": "'", "’": "'", "‚": "'", "“": '"', "”": '"', "„": '"',
                      "–": "-", "—": "-", "−": "-", " ": " ", " ": " "})


def plain(text: str) -> str:
    """Text compared loosely: compatible forms, case, typographic quotes and dashes, and runs of spaces are the same."""
    return re.sub(r"\s+", " ", unicodedata.normalize("NFKC", text).translate(SAME).casefold()).strip()


def _plain_lines(text: str) -> str:
    """Keep clause boundaries on plain-text pages while normalizing each line like plain()."""
    text = unicodedata.normalize("NFKC", text).translate(SAME).casefold()
    text = text.replace("\r\n", "\n").replace("\r", "\n")
    return "\n".join(line.strip() for line in re.sub(r"[ \t\f\v]+", " ", text).split("\n"))


_CLOCK_RE = re.compile(r"\b\d{1,2}[:.]\d{2}\b")
_TABLE_SEP_RE = re.compile(r"[:;|\n]")


def _normalize_ranges(text: str) -> str:
    """Collapse spaces around hyphens inside time/weekday ranges (e.g. '08:00 - 23:00' <-> '08:00-23:00')."""
    return re.sub(r"(\w)\s*-\s*(\w)", r"\1-\2", text)


_QUOTE_TOKEN_RE = re.compile(r"\b\d{1,2}[:.]\d{2}\b|\b\d+\b|[^\W\d_]{2,}", re.UNICODE)


_CLAUSE_BREAK_RE = re.compile(r"(?:(?<!\d)\.(?!\d)|(?<=:\d\d)\.(?=\s|$)|[;!?\n|。；！？,，])")
_CLOSED = {
    "closed", "suspended", "geschlossen", "ruhetag", "ruhetage", "ferme", "fermee", "fermes", "fermees",
    "chiuso", "chiusa", "chiusi", "chiuse", "stangt", "stangd", "stangda",
    "lukket", "stengt", "cerrado", "cerrada", "cerrados", "cerradas", "gesloten",
}
_NEG_OR_CLOSED = _CLOSED | {
    "not", "no", "never", "except", "without", "unavailable",
    "nicht", "kein", "keine", "keinen", "keinem", "keiner", "keines", "ausser",
    "sauf", "pas", "non", "inte", "ej",
}
_CJK_CLOSURES = ("闭馆", "休馆", "不开放", "不营业", "停业", "暂停开放", "暂停营业",
                 "定休", "休業", "休館", "閉館", "公休", "闭园", "歇业", "停运")


def _in_words(token: str, words: set[str]) -> bool:
    """Match whole words, except where a single token can contain a whole CJK phrase."""
    folded = "".join(c for c in unicodedata.normalize("NFKD", token) if not unicodedata.combining(c)).casefold()
    return folded in words or any(word in token for word in _CJK_CLOSURES)


def _is_neg_or_closed(token: str) -> bool:
    return _in_words(token, _NEG_OR_CLOSED)


def closure_notice(quote: str) -> bool:
    """Whether a page's sentence announces a closure and gives no opening times: a fact of its own, never opening hours."""
    return not find_time_ranges(quote or "") and any(_in_words(token, _CLOSED) for token in _QUOTE_TOKEN_RE.findall(quote or ""))


def _elided_from(wanted: list[str], tokens: list[str], start: int) -> bool:
    """Dropping a clock time or closure can attach a later range to the wrong day."""
    position = start
    for item in wanted:
        while position < len(tokens) and tokens[position] != item:
            if _CLOCK_RE.fullmatch(tokens[position]) or _is_neg_or_closed(tokens[position]):
                return False
            position += 1
        if position == len(tokens):
            return False
        position += 1
    return True


def _negated_prefix(text: str, start: int) -> bool:
    prefix = text[max(0, start - 80):start]
    clause = _CLAUSE_BREAK_RE.split(prefix)[-1]
    return any(_is_neg_or_closed(t) for t in _QUOTE_TOKEN_RE.findall(clause))


def _literal_hours_match(quote: str, text: str) -> bool:
    # Let spaces in the quote span line wraps, but inspect the prefix on the original lines.
    # A later occurrence can be valid even when the first one was an exception.
    pattern = r"\s+".join(map(re.escape, quote.split(" ")))
    return any(not _negated_prefix(text, m.start()) for m in re.finditer(rf"(?={pattern})", text))


def _table_quote_on(pq: str, pt: str) -> bool:
    """Match an opening-hours quote that leaves out words between table/column cells.

    HTML tables and multi-column layouts flatten into runs like 'Climbing: Bistro: Warm kitchen: Mo - So: 9.00 to
    22.00', so a host quoting 'Climbing: Mo - So: 9.00 to 22.00' misses a strict substring check. Only enabled when
    the quote carries a cell separator and clock times. The quote must be the page's own words with some left out,
    the way a quotation uses an ellipsis: every word, number and time in the page's order, within one compact
    window, no time or negation skipped. A quote that reorders the page (swapped ranges or weekdays, a label moved), adds a
    word, changes or reverses a time, or skips a time to join a label to another range returns False
    (pr45-review R3: the earlier bag-of-tokens check let swapped ranges and an added word through). A host whose
    quote misses gets `page_excerpt` and copies the page's own words.
    """
    if not _TABLE_SEP_RE.search(pq) or not _CLOCK_RE.search(pq):
        return False
    wanted = _QUOTE_TOKEN_RE.findall(pq)
    window_span = max(320, len(pq) + 180)
    found = list(_QUOTE_TOKEN_RE.finditer(pt))
    tokens = [match.group() for match in found]
    for start, match in enumerate(found):
        if tokens[start] != wanted[0]:
            continue
        # A match starting at "Sundays" can still drop "Not open on" in the same clause.
        if not _is_neg_or_closed(wanted[0]) and _negated_prefix(pt, match.start()):
            continue
        span = [token for token, seen in zip(tokens[start:], found[start:]) if seen.start() - match.start() <= window_span]
        if _elided_from(wanted, span, 0):
            return True
    return False


def quote_on(quote: str, text: str) -> bool:
    pq = plain(quote)
    if not pq:
        return False
    pt = plain(text)
    if not _CLOCK_RE.search(pq):
        return pq in pt or _normalize_ranges(pq) in _normalize_ranges(pt)

    pt_lines = _plain_lines(text)
    starts_closed = _is_neg_or_closed(_QUOTE_TOKEN_RE.search(pq).group())
    if pq in pt:
        return starts_closed or _literal_hours_match(pq, pt_lines)
    normalized = _normalize_ranges(pq)
    if normalized in _normalize_ranges(pt):
        return starts_closed or _literal_hours_match(normalized, _normalize_ranges(pt_lines))
    return _table_quote_on(pq, pt_lines)


# --- Clock-time, date/season/weekday, and opening-hours / ticket-price extraction (Route A, PR #48) -----------------

_CURRENCY_BEFORE_RE = re.compile(r"(?:€|\$|£|\b(?:eur|chf|usd|gbp|sek|nok|dkk|fr\.?))\s*$", re.I)
_CURRENCY_AFTER_RE = re.compile(r"^\s*(?:€|\$|£|\b(?:eur|chf|usd|gbp|sek|nok|dkk|fr\.?)\b)", re.I)
_DATE_STAMP_BEFORE_RE = re.compile(r"\b\d{4}-\d{2}-\d{2}\s+$")
_CLOCK_ANY_RE = re.compile(
    r"(?<![\d.])(?P<h>\d{1,2})(?:(?P<sep>[:.])(?P<m>\d{2}))?(?P<mer>\s*(?:a\.?m\.?|p\.?m\.?))?(?!\d)",
    re.I,
)
_BARE_UHR_RANGE_RE = re.compile(
    r"\b(?P<h1>\d{1,2})\s*(?:-|–|—|bis|to)\s*(?P<h2>\d{1,2})\s*uhr\b",
    re.I,
)
_RANGE_SEP_RE = re.compile(r"^\s*(?:uhr\s*)?(?:-|–|—|to|bis)\s*$", re.I)


def _clock_key(clock: str) -> str:
    """A clock time as hours:minutes without a leading zero, so 09:00, 9:00 and 9.00 are one time."""
    hours, minutes = re.split(r"[:.]", clock)
    return f"{int(hours)}:{minutes}"


def _format_clock(hour: int, minute: int, meridiem: str | None) -> str | None:
    if minute < 0 or minute > 59:
        return None
    if meridiem:
        mer = meridiem.lower().replace(".", "").strip()
        if hour < 1 or hour > 12:
            return None
        if mer == "pm" and hour != 12:
            hour += 12
        elif mer == "am" and hour == 12:
            hour = 0
    else:
        if hour < 0 or hour > 24 or (hour == 24 and minute != 0):
            return None
    return f"{hour}:{minute:02d}"


def extract_clock_matches(text: str) -> list[tuple[int, int, str]]:
    """Return [(start, end, normalized 'H:MM'), ...] for real clock times in `text`, excluding currency decimals
    ('17.00 EUR'), dotted dates ('20.11.2026'), and weather timestamps ('2026-12-16 06:00 - Innsbruck')."""
    if not text:
        return []
    found: list[tuple[int, int, str]] = []
    seen_spans: list[tuple[int, int]] = []
    for match in _CLOCK_ANY_RE.finditer(text):
        sep = match.group("sep")
        mer = match.group("mer")
        if sep is None and not mer:
            continue  # bare integer without :MM/.MM or a.m./p.m. is not a clock time
        start, end = match.span()
        before = text[max(0, start - 14):start]
        after = text[end:min(len(text), end + 14)]
        if sep == ".":
            # Exclude currency amounts (17.00 EUR / € 17.00) and dotted dates (20.11.2026 / 24.12.)
            if _CURRENCY_BEFORE_RE.search(before) or _CURRENCY_AFTER_RE.search(after):
                continue
            if after.startswith(".") or before.endswith("."):
                continue
            # Also exclude standalone decimal numbers with units like "3.5 t" or "1.800 m"
            if re.match(r"^\s*(?:km|m|kg|t|%|°)\b", after, re.I):
                continue
        if sep == ":":
            if _DATE_STAMP_BEFORE_RE.search(before):
                continue
        hour = int(match.group("h"))
        minute = int(match.group("m")) if match.group("m") is not None else 0
        key = _format_clock(hour, minute, mer)
        if key is None:
            continue
        found.append((start, end, key))
        seen_spans.append((start, end))
    for match in _BARE_UHR_RANGE_RE.finditer(text):
        s1, e1 = match.span("h1")
        s2, e2 = match.span("h2")
        if any(not (e1 <= a or s1 >= b) for a, b in seen_spans):
            continue
        k1 = _format_clock(int(match.group("h1")), 0, None)
        k2 = _format_clock(int(match.group("h2")), 0, None)
        if k1 and k2:
            found.append((s1, e1, k1))
            found.append((s2, e2, k2))
    found.sort(key=lambda item: item[0])
    return found


def extract_clock_keys(text: str) -> set[str]:
    return {key for _, _, key in extract_clock_matches(text)}


def find_time_ranges(text: str) -> list[tuple[int, int, str, str]]:
    """Explicit opening-hours time ranges '<start> -|to|bis <end>' in `text`."""
    matches = extract_clock_matches(text)
    ranges: list[tuple[int, int, str, str]] = []
    idx = 0
    while idx + 1 < len(matches):
        s1, e1, k1 = matches[idx]
        s2, e2, k2 = matches[idx + 1]
        between = text[e1:s2]
        if _RANGE_SEP_RE.match(between):
            ranges.append((s1, e2, k1, k2))
            idx += 2
            continue
        idx += 1
    return ranges


_MONTH_MAP = {
    "jan": 1, "january": 1, "januar": 1, "jänner": 1, "jaenner": 1,
    "feb": 2, "february": 2, "februar": 2,
    "mar": 3, "march": 3, "märz": 3, "maerz": 3, "mär": 3,
    "apr": 4, "april": 4,
    "may": 5, "mai": 5,
    "jun": 6, "june": 6, "juni": 6,
    "jul": 7, "july": 7, "juli": 7,
    "aug": 8, "august": 8,
    "sep": 9, "sept": 9, "september": 9,
    "oct": 10, "october": 10, "okt": 10, "oktober": 10,
    "nov": 11, "november": 11,
    "dec": 12, "december": 12, "dez": 12, "dezember": 12,
}
_MONTH_NAMES = "|".join(sorted(_MONTH_MAP, key=len, reverse=True))
_MONTH_DAYS = {1: 31, 2: 29, 3: 31, 4: 30, 5: 31, 6: 30, 7: 31, 8: 31, 9: 30, 10: 31, 11: 30, 12: 31}

# Date range patterns (month-day or DD.MM.[YYYY])
_NUM_DATE_RANGE_RE = re.compile(
    r"\b(?P<d1>\d{1,2})\.(?P<m1>\d{1,2})\.(?P<y1>\d{2,4})?(?!\d)\s*(?:-|–|—|to|bis)\s*"
    r"(?P<d2>\d{1,2})\.(?P<m2>\d{1,2})\.(?P<y2>\d{2,4})?(?!\d)",
    re.I,
)
_EN_DATE_RANGE_RE = re.compile(
    rf"\b(?P<m1>{_MONTH_NAMES})\.?\s*(?P<d1>\d{{1,2}})?(?:,?\s*(?P<y1>\d{{4}}))?\s*(?:-|–|—|to|bis|up to and including)\s*"
    rf"(?:(?:monday|tuesday|wednesday|thursday|friday|saturday|sunday|montag|dienstag|mittwoch|donnerstag|freitag|samstag|sonntag),?\s*)?"
    rf"(?P<m2>{_MONTH_NAMES})\.?\s*(?P<d2>\d{{1,2}})?(?:,?\s*(?P<y2>\d{{4}}))?\b",
    re.I,
)
_DE_DATE_RANGE_RE = re.compile(
    rf"\b(?P<d1>\d{{1,2}})\.\s*(?P<m1>{_MONTH_NAMES})\.?(?:\s*(?P<y1>\d{{4}}))?\s*(?:-|–|—|to|bis)\s*"
    rf"(?:voraussichtlich\s+)?(?:(?:montag|dienstag|mittwoch|donnerstag|freitag|samstag|sonntag),?\s*)?"
    rf"(?P<d2>\d{{1,2}})\.\s*(?P<m2>{_MONTH_NAMES})\.?(?:\s*(?P<y2>\d{{4}}))?\b",
    re.I,
)
_SINGLE_EN_DATE_RE = re.compile(rf"\b(?P<m>{_MONTH_NAMES})\.?\s+(?P<d>\d{{1,2}})(?:,?\s*(?P<y>\d{{4}}))?\b", re.I)
_SINGLE_DE_DATE_RE = re.compile(rf"\b(?P<d>\d{{1,2}})\.\s*(?P<m>{_MONTH_NAMES})\.?(?:\s*(?P<y>\d{{4}}))?\b", re.I)
_SINGLE_NUM_DATE_RE = re.compile(r"\b(?P<d>\d{1,2})\.(?P<m>\d{1,2})\.(?P<y>\d{4})\b")
# A bare single day in d.m. shape comes in three positions: "am 24.12.", "24.12.:" and sentence-start or mid-sentence
# "24.12. geöffnet …" / "24.12. von 9.00 …" / "24.12. 9.00 – 16.00" (the PR #49 judge's leftover case).
# To keep sentence-ending clocks like "9.00 – 16.05. Geöffnet" or "12.50 – 15.00 EUR" from reading as dates,
# `_extract_date_spans` also skips any bare branch-3 match that overlaps a clock range or follows a range separator / currency.
_CLOCK_RANGE_SPAN_RE = re.compile(r"\b\d{1,2}[.:]\d{2}\s*(?:-|–|—|bis|to)\s*\d{1,2}[.:]\d{2}\b", re.I)
_BEFORE_BARE_DATE_BLOCK_RE = re.compile(r"(?:-|–|—|\bbis|\bto|€|\$|\bEUR|\bCHF|\bNOK|\bSEK|\bUSD|\bum)\s*$", re.I)
_AFTER_BARE_DATE_BLOCK_RE = re.compile(r"^\s*(?:Uhr\b|h\b|a\.?m\.?\b|p\.?m\.?\b|EUR\b|€|CHF\b|NOK\b|SEK\b|USD\b|\$)", re.I)
_SINGLE_DM_DATE_RE = re.compile(
    r"(?:\bam\s+(?P<d1>\d{1,2})\.(?P<m1>\d{1,2})\.(?!\d)|\b(?P<d2>\d{1,2})\.(?P<m2>\d{1,2})\.(?=\s*:)|"
    r"\b(?P<d3>\d{1,2})\.(?P<m3>\d{1,2})\."
    r"(?=\s+(?:geöffnet|geoeffnet|geschlossen|öffnungszeiten|betrieb|fahrplan|open\b|closed\b|"
    r"täglich|taeglich|von\b|ab\b|nur\b|\d{1,2}[.:]\d{2}\s*(?:-|–|—|bis|to)\s*\d{1,2}[.:]\d{2})))",
    re.I,
)
_HOLIDAY_DM_RE = re.compile(r"\b(?P<d1>\d{1,2})\.\s*(?:&|und)\s*(?P<d2>\d{1,2})\.\s*(?P<m>\d{1,2})\.")

_WEEKDAY_MAP = {
    "mo": 0, "mon": 0, "monday": 0, "montag": 0,
    "tu": 1, "tue": 1, "tues": 1, "tuesday": 1, "di": 1, "dienstag": 1,
    "we": 2, "wed": 2, "wednesday": 2, "mi": 2, "mittwoch": 2,
    "th": 3, "thu": 3, "thur": 3, "thurs": 3, "thursday": 3, "do": 3, "donnerstag": 3,
    "fr": 4, "fri": 4, "friday": 4, "freitag": 4,
    "sa": 5, "sat": 5, "saturday": 5, "samstag": 5,
    "su": 6, "sun": 6, "sunday": 6, "so": 6, "sonntag": 6,
}
# Avoid ambiguous short forms such as mar, dim, man and son in ordinary prose, and keep pure ASCII three-letter
# abbreviations out of standalone matching: dom (cathedral), tor (gate), mer (sea), ons (add-ons), vie (life) are
# ordinary venue names and words. Standalone matching uses full names and accented unambiguous abbreviations only.
for _day, _names in enumerate((
    "lundi lunedì lunedi måndag mandag måndagar mandagar mån lunes maandag",
    "mardi martedì martedi tisdag tisdagar martes dinsdag",
    "mercredi mercoledì mercoledi onsdag onsdagar miércoles miercoles mié woensdag",
    "jeudi giovedì giovedi torsdag torsdagar jueves donderdag",
    "vendredi venerdì venerdi fredag fredagar viernes vrijdag",
    "samedi sabato lördag lordag lördagar lordagar lör sábado sabado sáb zaterdag",
    "dimanche domenica söndag sondag söndagar sondagar sön domingo zondag",
)):
    _WEEKDAY_MAP.update(dict.fromkeys(_names.split(), _day))
# Pure ASCII three-letter abbreviations are allowed only at both ends of an explicit weekday range (lun-sam).
_RANGE_WEEKDAY_MAP = dict(_WEEKDAY_MAP)
for _day, _names in enumerate((
    "lun",
    "tis",
    "mer ons",
    "jeu tor jue",
    "ven fre vie",
    "sam sab",
    "dom",
)):
    _RANGE_WEEKDAY_MAP.update(dict.fromkeys(_names.split(), _day))
_WD_NAMES = "|".join(sorted(_WEEKDAY_MAP, key=len, reverse=True))
_WD_RANGE_NAMES = "|".join(sorted(_RANGE_WEEKDAY_MAP, key=len, reverse=True))
_WD_RANGE_RE = re.compile(
    rf"\b(?P<w1>{_WD_RANGE_NAMES})(?:\s*[-–—]\s*|\s+(?:to|bis|au|à|a|al|till|tot)\s+)(?P<w2>{_WD_RANGE_NAMES})\b", re.I)
_WD_SINGLE_RE = re.compile(rf"\b(?P<w>{_WD_NAMES})s?\b", re.I)
_CJK_DAYS = dict(zip("一二三四五六日天", (0, 1, 2, 3, 4, 5, 6, 6)))
_CJK_WEEKDAY_RE = re.compile(
    r"(?:周|星期|礼拜)([一二三四五六日天])(?:\s*[至到–—-]\s*(?:周|星期|礼拜)?([一二三四五六日天]))?")
_DAILY_RE = re.compile(
    r"\b(?:daily|every\s*day|all\s*days|täglich|taeglich|jeden\s*tag|7\s*days|tous\s+les\s+jours|"
    r"tutti\s+i\s+giorni|dagligen|todos\s+los\s+d[ií]as|dagelijks)\b|每[天日]", re.I)
_WEEKDAYS_WORD_RE = re.compile(r"\b(?:weekdays?|week\s+days?|wochentags?)\b", re.I)
_WEEKENDS_WORD_RE = re.compile(r"\b(?:weekends?|wochenenden?)\b", re.I)
_CLOSED_TERM = (
    r"\b(?:not\s+open|closed|except|geschlossen|nicht\s+ge(?:ö|oe)ffnet|ruhetag|zu|außer|ausser|"
    r"ferm[ée]e?s?|sauf|chius[oiae]|st[äa]ng(?:t|da?)|cerrad[oa]|gesloten)\b"
)
_CLOSED_BEFORE_RE = re.compile(
    rf"{_CLOSED_TERM}\s*:?\s*(?:(?:on|am|an|le|les|la|il|i|el|los|på|op|de|del)\s+)?$", re.I)
_CLOSED_AFTER_RE = re.compile(
    rf"^\s*:?\s*(?:(?:is|ist|est|è|är|está)\s+)?{_CLOSED_TERM}", re.I)
_WD_BREAK_RE = re.compile(r"[.;!?\n|。；！？,，]")
_CLOSED_CLAUSE_RE = re.compile(r"\b(?:closed\s+during|ist\s+.*geschlossen|will\s+be\s+closed|heiliger\s+abend\s+geschlossen)\b", re.I)
_EXCEPTION_RE = re.compile(
    r"\b(?:special\s+holiday|spezielle\s+öffnungszeiten|weihnachtsfeiertag|christmas|heilig(?:er\s+)?abend|"
    r"new\s+year|neujahr|silvester|maintenance|revision|ausgenommen|provided\s+that|nur\s+wenn|only\b)\b",
    re.I,
)
_NOISE_HOURS_CONTEXT_RE = re.compile(
    r"\b(?:parkgebühren|parkzeiten?|parkschein|parkdauer|"
    r"parking\s+(?:fee|fees|rates?|cost|charge|permit|rules?|management|hours|times)|"
    r"wohnmobile?|motorhomes?|busse\s+(?:über|zahlen)|buses\s+(?:over|pay)|"
    r"telefonisch|hotline|erreichbar|call\s+us|telephone|verstoß)\b",
    re.I,
)
_HOURS_CONTEXT_RE = re.compile(
    r"\b(?:opening\s*(?:hours|times)|hours\s+of\s+operation|operating\s+hours|regular\s+hours|"
    r"(?:winter|summer|sommer)\s*(?:hours|season|saison|betrieb)|"
    r"öffnungszeiten|betriebszeiten|bahnbetrieb|timetable|fahrplan|geöffnet|open|"
    r"daily|every\s*day|all\s*days|täglich|taeglich|jeden\s*tag|7\s*days|"
    r"weekdays?|wochentags?|weekends?|wochenenden?|"
    r"last\s+ascent|letzte\s+berg|letzte\s+talfahrt|"
    r"klettern|bouldern|boulder|climbing|cable\s+car|seilbahn|bergbahn|"
    r"january|february|march|april|may|june|july|august|september|october|november|december|"
    r"jänner|januar|februar|märz|mai|juni|juli|oktober|dezember)\b",
    re.I,
)


def has_hours_context(text: str) -> bool:
    """Whether `text` carries explicit opening-hours context (hours/schedule keywords, weekday schedule,
    or an explicit date/season span), independent of raw clock times."""
    if not text:
        return False
    if _HOURS_CONTEXT_RE.search(text):
        return True
    open_wd, closed_wd = _extract_weekdays(text)
    if open_wd or closed_wd:
        return True
    return bool(_extract_date_spans(text))


_SEASON_BANNER_RE = re.compile(
    r"\b(?:winter|summer|sommer|spring|autumn|fall)\s*(?:season|saison)?\s*:?\s*"
    r"(?P<d1>\d{1,2})\.(?P<m1>\d{1,2})\.(?P<y1>\d{2,4})?(?!\d)\s*(?:-|–|—|to|bis)\s*"
    r"(?P<d2>\d{1,2})\.(?P<m2>\d{1,2})\.(?P<y2>\d{2,4})?(?!\d)",
    re.I,
)


def _norm_year(y: str | None) -> int | None:
    if not y:
        return None
    val = int(y)
    return 2000 + val if val < 100 else val


def _extract_date_spans(text: str) -> list[tuple[tuple[int | None, int, int], tuple[int | None, int, int], int, int]]:
    """Return [((y1, m1, d1), (y2, m2, d2), start, end), ...] for date ranges and single dates in `text`."""
    spans: list[tuple[tuple[int | None, int, int], tuple[int | None, int, int], int, int]] = []
    used: list[tuple[int, int]] = []

    def overlaps_used(s: int, e: int) -> bool:
        return any(not (e <= a or s >= b) for a, b in used)

    for m in _NUM_DATE_RANGE_RE.finditer(text):
        d1, m1, y1 = int(m.group("d1")), int(m.group("m1")), _norm_year(m.group("y1"))
        d2, m2, y2 = int(m.group("d2")), int(m.group("m2")), _norm_year(m.group("y2"))
        if 1 <= m1 <= 12 and 1 <= d1 <= 31 and 1 <= m2 <= 12 and 1 <= d2 <= 31:
            if y2 and not y1:
                y1 = y2 if (m1, d1) <= (m2, d2) else y2 - 1
            spans.append(((y1, m1, d1), (y2, m2, d2), m.start(), m.end()))
            used.append(m.span())
    for m in _DE_DATE_RANGE_RE.finditer(text):
        if overlaps_used(*m.span()):
            continue
        m1, m2 = _MONTH_MAP[m.group("m1").lower()], _MONTH_MAP[m.group("m2").lower()]
        d1, d2 = int(m.group("d1")), int(m.group("d2"))
        y1, y2 = _norm_year(m.group("y1")), _norm_year(m.group("y2"))
        if y2 and not y1:
            y1 = y2 if (m1, d1) <= (m2, d2) else y2 - 1
        spans.append(((y1, m1, d1), (y2, m2, d2), m.start(), m.end()))
        used.append(m.span())
    for m in _EN_DATE_RANGE_RE.finditer(text):
        if overlaps_used(*m.span()):
            continue
        m1, m2 = _MONTH_MAP[m.group("m1").lower()], _MONTH_MAP[m.group("m2").lower()]
        d1 = int(m.group("d1")) if m.group("d1") else 1
        d2 = int(m.group("d2")) if m.group("d2") else _MONTH_DAYS[m2]
        y1, y2 = _norm_year(m.group("y1")), _norm_year(m.group("y2"))
        if y2 and not y1:
            y1 = y2 if (m1, d1) <= (m2, d2) else y2 - 1
        spans.append(((y1, m1, d1), (y2, m2, d2), m.start(), m.end()))
        used.append(m.span())
    for m in _HOLIDAY_DM_RE.finditer(text):
        if overlaps_used(*m.span()):
            continue
        mon = int(m.group("m"))
        if 1 <= mon <= 12:
            for key in ("d1", "d2"):
                d = int(m.group(key))
                if 1 <= d <= 31:
                    spans.append(((None, mon, d), (None, mon, d), m.start(), m.end()))
            used.append(m.span())
    for regex in (_SINGLE_DE_DATE_RE, _SINGLE_EN_DATE_RE):
        for m in regex.finditer(text):
            if overlaps_used(*m.span()):
                continue
            mon = _MONTH_MAP[m.group("m").lower()]
            d = int(m.group("d"))
            y = _norm_year(m.group("y"))
            if 1 <= d <= 31:
                spans.append(((y, mon, d), (y, mon, d), m.start(), m.end()))
                used.append(m.span())
    for m in _SINGLE_NUM_DATE_RE.finditer(text):
        if overlaps_used(*m.span()):
            continue
        d, mon, y = int(m.group("d")), int(m.group("m")), _norm_year(m.group("y"))
        if 1 <= mon <= 12 and 1 <= d <= 31:
            spans.append(((y, mon, d), (y, mon, d), m.start(), m.end()))
            used.append(m.span())
    clock_spans = [cm.span() for cm in _CLOCK_RANGE_SPAN_RE.finditer(text)]
    for m in _SINGLE_DM_DATE_RE.finditer(text):
        if overlaps_used(*m.span()):
            continue
        if m.group("d3"):
            s, e = m.span()
            if any(not (e <= cs or s >= ce) for cs, ce in clock_spans):
                continue
            if _BEFORE_BARE_DATE_BLOCK_RE.search(text[:s]) or _AFTER_BARE_DATE_BLOCK_RE.search(text[e:]):
                continue
        d = int(m.group("d1") or m.group("d2") or m.group("d3"))
        mon = int(m.group("m1") or m.group("m2") or m.group("m3"))
        if 1 <= mon <= 12 and 1 <= d <= 31:
            spans.append(((None, mon, d), (None, mon, d), m.start(), m.end()))
            used.append(m.span())
    spans.sort(key=lambda item: item[2])
    return spans


def _span_covers_date(start: tuple[int | None, int, int], end: tuple[int | None, int, int], target: Date) -> bool:
    y1, m1, d1 = start
    y2, m2, d2 = end
    if y1 is not None and y2 is not None:
        try:
            s_date = Date(y1, m1, min(d1, _MONTH_DAYS[m1] if m1 != 2 else (29 if y1 % 4 == 0 else 28)))
            e_date = Date(y2, m2, min(d2, _MONTH_DAYS[m2] if m2 != 2 else (29 if y2 % 4 == 0 else 28)))
            return s_date <= target <= e_date
        except ValueError:
            return False
    md = (target.month, target.day)
    lo, hi = (m1, d1), (m2, d2)
    if lo <= hi:
        return lo <= md <= hi
    return md >= lo or md <= hi  # year-wrap e.g. Nov 20 – Apr 25


def _extract_weekdays(text: str) -> tuple[set[int], set[int]]:
    """Return (open_weekdays, closed_weekdays) in 0..6 (Mon..Sun) mentioned in `text`."""
    open_wd: set[int] = set()
    closed_wd: set[int] = set()
    used: list[tuple[int, int]] = []
    if _DAILY_RE.search(text):
        open_wd.update(range(7))
    if _WEEKDAYS_WORD_RE.search(text):
        open_wd.update(range(5))
    if _WEEKENDS_WORD_RE.search(text):
        open_wd.update({5, 6})

    def record(m: re.Match, first: int, last: int, *, cjk: bool = False):
        before = _WD_BREAK_RE.split(text[max(0, m.start() - 28):m.start()])[-1]
        after = _WD_BREAK_RE.split(text[m.end():m.end() + 28], 1)[0]
        if cjk:
            closed = any(word in before or word in after for word in _CJK_CLOSURES)
        else:
            closed = _CLOSED_BEFORE_RE.search(before) or _CLOSED_AFTER_RE.search(after)
        days = closed_wd if closed else open_wd
        days.update((first + offset) % 7 for offset in range((last - first) % 7 + 1))

    for m in _WD_RANGE_RE.finditer(text):
        record(m, _RANGE_WEEKDAY_MAP[m["w1"].lower()], _RANGE_WEEKDAY_MAP[m["w2"].lower()])
        used.append(m.span())
    for m in _WD_SINGLE_RE.finditer(text):
        if any(a <= m.start() < b for a, b in used):
            continue
        word = m["w"].lower()
        # Avoid short German/English words unless capitalized or paired.
        if word in ("do", "so", "we") and m.group(0).islower():
            continue
        day = _WEEKDAY_MAP[word]
        record(m, day, day)
    for m in _CJK_WEEKDAY_RE.finditer(text):
        record(m, _CJK_DAYS[m[1]], _CJK_DAYS[m[2] or m[1]], cjk=True)
    open_wd -= closed_wd
    return open_wd, closed_wd


def _split_schedule_segments(text: str) -> list[str]:
    """Split a flattened opening-hours excerpt into schedule clauses (by sentence boundaries, holiday headings,
    and table season-row starts) so a multi-row excerpt checks each row's own dates and times."""
    compact = re.sub(r"\s+", " ", text or "").strip()
    if not compact:
        return []
    cuts: set[int] = {0, len(compact)}
    # Split on holiday / special-notice headings
    for m in re.finditer(
        r"(?=(?:Special\s+holiday|Spezielle\s+Öffnungszeiten|Weihnachtsfeiertag|Holiday\s+Christmas|"
        r"Christmas\s+and\s+New|On\s+(?:January|February|March|April|May|June|July|August|September|October|November|December)\s+\d))",
        compact, re.I,
    ):
        if m.start() > 0:
            cuts.add(m.start())
    # Split at the start of explicit date spans after the first clock time (separates table rows like Jan-Feb vs Mar-Apr)
    spans = _extract_date_spans(compact)
    clocks = extract_clock_matches(compact)
    for _, _, s_pos, _ in spans:
        if any(c_end <= s_pos for _, c_end, _ in clocks):
            cuts.add(s_pos)
    # Split on sentence-ending periods (skipping 9.00, 1. Jänner, a.m., p.m.)
    for m in re.finditer(r"(?<![0-9])(?<!a\.m)(?<!p\.m)\.\s+(?=[A-ZÄÖÜ])", compact):
        cuts.add(m.end())
    points = sorted(cuts)
    segments = [compact[a:b].strip() for a, b in zip(points, points[1:]) if compact[a:b].strip()]
    return segments or [compact]


def _segment_covers_date(seg: str, target: Date, all_closed: set[int]) -> tuple[bool, bool]:
    """Whether a schedule segment covers `target` (ignoring clock-range presence). Returns `(covers, explicit)`."""
    explicit = False
    spans = _extract_date_spans(seg)
    if spans:
        if not any(_span_covers_date(s, e, target) for s, e, _, _ in spans):
            return False, False
        explicit = True
    open_wd, closed_wd = _extract_weekdays(seg)
    if target.weekday() in closed_wd or (target.weekday() in all_closed and target.weekday() not in open_wd):
        return False, False
    if open_wd:
        if target.weekday() not in open_wd:
            return False, False
        explicit = True
    return True, explicit


def valid_hours_segments(text: str, target_date: str | None = None) -> list[tuple[str, bool]]:
    """Single source of truth for opening-hours validity (shared by Alpha, Beta, Gamma, and verbatim verification):
      1. Noise veto: rejects parking-fee / phone-hotline / motorhome noise (`_NOISE_HOURS_CONTEXT_RE`).
      2. Context gate: requires explicit opening-hours context (`has_hours_context`).
      3. Explicit time-range gate: every matching segment must contain at least one explicit time range
         (`find_time_ranges`), never a bare single clock time (e.g. '09:00').
      4. Date/weekday gate (when `target_date` is given): checks season banners, date spans, and open/closed
         weekdays against `target_date`.
    Returns `[(segment, explicit_schedule), ...]`, or `[]` when invalid or not covering `target_date`.
    """
    if not text:
        return []
    if _NOISE_HOURS_CONTEXT_RE.search(text):
        return []
    if not has_hours_context(text):
        return []
    target: Date | None = None
    banner_spans: list[tuple[tuple[int | None, int, int], tuple[int | None, int, int]]] = []
    if target_date is not None:
        try:
            target = Date.fromisoformat(target_date)
        except ValueError:
            return []
        # Season banner (e.g. "Winter season 20.11.2026 - 25.04.2027" or "Winter 1.12. – 31.3.") scopes
        # segments that do not carry their own explicit date span.
        for b in _SEASON_BANNER_RE.finditer(text):
            d1, m1, y1 = int(b.group("d1")), int(b.group("m1")), _norm_year(b.group("y1"))
            d2, m2, y2 = int(b.group("d2")), int(b.group("m2")), _norm_year(b.group("y2"))
            if 1 <= m1 <= 12 and 1 <= d1 <= 31 and 1 <= m2 <= 12 and 1 <= d2 <= 31:
                if y2 and not y1:
                    y1 = y2 if (m1, d1) <= (m2, d2) else y2 - 1
                banner_spans.append(((y1, m1, d1), (y2, m2, d2)))
    matched: list[tuple[str, bool]] = []
    # Collect whole-text explicit closed weekdays (e.g. "Tue-Sun 09:00-18:00. Closed Mondays.")
    _all_open, all_closed = _extract_weekdays(text)
    for seg in _split_schedule_segments(text):
        if _NOISE_HOURS_CONTEXT_RE.search(seg):
            continue
        if not find_time_ranges(seg):
            continue
        if not has_hours_context(seg):
            continue
        explicit = False
        if target is not None:
            if banner_spans and not _extract_date_spans(seg):
                if not any(_span_covers_date(s, e, target) for s, e in banner_spans):
                    continue
            covers, explicit = _segment_covers_date(seg, target, all_closed)
            if not covers:
                continue
        matched.append((seg, explicit))
    return matched


def hours_text_covers_date(text: str, target_date: str) -> bool:
    """Whether an opening-hours quote/excerpt passes the unified opening-hours gate (no noise, opening-hours
    context, explicit time range) and covers `target_date` (YYYY-MM-DD)."""
    if not text or not target_date:
        return False
    return bool(valid_hours_segments(text, target_date))


def hours_text_is_recurring_for_date(text: str, target_date: str) -> bool:
    """Whether `text` states a valid recurring/multi-day opening-hours schedule covering `target_date`."""
    try:
        target = Date.fromisoformat(target_date)
    except ValueError:
        return False
    for seg, explicit in valid_hours_segments(text, target_date):
        if not explicit:
            continue
        spans = _extract_date_spans(seg)
        if any(s != e and _span_covers_date(s, e, target) for s, e, _, _ in spans):
            return True
        open_wd, _ = _extract_weekdays(seg)
        if target.weekday() in open_wd:
            return True
    return False


def _weekday_time_clauses(text: str) -> list[tuple[set[int], set[str]]]:
    """Extract (weekday_set, clock_keys) clauses when `text` pairs distinct weekday ranges with distinct times
    (e.g. 'Mo-Fr 08:00-23:00; Sa-So 10:00-20:00' or '08:00-23:00 (Mo-Fr), 10:00-20:00 (Sa-So)'). Returns [] for
    flattened header-then-values tables where multiple weekday labels precede all clock times together."""
    markers = list(_WD_RANGE_RE.finditer(text))
    if not markers:
        return []
    clocks = extract_clock_matches(text)
    if not clocks:
        return []
    # Multiple weekday headers stacked before the first clock time = flattened HTML table header row.
    if len(markers) >= 2 and markers[-1].end() <= clocks[0][0]:
        return []
    # Comma/semicolon/newline separated clauses like "08:00–23:00 (Mo–Fr), 10:00–20:00 (Sa–So)"
    parts = [p.strip() for p in re.split(r"[,;|\n]+", text) if p.strip()]
    if len(parts) >= 2:
        part_clauses: list[tuple[set[int], set[str]]] = []
        valid_parts = True
        for part in parts:
            pm = list(_WD_RANGE_RE.finditer(part))
            if not pm:
                continue
            pc = extract_clock_keys(part)
            if len(pm) != 1 or not pc:
                valid_parts = False
                break
            w1, w2 = _RANGE_WEEKDAY_MAP[pm[0].group("w1").lower()], _RANGE_WEEKDAY_MAP[pm[0].group("w2").lower()]
            part_clauses.append(({d % 7 for d in range(w1, w1 + (w2 - w1) % 7 + 1)}, pc))
        if valid_parts and part_clauses:
            return part_clauses
    clauses: list[tuple[set[int], set[str]]] = []
    for idx, m in enumerate(markers):
        w1, w2 = _RANGE_WEEKDAY_MAP[m.group("w1").lower()], _RANGE_WEEKDAY_MAP[m.group("w2").lower()]
        days = {d % 7 for d in range(w1, w1 + (w2 - w1) % 7 + 1)}
        # Parenthesized weekday immediately following times: e.g. "08:00-23:00 (Mo-Fr)"
        in_parens = m.start() > 0 and text[m.start() - 1] == "(" and m.end() < len(text) and text[m.end()] == ")"
        if in_parens:
            prev_end = markers[idx - 1].end() if idx > 0 else 0
            seg_clocks = {k for s, _, k in clocks if prev_end <= s < m.start()}
        else:
            end = markers[idx + 1].start() if idx + 1 < len(markers) else len(text)
            seg_clocks = {k for s, _, k in clocks if m.end() <= s < end}
        if seg_clocks:
            clauses.append((days, seg_clocks))
    return clauses


def _significant_words(text: str) -> set[str]:
    stop = {"from", "until", "open", "hours", "opening", "operating", "daily", "every", "monday", "tuesday",
            "wednesday", "thursday", "friday", "saturday", "sunday", "with", "that", "this", "have", "your",
            "jeden", "uhr", "von", "bis", "und", "der", "die", "das", "für", "ist"}
    return {w for w in re.findall(r"[^\W\d_]{4,}", plain(text), re.UNICODE) if w not in stop}


def _snap_window(compact: str, lo: int, hi: int, anchor_start: int, anchor_end: int) -> str:
    lo = max(0, lo)
    hi = min(len(compact), hi)
    if lo > 0 and compact[lo - 1] != " ":
        space = compact.find(" ", lo)
        if space != -1 and space < anchor_start:
            lo = space + 1
    if hi < len(compact) and compact[hi] != " ":
        space = compact.rfind(" ", anchor_end, hi)
        if space != -1 and space > anchor_end:
            hi = space
    return compact[lo:hi].strip()


_TRAILING_EXCEPTION_HEADING_RE = re.compile(
    r"(?:Special\s+holiday|Spezielle\s+Öffnungszeiten|Weihnachtsfeiertag|Holiday\s+Christmas|"
    r"Christmas\s+and\s+New|On\s+(?:January|February|March|April|May|June|July|August|September|October|November|December)\s+\d)",
    re.I,
)


_SENT_BREAK_RE = re.compile(
    rf"(?<!a\.m)(?<!p\.m)(?<!\b\d)(?<!\b\d\d)\.\s+(?=[A-ZÄÖÜ])|(?<=:\d\d)\.\s+(?=[A-ZÄÖÜ])",
)


def _trim_noise_clauses(compact: str, lo: int, hi: int, anchor_start: int, anchor_end: int,
                        *, trim_exceptions: bool = False) -> tuple[str, bool]:
    """Build a word-snapped slice within `compact[lo:hi]` around `[anchor_start:anchor_end]`, trimming any
    preceding or following parking/phone-hotline noise sentence (and optionally exception/holiday sentences)
    outside the anchor's own sentence. Returns `(window_text, anchor_sentence_is_noise)`."""
    sent_breaks = [0] + [m.end() for m in _SENT_BREAK_RE.finditer(compact)] + [len(compact)]
    a_sent_lo = max((p for p in sent_breaks if p <= anchor_start), default=0)
    a_sent_hi = min((p for p in sent_breaks if p >= anchor_end), default=len(compact))
    anchor_sentence = compact[a_sent_lo:a_sent_hi]
    if _NOISE_HOURS_CONTEXT_RE.search(anchor_sentence):
        return _snap_window(compact, lo, hi, anchor_start, anchor_end), True
    eff_lo, eff_hi = lo, hi
    if lo < a_sent_lo and _NOISE_HOURS_CONTEXT_RE.search(compact[lo:a_sent_lo]):
        eff_lo = a_sent_lo
    if hi > a_sent_hi and _NOISE_HOURS_CONTEXT_RE.search(compact[a_sent_hi:hi]):
        eff_hi = a_sent_hi
    if trim_exceptions and not _EXCEPTION_RE.search(anchor_sentence):
        def _has_exception_or_single_date(chunk: str) -> bool:
            if _EXCEPTION_RE.search(chunk) or _TRAILING_EXCEPTION_HEADING_RE.search(chunk):
                return True
            return any(s == e for s, e, _, _ in _extract_date_spans(chunk))

        if eff_lo < a_sent_lo and _has_exception_or_single_date(compact[eff_lo:a_sent_lo]):
            eff_lo = a_sent_lo
        if eff_hi > a_sent_hi and _has_exception_or_single_date(compact[a_sent_hi:eff_hi]):
            eff_hi = a_sent_hi
        # Also trim a leading single-date sentence ending in "a.m. " / "p.m. " (e.g. "on December 24 is at 11:30 a.m. Annual Overview ...")
        prefix_to_anchor = compact[eff_lo:anchor_start]
        for m in re.finditer(r"(?:a\.m\.|p\.m\.)\s+(?=[A-ZÄÖÜ])", prefix_to_anchor):
            if _has_exception_or_single_date(prefix_to_anchor[:m.end()]):
                eff_lo = eff_lo + m.end()
                break
    return _snap_window(compact, eff_lo, eff_hi, anchor_start, anchor_end), False


def hours_excerpt(text: str, quote: str = "", *, target_date: str | None = None,
                  place_name: str | None = None, limit: int = 280) -> str | None:
    """Short verbatim excerpt from a fetched page around its opening-hours times.

    Fixes pr46-review item 3 (sparse season row vs dense holiday exception): candidate windows are ranked by
    date/season coverage (against `target_date`, or month overlap with `quote`) and regular-schedule preference
    ahead of raw clock-count density, stop before a trailing holiday-exception heading, and also evaluate
    sentence-leading windows so a date label at the start of a longer season sentence is captured with its times."""
    compact = re.sub(r"\s+", " ", text or "").strip()
    if not compact:
        return None
    clocks = extract_clock_matches(compact)
    if not clocks:
        return None
    half = max(40, limit // 2)
    wanted = extract_clock_keys(quote) if quote else set()
    quote_words = _significant_words(f"{quote or ''} {place_name or ''}")
    quote_months = {_MONTH_MAP[m.lower()] for m in re.findall(rf"\b(?:{_MONTH_NAMES})\b", plain(quote or ""), re.I)}
    target_obj = None
    if target_date:
        try:
            target_obj = Date.fromisoformat(target_date)
        except ValueError:
            target_obj = None

    def bound_right(start_pos: int, end_pos: int, anchor_end: int) -> int:
        # Avoid spilling from a regular schedule row into a trailing holiday exception notice
        tail = compact[anchor_end:min(len(compact), end_pos)]
        exc_m = _TRAILING_EXCEPTION_HEADING_RE.search(tail)
        if exc_m is not None:
            return anchor_end + exc_m.start()
        return min(len(compact), end_pos)

    def candidate_windows(c_start: int, c_end: int) -> list[str]:
        wins: list[str] = []
        hi_c = bound_right(c_start - half, c_end + half, c_end)
        w0, anchor_is_noise = _trim_noise_clauses(
            compact, max(0, c_start - half), hi_c, c_start, c_end, trim_exceptions=True,
        )
        if anchor_is_noise:
            return []
        if w0:
            wins.append(w0)
        # Also try starting from the nearest preceding date-span within `limit`
        lead_start = max(0, c_end - limit)
        prefix = compact[lead_start:c_start]
        for pat in (_EN_DATE_RANGE_RE, _DE_DATE_RANGE_RE, _NUM_DATE_RANGE_RE):
            hits = list(pat.finditer(prefix))
            if hits:
                pos = lead_start + hits[-1].start()
                if c_end - pos <= limit:
                    hi_l = bound_right(pos, pos + limit, c_end)
                    w1, w1_noise = _trim_noise_clauses(compact, pos, hi_l, c_start, c_end, trim_exceptions=True)
                    if w1 and not w1_noise:
                        wins.append(w1)
        return list(dict.fromkeys(wins))

    best_score = None
    best_window: str | None = None
    for c_start, c_end, c_key in clocks:
        for around in candidate_windows(c_start, c_end):
            # Hard vetoes (shared knowledge with valid_hours_segments): never return noise or non-hours windows
            if _NOISE_HOURS_CONTEXT_RE.search(around) or not has_hours_context(around):
                continue
            valid_segs = valid_hours_segments(around, target_date if target_obj is not None else None)
            around_clocks = extract_clock_keys(around)
            overlap = len(wanted & around_clocks) if wanted else (1 if find_time_ranges(around) else 0)
            is_exc = bool(_EXCEPTION_RE.search(around))
            if target_obj is not None:
                if valid_segs:
                    date_score = 2 if any(exp for _, exp in valid_segs) else 1
                else:
                    # Prose-schedule fallback (e.g. "first ascent 9:00 a.m. ... until final descent at 4:00 p.m.")
                    # ranked strictly below explicit-range windows, only when >=2 distinct clocks cover target_date
                    _ao, all_cl = _extract_weekdays(around)
                    prose_matched = [
                        exp for seg in _split_schedule_segments(around)
                        if not _NOISE_HOURS_CONTEXT_RE.search(seg)
                        and len(extract_clock_keys(seg)) >= 2
                        for ok_seg, exp in (_segment_covers_date(seg, target_obj, all_cl),) if ok_seg
                    ]
                    if prose_matched:
                        date_score = 2 if any(prose_matched) else 1
                    else:
                        date_score = -2
                # Penalize any window that contains an exception/holiday segment whose own dates do not cover target_date
                has_irrelevant_exc = False
                for seg in _split_schedule_segments(around):
                    if _EXCEPTION_RE.search(seg):
                        seg_spans = _extract_date_spans(seg)
                        if not (seg_spans and any(_span_covers_date(s, e, target_obj) for s, e, _, _ in seg_spans)):
                            has_irrelevant_exc = True
                            break
                not_exc = 0 if has_irrelevant_exc else 1
            else:
                win_months = {_MONTH_MAP[m.lower()] for m in re.findall(rf"\b(?:{_MONTH_NAMES})\b", plain(around), re.I)}
                date_score = len(quote_months & win_months) if quote_months else 0
                not_exc = 0 if is_exc else 1
            word_hits = len(quote_words & _significant_words(around)) if quote_words else 0
            score = (
                date_score if target_obj is not None else 0,
                1 if valid_segs else 0,
                overlap,
                date_score if target_obj is None else 0,
                not_exc,
                1 if c_key in wanted else 0,
                1 if find_time_ranges(around) else 0,
                word_hits,
                -c_start,
            )
            if best_score is None or score > best_score:
                best_score = score
                best_window = around
    return best_window


def _find_quote_spans_in_compact(quote: str, compact: str) -> list[tuple[int, int]]:
    """Find character spans `(start, end)` in whitespace-compacted `compact` matching `quote` loosely
    (case-insensitive, typographic dashes/quotes normalized, flexible spacing around dashes)."""
    norm_q = re.sub(r"\s+", " ", (quote or "").translate(SAME)).strip()
    if not norm_q or not compact:
        return []
    pieces: list[str] = []
    idx = 0
    while idx < len(norm_q):
        ch = norm_q[idx]
        if ch == "-":
            pieces.append(r"\s*[-–—−]\s*")
            idx += 1
        elif ch.isspace():
            if (pieces and pieces[-1] == r"\s*[-–—−]\s*") or (idx + 1 < len(norm_q) and norm_q[idx + 1] == "-"):
                idx += 1
            else:
                pieces.append(r"\s+")
                idx += 1
        elif ch == "'":
            pieces.append(r"['‘’‚]")
            idx += 1
        elif ch == '"':
            pieces.append(r'["“”„]')
            idx += 1
        else:
            pieces.append(re.escape(ch))
            idx += 1
    try:
        return [m.span() for m in re.finditer("".join(pieces), compact, re.I)]
    except re.error:
        return []


def validate_verbatim_hours_quote(
    quote: str, page_text_str: str, *, target_date: str | None = None,
    place_name: str | None = None, limit: int = 280,
) -> tuple[bool, str | None, str | None]:
    """Validate a verbatim `opening_hours` quote (already matched by `quote_on`) against the unified
    `valid_hours_segments` gate and the quote's enclosing page context.

    Returns `(ok, expanded_excerpt, reject_reason)`:
      - Rejects parking/phone noise in the quote OR in its enclosing page sentence (even if the host sliced out
        only the time range from a parking sentence).
      - Rejects bare single clock times without an explicit time range (e.g. '09:00').
      - Rejects date/weekday mismatches against `target_date`.
      - When a host quoted a bare explicit time range (e.g. '9.00 – 16.00 Uhr') from a genuine non-noise
        opening-hours section on the page, returns its surrounding verbatim page window as `expanded_excerpt`
        so the stored quote carries full hours context and date/weekday coverage for downstream Alpha binding.
    """
    if _NOISE_HOURS_CONTEXT_RE.search(quote or ""):
        return False, None, "The quote refers to parking/phone/non-opening-hours times, not venue opening hours."
    if not find_time_ranges(quote or ""):
        return False, None, "The quote does not contain an explicit opening-hours time range (e.g. '09:00 - 18:00')."
    compact = re.sub(r"\s+", " ", page_text_str or "").strip()
    quote_clocks = extract_clock_keys(quote)
    quote_valid_self = bool(valid_hours_segments(quote, target_date))
    quote_has_ctx = has_hours_context(quote)

    # If the quote already carries hours context (dates/weekdays/keywords) yet fails valid_hours_segments,
    # its own dates or weekdays do not cover target_date — reject without overriding it with another row.
    if quote_has_ctx and not quote_valid_self:
        why = (
            f"The quote is on the page, but its dates or weekdays do not cover {target_date}."
            if target_date else "The quote does not establish valid opening hours."
        )
        return False, None, why

    spans = _find_quote_spans_in_compact(quote, compact)
    half = max(50, limit // 2)
    if spans:
        non_noise_windows: list[str] = []
        for m_start, m_end in spans:
            hi_c = min(len(compact), m_end + half)
            tail_exc = _TRAILING_EXCEPTION_HEADING_RE.search(compact[m_end:hi_c])
            if tail_exc is not None:
                hi_c = m_end + tail_exc.start()
            w0, anchor_is_noise = _trim_noise_clauses(
                compact, max(0, m_start - half), hi_c, m_start, m_end, trim_exceptions=True,
            )
            if anchor_is_noise:
                continue
            if w0 and not _NOISE_HOURS_CONTEXT_RE.search(w0):
                non_noise_windows.append(w0)
            lead_start = max(0, m_end - limit)
            prefix = compact[lead_start:m_start]
            for pat in (_EN_DATE_RANGE_RE, _DE_DATE_RANGE_RE, _NUM_DATE_RANGE_RE):
                hits = list(pat.finditer(prefix))
                if hits:
                    pos = lead_start + hits[-1].start()
                    if m_end - pos <= limit:
                        hi_l = min(len(compact), pos + limit)
                        tail_l = _TRAILING_EXCEPTION_HEADING_RE.search(compact[m_end:hi_l])
                        if tail_l is not None:
                            hi_l = m_end + tail_l.start()
                        w1, w1_noise = _trim_noise_clauses(
                            compact, pos, hi_l, m_start, m_end, trim_exceptions=True,
                        )
                        if w1 and not w1_noise and not _NOISE_HOURS_CONTEXT_RE.search(w1):
                            non_noise_windows.append(w1)
        if not non_noise_windows:
            return False, None, "The matched time on the page belongs to a parking/phone/non-opening-hours notice."
        if quote_valid_self:
            if target_date:
                if not any(valid_hours_segments(w, target_date) for w in non_noise_windows):
                    return False, None, f"The quote is on the page, but its surrounding schedule does not cover {target_date}."
            return True, None, None
        # Bare time-range quote without own hours context: validate and adopt its surrounding verbatim schedule window
        best_win = None
        best_rank = None
        for idx_w, w in enumerate(dict.fromkeys(non_noise_windows)):
            segs = valid_hours_segments(w, target_date)
            if not segs:
                continue
            seg_clocks: set[str] = set()
            for seg, _ in segs:
                seg_clocks.update(extract_clock_keys(seg))
            if not (quote_clocks <= seg_clocks):
                continue
            rank = (1 if any(exp for _, exp in segs) else 0, 1 if not _EXCEPTION_RE.search(w) else 0, -idx_w)
            if best_rank is None or rank > best_rank:
                best_rank = rank
                best_win = w
        if best_win is not None:
            return True, best_win, None
        why = (
            f"The quote lacks opening-hours context covering {target_date} on the fetched page."
            if target_date else "The quote lacks opening-hours context on the fetched page."
        )
        return False, None, why

    # Table-elided match (matched by _table_quote_on, no contiguous span in compact)
    page_ctx = hours_excerpt(compact, quote, target_date=target_date, place_name=place_name, limit=limit)
    if not page_ctx:
        return False, None, "The fetched page has no valid opening-hours section matching this quote."
    if quote_valid_self:
        if target_date and not valid_hours_segments(page_ctx, target_date):
            return False, None, f"The quote is on the page, but the page's hours do not cover {target_date}."
        return True, None, None
    ok_adopt, adopt_why = can_adopt_hours_excerpt(quote, page_ctx, target_date=target_date)
    if ok_adopt:
        return True, page_ctx, None
    return False, None, adopt_why or "The quote lacks opening-hours context on the fetched page."


def can_adopt_hours_excerpt(host_quote: str, excerpt: str | None, *, target_date: str | None = None) -> tuple[bool, str | None]:
    """Whether Route A (Beta) may adopt the page's verbatim `excerpt` when `host_quote` was paraphrased/reformatted.

    Requires:
      1. `excerpt` passes the unified `valid_hours_segments` gate (no noise, explicit opening-hours context,
         explicit time range, and covers `target_date` when given);
      2. `host_quote` itself is not parking/phone noise and states at least one explicit time range (never adopts
         for prose without times or a bare single clock time like '09:00');
      3. EVERY normalized clock time in `host_quote` appears in `excerpt` (blocks fabricated times), and at least
         one clock time of the valid matching segment(s) appears in `host_quote`;
      4. When both `host_quote` and `excerpt` pair explicit weekday ranges with times, no weekday's times contradict
         (blocks swapped weekday/weekend hours).
    """
    if not excerpt:
        return False, "no opening-hours excerpt found on the fetched page"
    if _NOISE_HOURS_CONTEXT_RE.search(host_quote or ""):
        return False, "the quote refers to parking/phone/non-opening-hours times"
    host_clocks = extract_clock_keys(host_quote)
    if not host_clocks or not find_time_ranges(host_quote):
        return False, "the quote contains no explicit opening-hours time range to match against the page"
    host_open, _ = _extract_weekdays(host_quote)
    _, page_closed = _extract_weekdays(excerpt)
    if page_closed:
        if host_open & page_closed:
            return False, "claimed weekday is marked closed on the fetched page"
        if target_date:
            try:
                weekday = Date.fromisoformat(target_date).weekday()
            except ValueError:
                return False, f"invalid target date: {target_date}"
            if weekday in page_closed:
                return False, f"the fetched page marks the weekday covering {target_date} as closed"
    matched = valid_hours_segments(excerpt, target_date)
    if not matched:
        if target_date:
            return False, f"the page's hours excerpt is not valid opening hours covering {target_date}"
        return False, "the fetched page has no valid opening-hours excerpt"
    excerpt_clocks = extract_clock_keys(excerpt)
    missing = host_clocks - excerpt_clocks
    if missing:
        return False, f"claimed clock time(s) {', '.join(sorted(missing))} are not on the fetched page"
    matched_clocks: set[str] = set()
    for seg, _ in matched:
        matched_clocks.update(extract_clock_keys(seg))
    if not (host_clocks & matched_clocks):
        if target_date:
            return False, f"the claimed clock times do not match the page's schedule for {target_date}"
        return False, "the claimed clock times do not match the page's opening-hours range"
    host_wd = _weekday_time_clauses(host_quote)
    page_wd = _weekday_time_clauses(excerpt)
    if host_wd and page_wd:
        for h_days, h_times in host_wd:
            for d in h_days:
                matching_page = [p_times for p_days, p_times in page_wd if d in p_days]
                if matching_page and not any(h_times & p_times for p_times in matching_page):
                    return False, "claimed weekday opening hours contradict the page's weekday schedule"
    return True, None


def extract_page_hours(text: str, *, target_date: str, place_name: str | None = None, limit: int = 240) -> str | None:
    """Service self-fetch (Route A Gamma): extract a verbatim opening-hours excerpt covering `target_date` from a page
    without a host quote. Delegates validity to the single `valid_hours_segments` gate shared with Alpha and Beta."""
    compact = re.sub(r"\s+", " ", text or "").strip()
    if not compact:
        return None
    ranges = find_time_ranges(compact)
    if not ranges:
        return None
    half = max(50, limit // 2)
    place_words = _significant_words(place_name or "")
    target_obj = Date.fromisoformat(target_date)
    best_score = None
    best_excerpt: str | None = None
    for r_start, r_end, _, _ in ranges:
        hi_raw = min(len(compact), r_end + half)
        tail_exc = _TRAILING_EXCEPTION_HEADING_RE.search(compact[r_end:hi_raw])
        if tail_exc is not None:
            hi_raw = r_end + tail_exc.start()
        w0, is_noise = _trim_noise_clauses(
            compact, max(0, r_start - half), hi_raw, r_start, r_end, trim_exceptions=True,
        )
        if is_noise:
            continue
        candidates = [w0]
        lead_start = max(0, r_end - limit)
        prefix = compact[lead_start:r_start]
        for pat in (_EN_DATE_RANGE_RE, _DE_DATE_RANGE_RE, _NUM_DATE_RANGE_RE):
            hits = list(pat.finditer(prefix))
            if hits:
                pos = lead_start + hits[-1].start()
                if r_end - pos <= limit:
                    hi_l = min(len(compact), pos + limit)
                    tail_l = _TRAILING_EXCEPTION_HEADING_RE.search(compact[r_end:hi_l])
                    if tail_l is not None:
                        hi_l = r_end + tail_l.start()
                    w1, w1_noise = _trim_noise_clauses(compact, pos, hi_l, r_start, r_end, trim_exceptions=True)
                    if w1 and not w1_noise:
                        candidates.append(w1)
        for win in dict.fromkeys(w for w in candidates if w):
            matched = valid_hours_segments(win, target_date)
            if not matched:
                continue
            is_exc = bool(_EXCEPTION_RE.search(win))
            spans = _extract_date_spans(win)
            exc_matches = is_exc and bool(spans) and any(_span_covers_date(s, e, target_obj) for s, e, _, _ in spans)
            explicit_match = any(exp for _, exp in matched)
            word_hits = len(place_words & _significant_words(win)) if place_words else 0
            score = (
                1 if explicit_match else 0,
                1 if (not is_exc or exc_matches) else 0,
                word_hits,
                len(find_time_ranges(win)),
                -r_start,
            )
            if best_score is None or score > best_score:
                best_score = score
                best_excerpt = win
    return best_excerpt


_CURRENCY_PREFIX_RE = re.compile(
    r"(?P<cur>€|\$|£|\b(?:EUR|CHF|USD|GBP|SEK|NOK)\b|\bFr\.)\s*(?P<num>\d{1,4}(?:[.,]\d{1,2}|[.,][—–-])?)",
    re.I,
)
_CURRENCY_SUFFIX_RE = re.compile(
    r"\b(?P<num>\d{1,4}(?:[.,]\d{1,2})?)\s*(?P<cur>€|\$|£|\b(?:EUR|CHF|USD|GBP|SEK|NOK)\b)",
    re.I,
)
_PRICE_UNAVAIL_RE = re.compile(
    r"\b(?:tickets?\s+could\s+not\s+be\s+loaded|loading\s+tickets|could\s+not\s+be\s+loaded|preise\s+werden\s+geladen)\b",
    re.I,
)
_PRICE_CONTEXT_RE = re.compile(
    r"\b(?:adult|adults|erwachsene|erwachsen|tageseintritt|einzeleintritt|tagesticket|day\s*(?:pass|ticket|entry)|"
    r"single\s*entry|return|berg-?\s*und\s*talfahrt|einzelfahrt|tarif|tariff|tariffs|preisliste|preisübersicht|"
    r"eintrittspreise|eintritt|preise|prices?|tickets?|admission|entry|eintrittspreis|verleih|rental|leih|miete)\b",
    re.I,
)
_PRICE_TABLE_CUE_RE = re.compile(
    r"(?:€|\$|£|\b(?:euro|eur|chf|fr\.|usd|gbp|sek|nok|preisübersicht|preisliste|eintrittspreise|tariffs?|tagesticket|tageseintritt|einzeleintritt|admission|day\s*entry|verleih|rental|leih)\b)",
    re.I,
)
_PRICE_CATEGORY_RE = re.compile(
    r"\b(?:adult|adults|erwachsene|erwachsen|tageseintritt|einzeleintritt|day\s*(?:pass|ticket|entry)|"
    r"single\s*entry|berg-?\s*und\s*talfahrt|round[\s-]?trip|einzelfahrt|kinder|child|student|studierende|senior)\b",
    re.I,
)
_PRICE_ADULT_RE = re.compile(
    r"\b(?:adult|adults|erwachsene|erwachsen|tageseintritt|einzeleintritt|day\s*(?:pass|ticket|entry)|"
    r"single\s*entry|return|round[\s-]?trip|berg-?\s*und\s*talfahrt)\b",
    re.I,
)
_PRICE_TABLE_ANCHOR_RE = re.compile(
    r"\b(?:tagesticket|tageseintritt|einzeleintritt|eintrittspreise|preisübersicht|erwachsene|erwachsen|"
    r"adults?|day\s*entry|single\s*entry|berg-?\s*und\s*talfahrt|verleih|leihmaterial|rental)\b",
    re.I,
)
_CUR_NORM = {
    "€": "EUR", "eur": "EUR", "euro": "EUR",
    "chf": "CHF", "fr.": "CHF", "fr": "CHF",
    "$": "USD", "usd": "USD",
    "£": "GBP", "gbp": "GBP",
    "sek": "SEK", "nok": "NOK",
}
_MASK_PATTERNS = (
    re.compile(r"\b\d{1,2}[:.]\d{2}\s*(?:uhr|a\.m\.|p\.m\.|am|pm)\b", re.I),
    re.compile(r"\b\d{1,2}:\d{2}\b"),
    re.compile(rf"\b\d{{1,2}}\.\s*(?:{_MONTH_NAMES})\.?(?:\s*\d{{4}})?\b", re.I),
    re.compile(rf"\b(?:{_MONTH_NAMES})\.?\s+\d{{1,2}}(?:,?\s*\d{{4}})?\b", re.I),
    re.compile(r"\b\d{1,2}\.\d{1,2}\.\d{2,4}\b"),
    re.compile(r"\b(?:19|20)\d{2}\b"),
    re.compile(r"\([^()]{0,110}(?:jahre|jährig|lebensjahr|y\.|years?|age|alter|personen|persons|gültig|gratis|ermäßigung|block|adult\s+from\s+\d+|from\s+\d+)[^()]{0,40}\)", re.I),
    re.compile(r"\b(?:ab|bis|from|under|over|von)\s+\d{1,2}(?:\s*[-–—]\s*\d{1,2})?\s*(?:jahre|jährig|y\.|years?|\.\s*lebensjahr)\b", re.I),
    re.compile(r"\b\d+(?:[.,]\d+)?\s*%"),
    re.compile(r"\b(?:sektoren|sectors|facilities|lifts|open\s+lifts)\s+\d+\s*/\s*\d+\b", re.I),
    re.compile(r"\b\d+(?:[.,]\d+)?\s*(?:cm|mm|km/h|km|m|kg|t|°|minuten?|stunden?|sekunden?|tage?n?|persons?|personen?)\b", re.I),
    re.compile(r"\b\d+(?:er\b|-monatskarte|-tages|\s*monats)", re.I),
)


def _norm_price_num(raw: str) -> str | None:
    cleaned = re.sub(r"[.,][—–-]$", "", raw.strip()).replace(",", ".")
    try:
        val = float(cleaned)
    except ValueError:
        return None
    if val <= 0 or val > 5000:
        return None
    return str(int(val)) if val == int(val) else f"{val:g}"


def _mask_non_price_tokens(text: str) -> str:
    chars = list(text)
    for r_start, r_end, _, _ in find_time_ranges(text):
        for idx in range(r_start, r_end):
            chars[idx] = " "
    for pat in _MASK_PATTERNS:
        for m in pat.finditer(text):
            for idx in range(m.start(), m.end()):
                chars[idx] = " "
    return "".join(chars)


def _extract_currency_prices(text: str) -> list[tuple[int, int, str, str]]:
    """Return [(start, end, normalized_amount, currency_code), ...] for explicit currency-tagged prices."""
    hits: list[tuple[int, int, str, str]] = []
    used: list[tuple[int, int]] = []
    for pat in (_CURRENCY_PREFIX_RE, _CURRENCY_SUFFIX_RE):
        for m in pat.finditer(text):
            if any(not (m.end() <= a or m.start() >= b) for a, b in used):
                continue
            num = _norm_price_num(m.group("num"))
            cur = _CUR_NORM.get(m.group("cur").lower())
            if not num or not cur:
                continue
            # Reject Swiss "Fr." if immediately followed by a date month (e.g. "Fr. 25. Dezember")
            tail = text[m.end():m.end() + 20]
            if m.group("cur").lower() == "fr." and re.match(rf"^\s*\.\s*(?:{_MONTH_NAMES})\b", tail, re.I):
                continue
            hits.append((m.start(), m.end(), num, cur))
            used.append(m.span())
    hits.sort(key=lambda item: item[0])
    return hits


def _extract_tariff_numbers(text: str) -> list[tuple[int, int, str]]:
    """Return [(start, end, normalized_amount), ...] for bare tariff-table amounts after masking times/dates/ages/units."""
    masked = _mask_non_price_tokens(text)
    out: list[tuple[int, int, str]] = []
    for m in re.finditer(r"\b\d{1,4}(?:[.,]\d{1,2})?\b", masked):
        raw = m.group(0)
        num = _norm_price_num(raw)
        if not num:
            continue
        has_dec = "," in raw or "." in raw
        if not has_dec and float(num) < 5:
            continue  # skip footnote markers (1, 2, 3, 4)
        out.append((m.start(), m.end(), num))
    return out


def extract_price_amounts(text: str) -> tuple[set[str], set[str]]:
    """Return `(amounts, currencies)` extracted from a price quote or excerpt."""
    amounts: set[str] = set()
    currencies: set[str] = set()
    for _, _, num, cur in _extract_currency_prices(text):
        amounts.add(num)
        currencies.add(cur)
    if _PRICE_TABLE_CUE_RE.search(text) or _PRICE_CATEGORY_RE.search(text) or amounts:
        for _, _, num in _extract_tariff_numbers(text):
            amounts.add(num)
    if not currencies:
        for m in re.finditer(r"(€|\$|£|\b(?:euro|eur|chf|fr\.|usd|gbp|sek|nok)\b)", text, re.I):
            cur = _CUR_NORM.get(m.group(1).lower())
            if cur:
                currencies.add(cur)
    return amounts, currencies


_PRICE_RENTAL_ONLY_RE = re.compile(r"\b(?:miete|verleih|rental|leih|kletterschuhe|harness|chalk|magnesia)\b", re.I)


def _page_valid_price_amounts(text: str) -> tuple[set[str], set[str]]:
    """All genuine ticket/rental price amounts & currencies across valid non-noise price windows of `text`."""
    compact = re.sub(r"\s+", " ", text or "").strip()
    if not compact:
        return set(), set()
    amounts: set[str] = set()
    currencies: set[str] = set()
    anchors: list[tuple[int, int]] = [(s, e) for s, e, _, _ in _extract_currency_prices(compact)]
    anchors += [m.span() for m in _PRICE_TABLE_ANCHOR_RE.finditer(compact)]
    for a_start, a_end in anchors:
        win, is_noise = _trim_noise_clauses(compact, max(0, a_start - 60), min(len(compact), a_end + 180), a_start, a_end)
        if not win or is_noise or _PRICE_UNAVAIL_RE.search(win) or _NOISE_HOURS_CONTEXT_RE.search(win):
            continue
        if not _PRICE_CONTEXT_RE.search(win):
            continue
        cur_hits = _extract_currency_prices(win)
        for _, _, num, cur in cur_hits:
            amounts.add(num)
            currencies.add(cur)
        if _PRICE_TABLE_CUE_RE.search(win) and (_PRICE_CATEGORY_RE.search(win) or _PRICE_RENTAL_ONLY_RE.search(win)):
            for _, _, num in _extract_tariff_numbers(win):
                amounts.add(num)
    if not currencies and amounts:
        for m in re.finditer(r"(€|\$|£|\b(?:euro|eur|chf|fr\.|usd|gbp|sek|nok)\b)", compact, re.I):
            cur = _CUR_NORM.get(m.group(1).lower())
            if cur:
                currencies.add(cur)
    return amounts, currencies


def price_excerpt(text: str, quote: str = "", *, place_name: str | None = None, limit: int = 240) -> str | None:
    """Extract a short verbatim ticket/admission price excerpt from `text`, excluding parking fees, clock times,
    dates, percentages, age ranges, and failed-load JS placeholders."""
    compact = re.sub(r"\s+", " ", text or "").strip()
    if not compact:
        return None
    place_words = _significant_words(place_name or "")
    wanted_amounts, _ = extract_price_amounts(quote) if quote else (set(), set())
    quote_words = _significant_words(quote) if quote else set()
    quote_wants_rental = bool(quote and _PRICE_RENTAL_ONLY_RE.search(quote) and not _PRICE_ADULT_RE.search(quote))

    anchors: list[tuple[int, int, int, str | None]] = []
    for s, e, num, _ in _extract_currency_prices(compact):
        anchors.append((s, e, 2, num))
    for m in _PRICE_TABLE_ANCHOR_RE.finditer(compact):
        anchors.append((m.start(), m.end(), 1, None))
    if not anchors:
        return None

    best_score = None
    best_win: str | None = None
    seen_wins: set[str] = set()
    for a_start, a_end, kind_rank, anchor_num in anchors:
        if kind_rank == 1:
            lo = a_start
            hi = min(len(compact), lo + limit)
        else:
            lo = max(0, a_start - min(60, limit // 4))
            hi = min(len(compact), lo + limit)
        win, is_noise = _trim_noise_clauses(compact, lo, hi, a_start, a_end)
        if not win or is_noise or win in seen_wins:
            continue
        seen_wins.add(win)
        if _PRICE_UNAVAIL_RE.search(win) or _NOISE_HOURS_CONTEXT_RE.search(win):
            continue
        if not _PRICE_CONTEXT_RE.search(win):
            continue
        cur_hits = _extract_currency_prices(win)
        tariff_hits = _extract_tariff_numbers(win) if (_PRICE_TABLE_CUE_RE.search(win) and _PRICE_CATEGORY_RE.search(win)) else []
        win_amounts = {num for _, _, num, _ in cur_hits} | {num for _, _, num in tariff_hits}
        if not win_amounts:
            continue
        amount_overlap = len(wanted_amounts & win_amounts) if wanted_amounts else 0
        all_wanted = 1 if (wanted_amounts and wanted_amounts <= win_amounts) else 0
        anchor_wanted = 1 if (anchor_num and anchor_num in wanted_amounts) else 0
        has_cur = 1 if cur_hits else 0
        has_adult = 1 if _PRICE_ADULT_RE.search(win) else 0
        near_anchor = compact[max(0, a_start - 40):min(len(compact), a_end + 30)]
        not_rental = 0 if (_PRICE_RENTAL_ONLY_RE.search(near_anchor) and not quote_wants_rental) else 1
        # Check place words near the anchor/heading (first half of window), not a trailing next-card heading
        head_words = _significant_words(win[:max(100, len(win) // 2)])
        word_hits = len(place_words & head_words) + len(quote_words & _significant_words(win))
        score = (not_rental, all_wanted, has_adult, amount_overlap, anchor_wanted, has_cur, word_hits, -a_start)
        if best_score is None or score > best_score:
            best_score = score
            best_win = win
    return best_win


def extract_page_price(text: str, *, place_name: str | None = None, limit: int = 220) -> str | None:
    """Service self-fetch (Route A Gamma): extract a short verbatim ticket/admission price excerpt from a page."""
    return price_excerpt(text, "", place_name=place_name, limit=limit)


def can_adopt_price_excerpt(host_quote: str, excerpt: str | None, *, page_text: str | None = None) -> tuple[bool, str | None]:
    """Whether Route A (Beta) may adopt the page's verbatim `excerpt` when a venue price quote was paraphrased.
    Requires non-empty claimed price amounts, EVERY claimed amount present in valid non-noise price sections of
    the fetched page (and at least one in `excerpt`), and no currency conflict."""
    if not excerpt:
        return False, "no ticket price excerpt found on the fetched page"
    host_amounts, host_cur = extract_price_amounts(host_quote)
    if not host_amounts:
        return False, "the quote contains no concrete ticket price amount to match against the page"
    excerpt_amounts, excerpt_cur = extract_price_amounts(excerpt)
    if not excerpt_amounts:
        return False, "the fetched page excerpt contains no ticket price amount"
    page_amounts, page_cur = _page_valid_price_amounts(page_text) if page_text else (excerpt_amounts, excerpt_cur)
    valid_amounts = excerpt_amounts | page_amounts
    missing = host_amounts - valid_amounts
    if missing:
        return False, f"claimed price amount(s) {', '.join(sorted(missing))} are not in the page's price table"
    if not (host_amounts & excerpt_amounts):
        return False, "claimed price amounts did not overlap the page's primary price excerpt"
    valid_cur = excerpt_cur | page_cur
    if host_cur and valid_cur and not (host_cur & valid_cur):
        return False, f"claimed currency {', '.join(sorted(host_cur))} contradicts page currency {', '.join(sorted(valid_cur))}"
    return True, None


_LINK_HOURS_RE = re.compile(
    r"oeffnungszeiten|öffnungszeiten|betriebszeiten|opening[-_ ]?hours|operating[-_ ]?hours|timetable|fahrplan|\bhours\b",
    re.I,
)
_LINK_PRICE_RE = re.compile(
    r"preisliste|preise|prices?|tariffs?|tarife|admission|eintritt|tickets?",
    re.I,
)
_LINK_AVOID_RE = re.compile(
    r"restaurant|bistro|gastro|shop|jobs|karriere|career|parken|parking|impressum|imprint|"
    r"datenschutz|privacy|agb|terms|cookie|voucher|gutschein|event|news|blog|presse|press",
    re.I,
)
_NON_HTML_EXT_RE = re.compile(r"\.(?:pdf|jpe?g|png|gif|svg|webp|zip|ics|mp4|mp3)$", re.I)


def _norm_host(url: str) -> str:
    host = (urlsplit(url).hostname or "").lower()
    return host[4:] if host.startswith("www.") else host


def pick_same_origin_link(base_url: str, links: tuple[tuple[str, str], ...] | list[tuple[str, str]],
                          *, kind: str, place_hint: str = "") -> str | None:
    """Pick at most one same-origin subpage link for `kind` ('hours' or 'price') from a fetched page's anchors."""
    pattern = _LINK_HOURS_RE if kind == "hours" else _LINK_PRICE_RE
    base_host = _norm_host(base_url)
    base_norm = base_url.split("#")[0].rstrip("/")
    base_segs = {s for s in urlsplit(base_url).path.lower().split("/") if len(s) >= 3}
    hint_words = _significant_words(place_hint)
    place_is_food = bool(re.search(r"restaurant|bistro|cafe|café|gastro|food|dining", place_hint, re.I))
    best_score = None
    best_url: str | None = None
    seen: set[str] = set()
    for href, label in links:
        if not href or href.startswith(("#", "mailto:", "tel:", "javascript:")):
            continue
        full = urljoin(base_url, href).split("#")[0]
        parts = urlsplit(full)
        if parts.scheme not in ("http", "https") or _norm_host(full) != base_host:
            continue
        try:
            public_url(full)
        except ValueError:
            continue
        if full.rstrip("/") == base_norm or _NON_HTML_EXT_RE.search(parts.path):
            continue
        if full in seen:
            continue
        seen.add(full)
        combined = f"{parts.path} {label}"
        if not pattern.search(combined):
            continue
        avoid = bool(_LINK_AVOID_RE.search(combined)) and not place_is_food
        if avoid:
            continue
        path_segs = {s for s in parts.path.lower().split("/") if len(s) >= 3}
        # Prefer dedicated hours/tariff URLs over generic /tickets/ landing pages
        exact_path = 1 if pattern.search(parts.path) else 0
        specific_price = 1 if (kind == "price" and re.search(r"preis|price|tariff|tarif", parts.path, re.I)) else 0
        shared_prefix = len(base_segs & path_segs)
        hint_overlap = len(hint_words & _significant_words(combined))
        score = (exact_path, specific_price, hint_overlap, shared_prefix, -len(parts.path))
        if best_score is None or score > best_score:
            best_score = score
            best_url = full
    return best_url


class PageReader:
    def __init__(self, *, client: httpx.AsyncClient | None = None, timeout: float = 10, max_bytes: int = 3_000_000,
                 redirects: int = 4, check_address: bool = True):
        self.client = client or httpx.AsyncClient()
        self.owns_client = client is None
        self.timeout = timeout
        self.max_bytes = max_bytes
        self.redirects = redirects
        self.check_address = check_address
        self.user_agent = user_agent()

    @asynccontextmanager
    async def _first_answer(self, addresses: list[Pinned]) -> AsyncIterator[httpx.Response]:
        headers = {"User-Agent": self.user_agent, "Accept": "text/html,text/plain;q=0.9"}
        for left, address in enumerate(addresses, 1 - len(addresses)):
            request = self.client.build_request("GET", address.url, headers=headers | address.headers, timeout=self.timeout,
                                                extensions=address.extensions)
            try:
                response = await self.client.send(request, stream=True, follow_redirects=False)
            except NO_ANSWER:
                if left == 0:
                    raise
                continue
            try:
                yield response
            finally:
                await response.aclose()
            return

    async def fetch(self, url: str) -> FetchedPage:
        original = url
        for _ in range(self.redirects + 1):
            try:
                public_url(url)
            except ValueError as error:
                raise PageUnavailable(f"{url}: {error}") from None
            addresses = await _public_addresses(url) if self.check_address else [Pinned(httpx.URL(url), {}, {})]
            try:
                async with self._first_answer(addresses) as response:
                    if response.is_redirect and response.headers.get("location"):
                        url = urljoin(url, response.headers["location"])
                        continue
                    if response.status_code >= 400:
                        raise PageUnavailable(f"the page answered HTTP {response.status_code}")
                    content_type = response.headers.get("content-type", "").lower()
                    if not any(kind in content_type for kind in ("html", "text/plain", "xml")):
                        raise PageUnavailable(f"not an HTML or text page ({content_type or 'no content type'})")
                    body = bytearray()
                    async for chunk in response.aiter_bytes():
                        body.extend(chunk)
                        if len(body) > self.max_bytes:
                            raise PageUnavailable(f"the page is larger than {self.max_bytes} bytes")
                    decoded = body.decode(response.encoding or "utf-8", errors="replace")
                    return parse_page(original, decoded, content_type, final_url=url)
            except httpx.HTTPError as error:
                raise PageUnavailable(f"the page could not be fetched: {type(error).__name__}") from None
        raise PageUnavailable("too many redirects")

    async def text(self, url: str) -> str:
        return (await self.fetch(url)).text

    async def aclose(self):
        if self.owns_client:
            await self.client.aclose()
