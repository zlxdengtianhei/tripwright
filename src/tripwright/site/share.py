"""The page friends read: the committed plan as a static site (D-83).

A home page (intro, route, map, one row per day) and one page per day: key times, a figure, places to go with a map
link each, how to get around, then the details folded. The places to go carry numbered pins, the same on the figure
(`figure`); the look is a scheme (`theme`). The home page includes booking tasks and return times from selected public fields.
Private references are used only by the privacy scan.

By default the page shows the plan as the private repository has it (the user, 2026-12-12: privacy is not the main
burden; the trip, the search results, the travellers and the addresses go public, because a wrong address on the way
there costs more): people by name, a place to stay by its name and address with a map link, flight numbers as written.
The user chooses whether a trip gets a page at all (site/publish.py). The scan then stops only what someone holding
the page could use directly (`privacy.PUBLIC_BLOCKS`: keys and tokens, payment cards, identity documents, booking and
ticket references, and a word of the user's own list).

`redact=True` (`redact: true` in share.yaml) keeps the older rewrites, from the trip's own records:
- every person in `profile/people.yaml` and the plan's `people` becomes a code (Traveler A / 旅伴 A), the user too;
- a place to stay loses its name, address and coordinates: "a hostel in 1100 Wien" / "1100 Wien 的青旅"; the way in
  and out of it is written as for any other place, but minutes of walking from the door and door wording are cut;
- a flight number becomes "flight" / "航班";
and its stricter scan: a name, a stay's name or a flight number the scan still finds is swapped for its generic word
and the page is kept; an email or a phone number stops the build too.

The pages are written to a new folder beside the output and scanned there (`scan_tree`). A finding that stops the
build leaves the old output as it was, and names its category and page, never the value. Only a clean folder replaces
the output, in one rename.

English is the default language. Program words are bilingual; the user's own words (Chinese in the plan) are shown in
English from `english` (rewritten Chinese → English, supplied by the agent), else as they are, and listed in
`untranslated` so the agent can fill them in and build again.
"""
from __future__ import annotations

import re
import shutil
import tempfile
from dataclasses import dataclass
import json
from datetime import date, datetime, timezone
from zoneinfo import ZoneInfo
from pathlib import Path
from urllib.parse import parse_qsl, quote, unquote, urlparse, urlsplit

from jinja2 import DictLoader, Environment, select_autoescape
from markupsafe import Markup, escape

from . import figure as fig, privacy, theme as themes
from .assets import SHARE_SCRIPT
from .privacy import (POLICY_WORD, Policy, PrivacyError, STAY_WORDS, flight_numbers, phone_digits, phone_numbers, redact,
                      scan_text, stay_text, swap_words)
from .templates import SHARE_BASE, SHARE_DAY, SHARE_FIGURE, SHARE_INDEX, SHARE_LOG

MARKER = ".tripwright-share"
CJK = re.compile(r"[　-〿㐀-鿿＀-￯]")
# kinds of place that are someone's bed: never named, never on a map
STAY_KINDS = {"住宿": ("酒店", "hotel"), "住处": ("酒店", "hotel"), "酒店": ("酒店", "hotel"), "lodging": ("酒店", "hotel"),
              "hotel": ("酒店", "hotel"), "accommodation": ("酒店", "hotel"), "stay": ("酒店", "hotel"), "青旅": ("青旅", "hostel"),
              "hostel": ("青旅", "hostel"), "公寓": ("公寓", "apartment"), "apartment": ("公寓", "apartment"), "airbnb": ("公寓", "apartment"),
              "民宿": ("民宿", "guesthouse"), "guesthouse": ("民宿", "guesthouse"), "pension": ("民宿", "guesthouse"),
              "home": ("住处", "home"), "家": ("住处", "home"), "residence": ("住处", "home"), "private": ("住处", "home")}
# names that are already codes or pronouns: shown as codes in lists, never searched for in text
PLACEHOLDER = re.compile(r"^(?:我|你|me|i|本人|自己|(?:同行人?|队友|旅伴|朋友|traveler|traveller|companion|mate|friend)\s*[A-Za-z0-9]{0,3})$", re.I)
GENERIC = {"hotel", "hostel", "apartment", "apartments", "apartmenthaus", "haus", "house", "inn", "guesthouse", "pension", "gasthof",
           "gasthaus", "residence", "suites", "rooms", "room", "city", "central", "centre", "center", "zentrum", "the", "and", "und",
           "boutique", "design", "budget", "garni", "home", "studio", "flat"}
KINDS = {"visit": ("去玩", "Visit"), "travel": ("路上", "Getting around"), "meal": ("吃饭", "Meal"), "flex": ("自由安排", "Free time"),
         "anchor": ("要准时", "Fixed time"), "reserve": ("留出时间", "Time set aside")}
WEEKDAYS = (("周一", "Mon"), ("周二", "Tue"), ("周三", "Wed"), ("周四", "Thu"), ("周五", "Fri"), ("周六", "Sat"), ("周日", "Sun"))
MONTHS = ("Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec")


class ShareBlocked(PrivacyError):
    """The scan found private data; `findings` maps each category to the pages it was on (no values)."""

    def __init__(self, findings: dict[str, list[str]]):
        self.findings = findings
        parts = "; ".join(f"{category} ({', '.join(pages)})" for category, pages in findings.items())
        super().__init__(f"Share page blocked, nothing replaced: {parts}")


@dataclass(frozen=True)
class Text:
    zh: str
    en: str
    translated: bool = True


def is_stay(place: dict | None) -> bool:
    return bool(place) and str(place.get("kind") or "").strip().casefold() in STAY_KINDS


DISTRICT = re.compile(r"(?:district|bezirk|ward|kerület)\b|\b(?:\d{1,2}\.?\s*)?(?:kerület|bezirk)", re.I)


def stay_area(place: dict) -> str:
    """The district a stay is in: its `district`, else the postcode and town at the end of its address, else a part of
    the address that names a district ("District X", then the area it is in), else its area."""
    if place.get("district"):
        return str(place["district"])
    segments = str(place.get("name_local") or "").split(",")[1:]
    for segment in reversed(segments):
        if re.fullmatch(r"\d{4,5}\s+[^\d,]+", segment.strip()):
            return segment.strip()
    for segment in segments:
        if DISTRICT.search(segment):
            return f"{segment.strip()}, {place.get('area')}"
    return str(place.get("area") or "")


def article(word: str) -> str:
    return "an" if word[:1].lower() in "aeiou" else "a"


def _tokens(text: str) -> list[str]:
    return [token.strip("()（）[]·.;:") for token in re.split(r"[\s,，、/]+", text) if token.strip("()（）[]·.;:")]


@dataclass
class Rules:
    """What the trip's own records say is private, as two rewrite policies (Chinese and English words) and one scan.
    `codes` are the words a person is shown by: the name, or Traveler A / 旅伴 A when `redact`."""
    zh: Policy
    en: Policy
    codes: dict[str, tuple[str, str]]
    redact: bool = True

    @classmethod
    def of(cls, plan: dict, people: list[dict] = (), extra: Policy | None = None, *, redact: bool = True) -> "Rules":
        persons = {}
        for person in [*plan.get("people", []), *people]:
            persons.setdefault(person.get("id") or person.get("name"), person)
        if not redact:
            return cls.full(plan, persons, extra)
        zh, en = Policy(flight="航班"), Policy(flight="flight")
        codes = {}
        for index, (identifier, person) in enumerate(persons.items()):
            letter = chr(ord("A") + index) if index < 26 else str(index + 1)
            codes[identifier] = (f"旅伴 {letter}", f"Traveler {letter}")
            name = str(person.get("name") or "").strip()
            for word in dict.fromkeys(filter(None, (name, *map(str, person.get("aliases") or ())))):
                # a placeholder such as "队友 1" is replaced but not denied; a bare pronoun such as "我" is left alone
                placeholder = bool(PLACEHOLDER.match(word))
                if placeholder and not (re.search(r"[A-Za-z0-9]$", word) and len(word) > 2):
                    continue
                zh.add(word, codes[identifier][0], "person name", deny=not placeholder)
                en.add(word, codes[identifier][1], "person name", deny=not placeholder)
        places = plan.get("places", [])
        # a phone number on a place record that is not a stay is that business's published number
        for place in places:
            if not is_stay(place):
                for value in _strings(place):
                    for number in phone_numbers(value):
                        zh.public_phones.add(phone_digits(number))
                        en.public_phones.add(phone_digits(number))
        public = " ".join(str(place.get(key) or "") for place in places if not is_stay(place) for key in ("name", "name_local", "area"))
        public = (public + " " + " ".join(map(str, plan.get("areas", []))) + " " +
                  " ".join(str(day.get("area") or "") for day in plan.get("days", []))).casefold()
        for place in filter(is_stay, places):
            area = stay_area(place).casefold()
            shown = {area, *(part.strip() for part in area.split(","))}
            words = {str(place[key]) for key in ("name", "name_local") if place.get(key)}
            segments = [segment.strip() for segment in str(place.get("name_local") or "").split(",") if segment.strip()]
            # the name and the street; the district, town or country after them stay public
            words.update(segment for segment in segments[:2] if segment.casefold() not in shown and segment.casefold() not in public)
            for source in (segments[:2] if segments else []) + [str(place.get("name") or "")]:
                for token in _tokens(source):
                    folded = token.casefold()
                    if (len(token) >= 4 and not CJK.search(token) and folded not in GENERIC and folded not in area
                            and not re.fullmatch(r"[\d-]+", token) and folded not in public):
                        words.add(token)
            for value in place.get("coords") or []:
                if re.search(r"\.\d{4,}", str(value)):
                    words.add(str(value))
            for word in words:
                zh.add(word, "住处", "lodging")
                en.add(word, "our stay", "lodging")
        for booking in plan.get("bookings", []):
            texts = [str(booking.get(key) or "") for key in ("what", "line", "number", "flight")]
            if str(booking.get("kind") or "").casefold() in ("flight", "航班", "机票"):
                for text in texts:
                    for number in {*flight_numbers(text), *BOOKED_FLIGHT.findall(text)}:
                        zh.add(number, "航班", "flight number")
                        en.add(number, "flight", "flight number")
            for key, value in _private_fields(booking):
                zh.add(value, None, "order-like identifier")
                en.add(value, None, "order-like identifier")
        _extend(zh, en, extra)
        return cls(zh=zh, en=en, codes=codes)

    @classmethod
    def full(cls, plan: dict, persons: dict, extra: Policy | None) -> "Rules":
        """The plan as it is: people by name, nothing rewritten; the scan looks for `PUBLIC_BLOCKS` and the values a
        booking keeps under order-like keys (its reference, its confirmation number)."""
        zh, en = Policy(blocks=privacy.PUBLIC_BLOCKS), Policy(blocks=privacy.PUBLIC_BLOCKS)
        codes = {}
        for index, (identifier, person) in enumerate(persons.items()):
            letter = chr(ord("A") + index) if index < 26 else str(index + 1)
            name = str(person.get("name") or "").strip()
            codes[identifier] = (name, name) if name else (f"旅伴 {letter}", f"Traveler {letter}")
        for booking in plan.get("bookings", []):
            for _, value in _private_fields(booking):
                zh.add(value, None, "booking reference")
                en.add(value, None, "booking reference")
        _extend(zh, en, extra)
        return cls(zh=zh, en=en, codes=codes, redact=False)


def _extend(zh: Policy, en: Policy, extra: Policy | None):
    """The user's own list (a word, or a word => its replacement) on top of the trip's rules."""
    if extra is not None:
        for policy in (zh, en):
            policy.replacements.extend(extra.replacements)
            policy.forbidden.extend(extra.forbidden)
            policy.categories.update(extra.categories)


# in a flight booking's own words any designator counts, also one that looks like a train (EN 8811) or ICAO (RYR755)
BOOKED_FLIGHT = re.compile(r"(?<![A-Za-z0-9])(?:[A-Z]{2,3}|[A-Z][0-9]|[0-9][A-Z])\s?\d{1,4}[A-Z]?(?![A-Za-z0-9])")
ORDER_KEYS = re.compile(r"order|reference|^ref$|confirmation|pnr|booking_?(?:no|number|code|id)|ticket_?(?:no|number)|locator|voucher", re.I)


def _strings(record):
    if isinstance(record, dict):
        for value in record.values():
            yield from _strings(value)
    elif isinstance(record, list):
        for value in record:
            yield from _strings(value)
    elif isinstance(record, str):
        yield record


def _private_fields(record, key: str = ""):
    """Values under order-like keys in a booking (and its fares), however deeply nested."""
    if isinstance(record, dict):
        for name, value in record.items():
            yield from _private_fields(value, name)
    elif isinstance(record, list):
        for value in record:
            yield from _private_fields(value, key)
    elif record not in (None, "") and ORDER_KEYS.search(key) and re.search(r"\d", str(record)) and len(str(record)) >= 5:
        yield key, str(record)


class Words:
    """Bilingual texts for the templates; remembers which Chinese texts had no English."""

    def __init__(self, rules: Rules, english: dict[str, str] | None):
        self.rules = rules
        self.english = {}
        for key, value in (english or {}).items():
            if value:
                # a key written with a name in it is found as the rewritten text the page shows
                self.english[redact(str(key).strip(), rules.zh)] = str(value)
        self.untranslated: dict[str, None] = {}

    def __call__(self, text, english: str | None = None) -> Text | None:
        if text is None or str(text).strip() == "":
            return None
        zh = redact(str(text).strip(), self.rules.zh)
        given = english if english is not None else self.english.get(zh)
        if given is None and CJK.search(zh):
            self.untranslated[zh] = None
            return Text(zh=zh, en=zh, translated=False)
        return Text(zh=zh, en=redact(given if given is not None else str(text).strip(), self.rules.en))

    def pair(self, zh: str, en: str) -> Text:
        return Text(zh=zh, en=en)


def _date_words(day: str, number: int) -> tuple[Text, Text, Text, str]:
    value = date.fromisoformat(day)
    weekday, month = WEEKDAYS[value.weekday()], MONTHS[value.month - 1]
    short = Text(zh=f"{value.month}月{value.day}日", en=f"{value.day} {month}")
    long = Text(zh=f"{value.month}月{value.day}日 {weekday[0]}", en=f"{weekday[1]} {value.day} {month}")
    label = Text(zh=f"第 {number} 天 · {weekday[0]}", en=f"Day {number} · {weekday[1]}")
    return short, long, label, f"{value.month}/{value.day}"


def _span(start: str, end: str) -> Text:
    first, last = date.fromisoformat(str(start)), date.fromisoformat(str(end))
    zh = f"{first.year} 年 {first.month} 月 {first.day} 日 — {last.month} 月 {last.day} 日"
    en = f"{first.day} {MONTHS[first.month - 1]} – {last.day} {MONTHS[last.month - 1]} {last.year}"
    return Text(zh=zh, en=en)


def _quiet(item: Text | None) -> Text | None:
    """A text of a segment that starts or ends at a stay: the text without what pins the stay to one point (walking
    minutes from the door, door wording), in both languages; None when nothing is left in one of them."""
    if item is None:
        return None
    zh, en = stay_text(item.zh), stay_text(item.en)
    return Text(zh=zh, en=en, translated=item.translated) if zh and en else None


def _json(data) -> str:
    """JSON for a script tag: no `<`, `>` or `&`, and the characters as they are (a scan reads them)."""
    return json.dumps(data, ensure_ascii=False).replace("<", "\\u003c").replace(">", "\\u003e").replace("&", "\\u0026")


def map_url_for(local: str, coords=None) -> str:
    """Google Maps link: exact coordinates when stored (e.g. a trailhead), else a search by the local name."""
    if coords and len(coords) >= 2 and coords[0] is not None and coords[1] is not None:
        lat = f"{float(coords[0]):.6f}".rstrip("0").rstrip(".")
        lon = f"{float(coords[1]):.6f}".rstrip("0").rstrip(".")
        return f"https://www.google.com/maps/search/?api=1&query={lat},{lon}"
    return "https://www.google.com/maps/search/?api=1&query=" + quote(local)


_MD_LINK = re.compile(r"^\[([^\]]+)\]\((https?://[^\s)]+)\)$")
_PREFIX_LINK = re.compile(r"^(.+?)\s*[:：]\s*(https?://\S+)$")


def _safe_http_url(raw: str) -> str | None:
    candidate = raw.strip()
    parsed = urlparse(candidate)
    if parsed.scheme.lower() not in ("http", "https") or not parsed.netloc:
        return None
    if any(ch.isspace() for ch in candidate):
        return None
    return candidate


def _place_links(raw_links, words: Words, map_url: str) -> list[dict]:
    """Safe http/https links from place.links; non-web schemes (tel:, mailto:, javascript:) and non-URLs are dropped."""
    out: list[dict] = []
    seen = {map_url}
    for entry in raw_links or ():
        if not isinstance(entry, str):
            continue
        text = entry.strip()
        if not text:
            continue
        label_raw: str | None = None
        url: str | None = None
        if match := _MD_LINK.fullmatch(text):
            label_raw, url = match.group(1).strip(), _safe_http_url(match.group(2))
        elif match := _PREFIX_LINK.fullmatch(text):
            if not text.lower().startswith(("http://", "https://")):
                label_raw, url = match.group(1).strip(), _safe_http_url(match.group(2))
            else:
                url = _safe_http_url(text)
        else:
            url = _safe_http_url(text)
        if not url or url in seen:
            continue
        seen.add(url)
        host = (urlparse(url).hostname or url).removeprefix("www.")
        if label_raw:
            bilingual = words(label_raw)
            out.append(dict(url=url, label=bilingual if bilingual is not None else host, bilingual=bilingual is not None))
        else:
            out.append(dict(url=url, label=host, bilingual=False))
    return out


_EXTRA_SLUG = re.compile(r"^[a-z0-9][a-z0-9_-]{0,79}$")
_SCHEME_CHARS = re.compile(r"^[a-zA-Z][a-zA-Z0-9+.-]*$")
_KEY_PARAM_NAMES = frozenset({
    "key", "apikey", "api_key", "urlkey", "url_key",
    "token", "accesstoken", "access_token", "idtoken", "id_token", "refreshtoken", "refresh_token",
    "auth", "authtoken", "auth_token", "authorization",
    "secret", "clientsecret", "client_secret", "privatekey", "private_key",
    "password", "passwd", "pwd", "sig", "signature", "jwt", "bearer", "credential",
})
_KEY_PARAM_SEGMENTS = frozenset({
    "apikey", "token", "secret", "password", "passwd", "pwd", "jwt", "bearer", "credential", "signature",
})


def _is_key_param_name(raw_name: str) -> bool:
    cleaned = raw_name.strip().rstrip("[]")
    if not cleaned:
        return False
    normalized = re.sub(r"([a-z0-9])([A-Z])", r"\1_\2", cleaned).lower()
    normalized = re.sub(r"[-_]+", "_", normalized).strip("_")
    if normalized in _KEY_PARAM_NAMES or normalized.endswith(("_key", "_token", "_secret", "_sig", "_auth", "_pwd")):
        return True
    return any(part in _KEY_PARAM_SEGMENTS for part in normalized.split("_"))


def _looks_like_token_value(raw_value: str) -> bool:
    value = raw_value.strip()
    if not value:
        return False
    if any(pattern.search(value) for pattern in privacy.CREDENTIAL):
        return True
    if re.fullmatch(r"[0-9a-fA-F]{16,}", value):
        return True
    if len(value) >= 20 and re.fullmatch(r"[A-Za-z0-9+/=._~-]+", value):
        has_alpha = bool(re.search(r"[A-Za-z]", value))
        has_digit = bool(re.search(r"\d", value))
        mixed_case_single = (
            bool(re.search(r"[a-z]", value))
            and bool(re.search(r"[A-Z]", value))
            and not re.fullmatch(r"[A-Za-z]+(?:[-_][A-Za-z]+)+", value)
        )
        if (has_alpha and has_digit) or mixed_case_single:
            return True
    return False


def _query_has_key(query: str) -> bool:
    if not query:
        return False
    decoded = unquote(query)
    if any(pattern.search(decoded) for pattern in privacy.CREDENTIAL):
        return True
    for raw_key, raw_value in parse_qsl(query, keep_blank_values=True):
        if _is_key_param_name(raw_key) or _looks_like_token_value(raw_value):
            return True
        if not raw_value and _looks_like_token_value(raw_key):
            return True
    return False


def _has_key_like_query(query: str, fragment: str) -> bool:
    if _query_has_key(query):
        return True
    if not fragment:
        return False
    decoded_fragment = unquote(fragment)
    if any(pattern.search(decoded_fragment) for pattern in privacy.CREDENTIAL):
        return True
    return "=" in fragment and _query_has_key(fragment.lstrip("?"))


def _https_origin(url: str | None) -> tuple[str, int] | None:
    if not isinstance(url, str) or not url.strip():
        return None
    try:
        parsed = urlsplit(url.strip())
        port = parsed.port or 443
    except ValueError:
        return None
    if parsed.scheme.lower() != "https" or not parsed.hostname or parsed.username or parsed.password:
        return None
    return parsed.hostname.lower(), port


def _validate_extra_href(raw_href, site_origin: tuple[str, int] | None) -> tuple[str | None, str | None]:
    if not isinstance(raw_href, str) or not raw_href.strip():
        return None, "href must be a non-empty string"
    href = raw_href.strip()
    if any(ch.isspace() or ord(ch) < 32 or ord(ch) == 127 or ch in '\\"\'<>' for ch in href):
        return None, "href contains disallowed characters"
    if href.startswith("//") or unquote(href).startswith(("//", "\\\\", "/\\", "\\/")):
        return None, "protocol-relative href is not allowed"
    try:
        parsed = urlsplit(href)
    except ValueError:
        return None, "malformed href"
    if parsed.scheme:
        scheme = parsed.scheme.lower()
        if scheme != "https":
            label = scheme if _SCHEME_CHARS.fullmatch(scheme) else "unknown"
            return None, f"disallowed scheme '{label}:' (only relative paths or same-site https)"
        try:
            port = parsed.port or 443
        except ValueError:
            return None, "malformed https port"
        if parsed.username or parsed.password or not parsed.hostname:
            return None, "invalid https address"
        if site_origin is None:
            return None, "external domain cannot be verified without a public site URL; use a relative path"
        if (parsed.hostname.lower(), port) != site_origin:
            return None, "external domain is not allowed (must match the public page site)"
    else:
        if parsed.netloc:
            return None, "external domain is not allowed"
        if ":" in re.split(r"[/?#]", href, maxsplit=1)[0]:
            return None, "disallowed scheme (only relative paths or same-site https)"
    if _has_key_like_query(parsed.query, parsed.fragment):
        return None, "query parameter looks like a key or token"
    return href, None


def _extra_links(raw, words: Words, *, pages_url: str | None = None) -> tuple[list[dict], list[dict]]:
    """Parse and validate share.yaml `extra_links` in one place; templates read only the returned `links`.
    Skipped items carry safe identifiers (`slug` or `#index`) and reasons, never raw hrefs or query parameter values."""
    if raw is None:
        return [], []
    if not isinstance(raw, list):
        return [], [dict(slug="extra_links", why="extra_links must be a list")]
    site_origin = _https_origin(pages_url)
    links: list[dict] = []
    skipped: list[dict] = []
    seen_slugs: set[str] = set()
    for index, item in enumerate(raw, 1):
        fallback_id = f"#{index}"
        if not isinstance(item, dict):
            skipped.append(dict(slug=fallback_id, why="entry must be a mapping"))
            continue
        raw_slug = item.get("slug")
        slug = raw_slug.strip() if isinstance(raw_slug, str) else ""
        if not slug or not _EXTRA_SLUG.fullmatch(slug):
            skipped.append(dict(slug=fallback_id, why="slug must use lowercase letters, digits, '-' or '_'"))
            continue
        if slug in seen_slugs:
            skipped.append(dict(slug=slug, why="duplicate slug"))
            continue
        raw_zh, raw_en = item.get("title_zh"), item.get("title_en")
        title_zh = raw_zh.strip() if isinstance(raw_zh, str) else ""
        title_en = raw_en.strip() if isinstance(raw_en, str) else ""
        if not title_zh or not title_en:
            skipped.append(dict(slug=slug, why="title_zh and title_en must be non-empty strings"))
            continue
        href, reason = _validate_extra_href(item.get("href"), site_origin)
        if reason is not None or href is None:
            skipped.append(dict(slug=slug, why=reason or "invalid href"))
            continue
        seen_slugs.add(slug)
        links.append(dict(slug=slug, title=words(title_zh, title_en), href=href))
    return links, skipped


_RETURN_TEXT = re.compile(
    r"返程|回程|离境|航班|起飞|火车|列车|机场|\b(?:return|depart(?:s|ure|ing)?|flights?|trains?|airports?)\b", re.I
)


def _essentials_view(plan: dict, words: Words) -> tuple[list[dict], list[dict]]:
    """Project only public scalar fields. Never stringify a whole booking or nested record."""
    from tripwright.checks import departure_clock

    tickets, returns = [], []
    days = plan.get("days") or []
    last = days[-1] if len(days) >= 2 else {}

    def field(item, key):
        value = item.get(key)
        return words(value) if isinstance(value, (str, int)) and not isinstance(value, bool) else None

    def add_return(item, description):
        latest = field(item, "latest_departure")
        travel = item.get("travel_minutes")
        if not latest and item.get("time") and isinstance(travel, int):
            latest = words(departure_clock(item["time"], item.get("buffer_minutes") or 0, travel,
                                           day=last.get("date"), zone=plan.get("timezone")))
        returns.append(dict(date=field(last, "date"), text=description,
                            time=field(item, "departure_time") or field(item, "time") or field(item, "departure"),
                            latest_departure=latest, buffer_minutes=field(item, "buffer_minutes")))

    for anchor in last.get("anchors") or []:
        text = anchor.get("text") or ""
        if (anchor.get("kind") in {"flight", "train", "return", "transport"}
                or isinstance(text, str) and _RETURN_TEXT.search(text)):
            add_return(anchor, field(anchor, "text") or field(anchor, "kind"))

    for booking in plan.get("bookings") or []:
        status = str(booking.get("status") or "").strip().casefold()
        if status in {"cancelled", "canceled"}:
            continue
        if status not in {"booked", "bought", "contacted", "confirmed", "done"}:
            what = field(booking, "what")
            if what:
                tickets.append(dict(what=what, date=field(booking, "date"), due=field(booking, "due"),
                                    status=field(booking, "status"), why_now=field(booking, "why_now")))
        if (last and booking.get("date") == last.get("date")
                and booking.get("kind") in {"flight", "train", "transport", "机票", "车票"}):
            add_return(booking, field(booking, "route") or field(booking, "what") or field(booking, "kind"))
    return tickets, returns


def _view(plan: dict, words: Words, extras: dict | None = None) -> dict:
    rules = words.rules
    extras = extras or {}
    places = {place["id"]: place for place in plan.get("places", [])}
    # a stay is hidden (district and kind only, no point, no walk from the door) only on a redacted page; on a full
    # page it is a place like any other, with its name, address and map link (the user, 2026-12-12: 地址不能搞错)
    hidden = is_stay if rules.redact else (lambda place: False)
    everyone = {person.get("id") or person.get("name") for person in plan.get("people", [])}
    zone = ZoneInfo(plan.get("timezone") or "UTC")
    marks = _changes(extras.get("changes"))

    def who(subject) -> Text:
        if everyone and set(subject or []) >= everyone:
            return words.pair("大家", "Everyone")
        codes = [rules.codes.get(identifier, ("旅伴", "a traveler")) for identifier in subject or []]
        return words.pair("、".join(code[0] for code in codes), ", ".join(code[1] for code in codes))

    def stay_phrase(place: dict) -> Text:
        kind, area = STAY_KINDS[str(place.get("kind")).strip().casefold()], stay_area(place)
        return words.pair(f"{area} 的{kind[0]}", f"{article(kind[1])} {kind[1]} in {area}")

    def place_view(identifier) -> dict | None:
        place = places.get(identifier)
        if place is None:
            return None
        if hidden(place):
            return dict(id=identifier, stay=stay_phrase(place))
        local = redact(str(place.get("name_local") or place.get("name") or ""), rules.en)
        name = words(place.get("name"))
        if name is not None and name.zh == local:
            name = None
        coords = list(place.get("coords") or []) or None
        url = map_url_for(local, coords)
        return dict(id=identifier, stay=None, local=local, name=name, coords=coords,
                    map_url=url, links=_place_links(place.get("links"), words, url))

    def block_view(block: dict, quiet: bool = False, arriving: bool = False) -> dict:
        place = place_view(block.get("place"))
        kind = KINDS.get(block.get("kind"), (str(block.get("kind") or ""), str(block.get("kind") or "")))
        scrub = _quiet if quiet else (lambda item: item)
        has_text = False
        if place and place["stay"]:
            title = place["stay"]
        elif place:
            title = place["name"] or words(place["local"])
        else:
            # a segment that starts or ends at the stay is written as any other, without what pins the stay to a point
            title = scrub(words(block.get("text")))
            has_text = title is not None
            title = title or (words.pair("回住处", "Back to the lodging") if quiet and arriving else None) \
                or (words.pair("从住处出发", "From the lodging") if quiet else None) or words.pair(*kind)
        how = []
        if block.get("mode"):
            mode = scrub(words(block.get("mode")))
            if mode:
                how.append(mode)
        if block.get("line") and not any(str(block["line"]) in part for item in how for part in (item.zh, item.en)):
            line = scrub(words(block["line"]))
            if line:
                how.insert(0, line)
        if block.get("walk_minutes") and not block.get("mode") and not quiet:
            how.append(words.pair(f"步行 {block['walk_minutes']} 分钟", f"{block['walk_minutes']} min walk"))
        text = words(block.get("text")) if place else None
        return dict(key=str(block.get("kind") or ""), certainty=str(block.get("certainty") or ""),
                    start=block.get("start"), end=block.get("end"), kind=words.pair(*kind),
                    title=title, has_text=has_text, text=scrub(text), place=place,
                    how=words.pair(" · ".join(item.zh for item in how), " · ".join(item.en for item in how)) if how else None,
                    note=scrub(words(block.get("note"))),
                    options=[view for view in map(place_view, block.get("options") or []) if view and not view["stay"]])

    def quiet_flags(blocks: list, base_is_stay: bool) -> list[tuple[bool, bool]]:
        """Per timeline block: (it starts or ends at a stay, and the stay is the arriving end). A block touches the stay
        when its own place is one, its neighbour's is, its words name the lodging, or it is the day's first move out of
        the stay the day is based at."""
        flags = []
        for index, block in enumerate(blocks):
            here = places.get(block.get("place"))
            before = places.get(blocks[index - 1].get("place")) if index else None
            after = places.get(blocks[index + 1].get("place")) if index + 1 < len(blocks) else None
            if not rules.redact:
                flags.append((False, False))
                continue
            arriving = is_stay(here) or any(
                re.search(r"回|back", f"{words(blocks[index].get(key)).zh} {words(blocks[index].get(key)).en}", re.I)
                for key in ("text", "note") if words(blocks[index].get(key)))
            # a block with its own public place (a visit, a meal) is not the way in or out of the stay however it
            # sits in the list, and its note may name the lodging as a landmark; a block without one (or a travel
            # block) is a movement whose ends are its neighbours and whose words may be the stay's own
            movement = block.get("place") is None or str(block.get("kind") or "").casefold() in ("travel", "路上")
            touching = is_stay(here) or (movement and (is_stay(before) or is_stay(after) or any(
                STAY_WORDS.search(f"{words(blocks[index].get(key)).zh} {words(blocks[index].get(key)).en}")
                for key in ("text", "mode", "note") if words(blocks[index].get(key))))) \
                or bool(base_is_stay and index == 0 and movement)
            flags.append((touching, arriving))
        return flags

    def glance(main: dict) -> tuple[list[dict], list[dict]]:
        """From the day's main plan: the places to go and the legs, in time order."""
        stops, legs, seen = [], [], set()
        many = len(main["tracks"]) > 1
        for track in main["tracks"]:
            label = track["who"] if many and not track["everyone"] else None
            for block in track["blocks"]:
                if block["key"] == "travel":
                    signature = (block["start"], block["end"], block["title"].en, block["how"] and block["how"].en)
                    if signature not in seen:
                        seen.add(signature)
                        legs.append(dict(block, who=label))
                    continue
                items = [item for item in ([block["place"]] if block["place"] else block["options"]) if item and not item["stay"]]
                if items:
                    signature = (block["start"], block["end"], tuple(item["id"] for item in items))
                    if signature not in seen:
                        seen.add(signature)
                        stops.append(dict(start=block["start"], end=block["end"], kind=block["key"], certainty=block["certainty"],
                                          spots=items, who=label))
                elif not block["place"] and not block["options"] and block["key"] in ("flex", "visit", "meal") and block["has_text"]:
                    # A placeless flex/visit/meal block (e.g. a hiking loop or walking route) stays visible in time order
                    # under "Places to go", without taking a map pin number.
                    signature = (block["start"], block["end"], block["key"], block["title"].en)
                    if signature not in seen:
                        seen.add(signature)
                        stops.append(dict(start=block["start"], end=block["end"], kind=block["key"], certainty=block["certainty"],
                                          spots=[], text=block["title"], note=block["note"], how=block["how"],
                                          kind_label=block["kind"], who=label))
        return sorted(stops, key=lambda row: row["start"] or ""), sorted(legs, key=lambda row: row["start"] or "")

    def pinned(stops: list[dict], legs: list[dict]) -> dict | None:
        """Number the places to go (the same numbers on the map and in the lists), mark the two ends of each leg, and
        draw the day's figure. Placeless blocks (empty `spots`) stay unnumbered."""
        place_stops = [stop for stop in stops if stop["spots"]]
        if not place_stops:
            return None
        labels = fig.number_stops(place_stops)
        pins, path, branches, last = [], [], [], None
        for stop, numbers in zip(place_stops, labels):
            stop["spots"] = [dict(item, pin=dict(label=label, shape=form)) for item, (label, form) in zip(stop["spots"], numbers)]
            for item, (label, form) in zip(stop["spots"], numbers):
                coords = item["coords"] or [None, None]
                pins.append(fig.Pin(label=label, shape=form, lat=coords[0], lon=coords[1], href=item["map_url"],
                                    names=(item["name"].zh if item["name"] else item["local"], item["name"].en if item["name"] else item["local"])))
            if len(numbers) == 1:
                path.append(numbers[0][0])
                last = numbers[0][0]
            elif last:
                branches += [(last, label) for label, _ in numbers]
        for leg in legs:
            leg["ends"] = fig.leg_ends(leg, place_stops, labels, legs)
        return drawn(fig.Figure(pins=pins, path=path, branches=branches))

    def split_title(title: Text | None) -> tuple[Text | None, Text | None]:
        """"Place: what happens" into the place and the rest, when both languages have the colon."""
        if title is None:
            return None, None
        zh_head, zh_colon, zh_rest = title.zh.partition("：")
        en_head, en_colon, en_rest = title.en.partition(": ")
        if zh_colon and en_colon and zh_rest.strip() and en_rest.strip():
            return Text(zh=zh_head, en=en_head, translated=title.translated), Text(zh=zh_rest, en=en_rest, translated=title.translated)
        return None, None

    days = []
    raw_days = sorted(plan.get("days", []), key=lambda day: day["date"])
    for number, raw in enumerate(raw_days, 1):
        short, long, label, chip = _date_words(raw["date"], number)
        base = places.get(raw.get("base"))
        stay, stay_map, stay_links = None, None, []
        if base is not None and is_stay(base) and not rules.redact:
            shown = place_view(base["id"])
            stay, stay_map, stay_links = shown["name"] or words(shown["local"]), shown["map_url"], shown["links"]
        elif base is not None:
            stay = stay_phrase(base) if is_stay(base) else words.pair(
                f"过夜：{redact(str(base.get('name') or base.get('name_local')), rules.zh)}",
                f"Overnight: {redact(str(base.get('name_local') or base.get('name')), rules.en)}")
        plans = [dict(name=words(item.get("name")), note=words(item.get("note")),
                      tracks=[dict(who=who(track.get("subject")), everyone=who(track.get("subject")).en == "Everyone",
                                   blocks=[block_view(block, quiet=quiet, arriving=arriving)
                                           for block, (quiet, arriving)
                                           in zip(track.get("blocks", []), quiet_flags(track.get("blocks", []), is_stay(base)))])
                              for track in item.get("tracks", [])])
                 for item in raw.get("plans", [])]
        stops, legs = glance(plans[0]) if plans else ([], [])
        figure = pinned(stops, legs)
        days.append(dict(
            date=raw["date"], short=short, long=long, label=label, chip=chip, title=words(raw.get("title")) or long,
            head=None, rest=None,
            area=words(raw.get("area")), sunset=raw.get("sunset"), stay=stay, stay_map=stay_map, stay_links=stay_links,
            notes=words(raw.get("notes")), rain=words(raw.get("rain_plan")),
            anchors=[dict(time=anchor.get("time"), text=words(anchor.get("text")),
                          at=datetime.fromisoformat(f"{raw['date']}T{anchor.get('time')}").replace(tzinfo=zone).isoformat())
                     for anchor in sorted(raw.get("anchors", []), key=lambda anchor: anchor.get("time") or "")],
            stops=stops, legs=legs, figure=figure, plans=plans, marks=marks.get(raw["date"], ()),
            candidates=[dict(name=words(slot), places=[view for view in map(place_view, identifiers) if view])
                        for slot, identifiers in (raw.get("candidates") or {}).items()]))
    codes = sorted(rules.codes[person.get("id") or person.get("name")] for person in plan.get("people", [])
                   if (person.get("id") or person.get("name")) in rules.codes)
    travelers = Text(zh="、".join(code[0] for code in codes), en=", ".join(code[1] for code in codes))
    for day in days:
        day["head"], day["rest"] = split_title(day["title"])
        day["changed"] = _marked(day)
    route = _route(days, extras, words, places, raw_days)
    for index, stop in enumerate(route, 1):
        stop["pin"] = str(index)
    route_figure = drawn(fig.Figure(pins=[fig.Pin(label=stop["pin"], shape="visit", lat=stop["lat"], lon=stop["lon"],
                                                  names=(stop["name"].zh, stop["name"].en), href=stop["href"], external=False)
                                          for stop in route], path=[stop["pin"] for stop in route], dashed=True, legend=False)) \
        if any(stop["lat"] is not None for stop in route) else None
    extra_links, skipped_links = _extra_links(extras.get("extra_links"), words, pages_url=extras.get("pages_url"))
    return dict(trip_title=words(plan.get("title")) or words.pair("行程", "Trip"), days=days, route=route,
                kicker=_span(plan.get("start"), plan.get("end")), intro=words(extras.get("intro")), zone=plan.get("timezone") or "UTC",
                figure=route_figure, redacted=rules.redact, extra_links=extra_links, skipped_links=skipped_links,
                travelers=travelers if len(everyone) > 1 and travelers.en else None)


def drawn(figure: fig.Figure) -> dict:
    """A figure as the template takes it: the sketch, the data for the real map, and what the caption must say."""
    svg, square = fig.sketch(figure)
    unplaced = [dict(label=pin.label, shape=pin.shape, zh=pin.names[0], en=pin.names[1],
                     href=pin.href, external=pin.external) for pin in figure.unplaced()]
    return dict(svg=svg, square=square, missing=figure.missing(), unplaced=unplaced, placed=len(figure.placed()),
                legend=figure.legend, json=_json(fig.data(figure)), live=bool(figure.placed()))


def _changes(changes) -> dict[str, tuple[tuple[str, str], ...]]:
    """What really changed, per date: `changes` in the share extras, each {date, was, now}: the words of the plan that
    were replaced (`was`) and the words that replaced them (`now`). They only mark words the page already prints (struck
    through and inserted); words not on the page are not added."""
    marks: dict[str, list[tuple[str, str]]] = {}
    for change in changes or []:
        when, was, now = str(change.get("date") or ""), str(change.get("was") or "").strip(), str(change.get("now") or "").strip()
        if when and (was or now):
            marks.setdefault(when, []).append((was, now))
    return {when: tuple(pairs) for when, pairs in marks.items()}


def _marked(day: dict) -> bool:
    """Whether a mark of the day finds its words in a text the day page prints."""
    if not day.get("marks"):
        return False
    texts = [anchor["text"] for anchor in day["anchors"]]
    texts += [leg.get(key) for leg in day["legs"] for key in ("title", "how", "note")]
    texts += [block.get(key) for plan in day["plans"] for track in plan["tracks"] for block in track["blocks"]
              for key in ("title", "text", "how", "note")]
    words = [word for pair in day["marks"] for word in pair if word]
    return any(word in text.zh or word in text.en for text in texts if text for word in words)


def _route(days: list[dict], extras: dict, words: Words, places: dict, raw_days: list[dict]) -> list[dict]:
    """Where the trip goes: the stops given with the trip (`route` in the share extras: name, note, leg to the next stop,
    the city's lat/lon, the day to open), else runs of days in one area with the nights at a stay between them."""
    dates = {day["date"] for day in days}
    given = extras.get("route") or []
    if given:
        return [dict(name=words(stop.get("name")), note=words(stop.get("note")), leg=words(stop.get("leg")),
                     lat=stop.get("lat"), lon=stop.get("lon"),
                     href=f"{stop['day']}.html" if stop.get("day") in dates else None)
                for stop in given if stop.get("name")]
    runs: list[list[int]] = []
    for index, raw in enumerate(raw_days):
        if runs and raw_days[runs[-1][-1]].get("area") == raw.get("area"):
            runs[-1].append(index)
        else:
            runs.append([index])
    route = []
    for run in runs:
        first, last = date.fromisoformat(raw_days[run[0]]["date"]), date.fromisoformat(raw_days[run[-1]]["date"])
        nights = sum(1 for index in run if is_stay(places.get(raw_days[index].get("base"))))
        points = [place["coords"] for index in run for block in _blocks(raw_days[index]) if (place := places.get(block.get("place")))
                  and not is_stay(place) and place.get("coords")]
        span = (f"{first.day}–{last.day} {MONTHS[last.month - 1]}" if first.month == last.month else
                f"{first.day} {MONTHS[first.month - 1]} – {last.day} {MONTHS[last.month - 1]}") if first != last else \
            f"{first.day} {MONTHS[first.month - 1]}"
        zh_span = f"{first.month} 月 {first.day}—{last.day} 日" if first != last and first.month == last.month else \
            f"{first.month} 月 {first.day} 日—{last.month} 月 {last.day} 日" if first != last else f"{first.month} 月 {first.day} 日"
        note = words.pair(zh_span + (f" · 住 {nights} 晚" if nights else ""), span + (f" · {nights} night{'s' * (nights != 1)}" if nights else ""))
        route.append(dict(name=words(raw_days[run[0]].get("area")), note=note, leg=None,
                          lat=sum(point[0] for point in points) / len(points) if points else None,
                          lon=sum(point[1] for point in points) / len(points) if points else None,
                          href=f"{raw_days[run[0]]['date']}.html"))
    return route


def _blocks(raw_day: dict):
    for item in (raw_day.get("plans") or [])[:1]:
        for track in item.get("tracks", []):
            yield from track.get("blocks", [])


def _log_view(data, words):
    def text(value, field, where="log"):
        if not isinstance(value, dict) or not all(str(value.get(key) or "").strip() for key in ("zh", "en")):
            raise ValueError(f"{where}: {field} requires non-empty zh and en")
        return words(value["zh"], value["en"])

    def field(record, name, where, path=None):
        return text(record.get(name) if isinstance(record, dict) else None, path or name, where)

    if not isinstance(data, dict):
        raise ValueError("log: expected a mapping")
    raw_pieces = data.get("pieces")
    if not isinstance(raw_pieces, list) or not raw_pieces:
        raise ValueError("log: pieces must contain at least one piece")
    pieces, identifiers = [], set()
    for number, item in enumerate(raw_pieces, 1):
        if not isinstance(item, dict):
            raise ValueError(f"log piece #{number}: piece must be a mapping")
        identifier = item.get("id")
        where = f"log piece {identifier or f'#{number}'}"
        if not isinstance(identifier, str) or re.fullmatch(r"[a-z0-9-]+", identifier) is None:
            raise ValueError(f"{where}: id must use only lowercase letters, digits and hyphens")
        if identifier in identifiers:
            raise ValueError(f"{where}: id must be unique")
        identifiers.add(identifier)
        raw_said = item.get("said")
        if not isinstance(raw_said, list) or not raw_said or not all(isinstance(entry, dict) for entry in raw_said):
            raise ValueError(f"{where}: said must contain at least one bilingual entry")
        said = [dict(time=entry.get("time"), retold=bool(entry.get("retold")), text=text(entry, f"said[{n}]", where))
                for n, entry in enumerate(raw_said, 1)]
        replay = item.get("replay")
        if replay is not None:
            if not isinstance(replay, dict):
                raise ValueError(f"{where}: replay must be a mapping")
            raw_parts = replay.get("parts")
            if not isinstance(raw_parts, list) or not raw_parts or not all(isinstance(part, dict) for part in raw_parts):
                raise ValueError(f"{where}: replay.parts must contain at least one part")
            replay = dict(setup=field(replay, "setup", where, "replay.setup"), asked=field(replay, "asked", where, "replay.asked"),
                          parts=[dict(label=field(part, "label", where, f"replay.parts[{n}].label"),
                                      text=field(part, "text", where, f"replay.parts[{n}].text"))
                                 for n, part in enumerate(raw_parts, 1)],
                          note=field(replay, "note", where, "replay.note") if replay.get("note") is not None else None)
        pieces.append(dict(id=identifier, title=field(item, "title", where), when=field(item, "when", where), said=said,
                           then=field(item, "then", where), became=field(item, "became", where),
                           match=field(item, "match", where) if item.get("match") is not None else None, replay=replay))
    return dict(intro=field(data, "intro", "log"), origin=field(data, "origin", "log") if data.get("origin") is not None else None,
                pieces=pieces)


def _environment() -> Environment:
    return Environment(loader=DictLoader(dict(base=SHARE_BASE, figure=SHARE_FIGURE, index=SHARE_INDEX, day=SHARE_DAY, log=SHARE_LOG)),
                       autoescape=select_autoescape(default=True))


REVISION = {"del": "tw-rev-old", "ins": "tw-rev-new"}  # class names of the web_ui_spec kit (sheet.css)


def _mark(text: str, marks) -> Markup:
    """The text, escaped, with the replaced words struck through and the new words marked as inserted. The words are
    found in the raw text and each piece is escaped on its own, so a word never matches inside an entity (2026-11-13,
    fix3-judge: "39" struck through the apostrophe's &#39;)."""
    kinds = {was: "del" for was, _ in marks if was} | {now: "ins" for _, now in marks if now}
    if not kinds:
        return Markup(escape(text))
    pattern = re.compile("|".join(re.escape(word) for word in sorted(kinds, key=len, reverse=True)))
    parts, last = [], 0
    for found in pattern.finditer(text):
        tag = kinds[found.group(0)]
        parts.append(str(escape(text[last:found.start()])))
        parts.append(f'<{tag} class="{REVISION[tag]}">{escape(found.group(0))}</{tag}>')
        last = found.end()
    parts.append(str(escape(text[last:])))
    return Markup("".join(parts))


def _hit(marks, *texts) -> bool:
    """Whether a mark finds its words in one of these texts (the row then carries `tw-revised`)."""
    words = [word for pair in marks or () for word in pair if word]
    return any(word in text.zh or word in text.en for text in texts if text for word in words)


def _t(text: Text | None, marks=()) -> Markup:
    if text is None:
        return Markup("")
    english = (Markup('<span class="en">{}</span>').format(_mark(text.en, marks)) if text.translated else
               Markup('<span class="en" lang="zh-CN">{}</span>').format(_mark(text.en, marks)))
    return Markup('<span class="zh" lang="zh-CN">{}</span>').format(_mark(text.zh, marks)) + english


def _label(chinese: str, english: str) -> Markup:
    return Markup('<span class="zh" lang="zh-CN">{}</span><span class="en">{}</span>').format(escape(chinese), escape(english))


def _pending_view(raw_checks, words: Words) -> tuple[list[dict], list[dict]]:
    """Split open pending checks for the share page into system-owned ('We're checking') vs user-owned ('Needs your input')."""
    if not raw_checks:
        return [], []
    checking: list[dict] = []
    user_items: list[dict] = []
    for check in raw_checks:
        if not isinstance(check, dict) or check.get("status", "open") != "open":
            continue
        raw_q = str(check.get("question") or check.get("text") or "").strip()
        if not raw_q:
            continue
        resolver = check.get("resolver")
        deadline_raw = str(check.get("deadline") or check.get("due_at") or "").strip()
        deadline_disp = deadline_raw[:16].replace("T", " ") if deadline_raw else None
        recheck_raw = str(check.get("recheck_on") or "").strip()
        recheck_disp = recheck_raw[:16].replace("T", " ") if recheck_raw else None
        if resolver in ("agent", "unreleased"):
            zh_parts, en_parts = [], []
            if recheck_disp:
                zh_parts.append(f"预计复核：{recheck_disp}")
                en_parts.append(f"Recheck on: {recheck_disp}")
            if deadline_disp:
                zh_parts.append(f"关窗截止：{deadline_disp}")
                en_parts.append(f"Closing deadline: {deadline_disp}")
            detail = words.pair(" · ".join(zh_parts), " · ".join(en_parts)) if zh_parts else None
            checking.append(dict(question=words(raw_q), detail=detail, resolver=resolver))
        else:
            default_raw = str(check.get("default_choice") or "").strip()
            user_items.append(dict(
                question=words(raw_q),
                default=words(default_raw) if default_raw else None,
                deadline=deadline_disp,
            ))
    return checking, user_items


def _mount_canvases(records, trip_id, view, words: Words, theme, *, has_log, has_pending) -> dict[str, str]:
    """Use one set of accepted links across the share templates and interactive pages."""
    from .islands import render_canvas_pages_from_records

    title = view["trip_title"]
    meta = dict(trip_id=trip_id, title=dict(zh=title.zh, en=title.en),
                dates=[day["date"] for day in view["days"]], share_nav=dict(log=has_log, pending=has_pending))
    slugs = {rec["slug"] for rec in records if rec.get("pin_nav", True)}
    hrefs = {f"{slug}.html" for slug in slugs}
    links = []
    for link in view["extra_links"]:
        if link["slug"] in slugs or link["href"].removeprefix("./") in hrefs:
            view["skipped_links"].append(dict(slug=link["slug"], why="duplicate canvas link"))
        else:
            links.append(link)
    pages, pinned = render_canvas_pages_from_records(
        records, trip_meta=meta, theme=theme, rules=words.rules.zh,
        extra_links=[dict(href=link["href"], title=dict(zh=link["title"].zh, en=link["title"].en)) for link in links],
    )
    view["extra_links"] = [
        dict(slug=p["slug"], href=p["href"], title=words(p["title"]["zh"], p["title"]["en"])) for p in pinned
    ] + links
    return pages


def _render_pages(plan: dict, rules: Rules, *, english: dict[str, str] | None = None, now: datetime | None = None,
                  extras: dict | None = None, theme: str | None = None,
                  pending_checks: list[dict] | None = None) -> tuple[dict[str, str], list[str], list[dict]]:
    words = Words(rules, english)
    view = _view(plan, words, extras)
    tickets, returns = _essentials_view(plan, words)
    raw_pending = pending_checks if pending_checks is not None else ((extras or {}).get("pending_checks") if isinstance(extras, dict) else None)
    pending_checking, pending_user = _pending_view(raw_pending, words)
    log = _log_view(extras["log"], words) if extras and "log" in extras else None
    clock = (now or datetime.now(timezone.utc)).astimezone(timezone.utc)
    environment = _environment()
    scheme = theme or themes.DEFAULT
    pages = {}
    if extras and extras.get("canvases"):
        pages = _mount_canvases(extras["canvases"], plan["id"], view, words, scheme,
                                has_log=bool(log), has_pending=bool(pending_checking or pending_user))
    untranslated = list(words.untranslated)
    common = dict(view, t=_t, label=_label, revised=_hit, style=themes.style(scheme), theme=scheme, script=SHARE_SCRIPT, untranslated=untranslated,
                  updated=clock.strftime("%Y-%m-%d %H:%M UTC"), log=log,
                  pending_checking=pending_checking, pending_user=pending_user,
                  essentials_tickets=tickets, essentials_return=returns)
    pages["index.html"] = environment.get_template("index").render(**dict(common, title=view["trip_title"], current="index"))
    days = view["days"]
    for index, day in enumerate(days):
        pages[f"{day['date']}.html"] = environment.get_template("day").render(
            **dict(common, title=Text(zh=day["long"].zh, en=f"{day['long'].en} · {view['trip_title'].en}"), day=day, current=day["date"],
                   previous=days[index - 1] if index else None, following=days[index + 1] if index + 1 < len(days) else None))
    if log:
        pages["log.html"] = environment.get_template("log").render(
            **dict(common, title=Text(zh="旅行实录", en=f"Trip log · {view['trip_title'].en}"), current="log"))
    pages["robots.txt"] = "User-agent: *\nDisallow: /\n"
    pages[".nojekyll"] = ""
    pages[MARKER] = "Generated by tripwright share; the whole folder is replaced on each build.\n"
    return pages, list(words.untranslated), view["skipped_links"]


def render_pages(plan: dict, rules: Rules, *, english: dict[str, str] | None = None, now: datetime | None = None,
                 extras: dict | None = None, theme: str | None = None,
                 pending_checks: list[dict] | None = None) -> tuple[dict[str, str], list[str]]:
    """Page name → HTML, and the rewritten Chinese texts that had no English. `extras`: `intro` and `route` of the home
    page (texts as in the plan: Chinese, with their English in `english`), `changes` (what really changed, see
    `_changes`), `extra_links` and optional `pending_checks`. `theme`: the look (`tripwright.site.theme`), "atlas" when not given."""
    pages, untranslated, _ = _render_pages(plan, rules, english=english, now=now, extras=extras, theme=theme,
                                           pending_checks=pending_checks)
    return pages, untranslated


def scan_tree(folder: Path, policy: Policy) -> dict[str, list[str]]:
    """Category → files (relative paths) with private findings, for every file under `folder` except `.git/`."""
    findings: dict[str, list[str]] = {}
    for path in sorted(Path(folder).rglob("*")):
        relative = path.relative_to(folder).as_posix()
        if relative == ".git" or relative.startswith(".git/") or not path.is_file():
            continue
        text = relative + "\n" + path.read_bytes().decode("utf-8", errors="replace")
        for _, category in scan_text(text, policy):
            pages = findings.setdefault(category if category != POLICY_WORD else "private word", [])
            if relative not in pages:
                pages.append(relative)
    return findings


def _replace(stage: Path, output: Path):
    if output.exists():
        if not output.is_dir() or (any(output.iterdir()) and not (output / MARKER).is_file()):
            raise ValueError(f"{output} exists and is not a share page folder; refusing to replace it")
        old = Path(tempfile.mkdtemp(prefix=f".{output.name}.old-", dir=output.parent))
        old.rmdir()
        output.rename(old)
        stage.rename(output)
        shutil.rmtree(old, ignore_errors=True)
    else:
        stage.rename(output)


SWAPPED = ("person name", "lodging", "flight number")


def share_site(plan: dict, out_dir, *, people: list[dict] = (), english: dict[str, str] | None = None,
               privacy_policy: Policy | None = None, now: datetime | None = None, extras: dict | None = None,
               theme: str | None = None, redact: bool = False, pending_checks: list[dict] | None = None) -> dict:
    """Build the share pages into `out_dir`: written and scanned in a new folder beside it, swapped in only when clean.

    The plan as it is, unless `redact`. On a redacted page a person's name, a stay's name or a flight number that the
    scan finds anyway is swapped for its generic word in the page it was found on, and the build goes on. Anything else
    the scan finds raises ShareBlocked (categories and pages, no values) and leaves `out_dir` as it was. Returns
    `{out, pages, untranslated, swapped, rules}`; `swapped` maps each swapped category to its pages."""
    if not plan or not plan.get("days"):
        raise ValueError("No committed plan with days to share")
    rules = Rules.of(plan, list(people), privacy_policy, redact=redact)
    pages, untranslated, skipped_links = _render_pages(plan, rules, english=english, now=now, extras=extras, theme=theme,
                                                       pending_checks=pending_checks)
    output = Path(out_dir).expanduser().resolve()
    output.parent.mkdir(parents=True, exist_ok=True)
    stage = Path(tempfile.mkdtemp(prefix=f".{output.name}.new-", dir=output.parent))
    stage.chmod(0o755)  # mkdtemp's 0700 would make the published folder private to this user
    swapped: dict[str, list[str]] = {}
    try:
        for name, text in pages.items():
            (stage / name).write_text(text, encoding="utf-8")
        findings = scan_tree(stage, rules.zh)
        if any(category in SWAPPED for category in findings):
            for category in SWAPPED:
                for name in findings.get(category, []):
                    (stage / name).write_text(swap_words((stage / name).read_text(encoding="utf-8"), rules.en), encoding="utf-8")
                    swapped.setdefault(category, []).append(name)
            findings = scan_tree(stage, rules.zh)
        if findings:
            raise ShareBlocked(findings)
        _replace(stage, output)
    finally:
        if stage.exists():
            shutil.rmtree(stage, ignore_errors=True)
    return dict(out=output, pages=sorted(name for name in pages if name.endswith(".html")), untranslated=untranslated,
                swapped=swapped, rules=rules, skipped_links=skipped_links)


def load_trip(root, *, trip: str | None = None, rev: str | None = None) -> tuple[dict, list[dict]]:
    """The committed plan and the people records of a trip repository, read from Git without writing anything.

    `rev` defaults to the canonical branch (the remote branch when there is one): what counts as committed."""
    from tripwright.repo import index, layout
    from tripwright.repo.workspace import Repository

    repository = Repository(root)
    files = repository.committed(rev or repository.canonical())
    config = index.config_of(files)
    trip = trip or config.get("current_trip")
    if not trip:
        raise ValueError("The repository has no current trip")
    plan = layout.plan_from(index.trip_part(files, trip))
    if plan is None:
        raise ValueError(f"Trip {trip} has no committed plan yet")
    roster = f"{layout.PROFILE}/people.yaml"
    people = layout.parse(roster, files[roster]) if roster in files else []
    return plan, list(people or [])
