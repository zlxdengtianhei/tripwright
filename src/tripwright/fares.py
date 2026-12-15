"""How a host is told to look up and record prices, at the moment it answers a price question (2026-12-12).

Replays of six fare questions (18 cells a build, two builds): hosts called a connected fare tool (Kiwi.com) 49 and 53
times, recorded no price with `web_evidence type="fare"`, and guessed a room price with trivago connected. The researcher
role's fares section says all of it, but it reaches a host only when `flow.dispatch` names the researcher after a
propose, and no host proposed; one line at the end of `after_first_part` did not change it either (0 fare records in
both builds). So the steps travel where a host reads first: the server instructions (core.yaml, from the session's
start), and, for a message that asks about prices, a `fares` block right after `turn`'s `next`, with the arguments of
the recording call written out. `links` returns the same arguments.

Which message asks about prices is a word match, nothing more: the service calls no model (principle 8). A miss costs
the block, not the answer: the server instructions still say it. A recorded fare comes back with a `cite` to copy after
the price (2026-12-12).
"""
from __future__ import annotations

import re
import unicodedata
from decimal import Decimal

# Words of a price question: a price or budget, buying a ticket, a stay, a currency, or a fare site by name. Not a
# flight or a departure alone: "how do I get to my 10:05 flight" asks for a way, not for a price.
ASKS = re.compile(
    r"票价|价格|价钱|多少钱|便宜|预算|花费|费用|买票|订票|购票|机票|车票|火车票|大巴票|船票|订房|房价|酒店|住宿|旅馆|青旅|民宿|住一晚|住两晚|住几晚"
    r"|克朗|欧元|美元|英镑|€|£|\$|(?<![A-Za-z])(?-i:SEK|EUR|USD|GBP)(?![A-Za-z])"
    r"|(?<![A-Za-z])(?:prices?|fares?|tickets?|cheap(?:er|est)?|budget|how much|costs?|hotels?|hostels?|accommodation"
    r"|rooms? for|book(?:ing)? (?:a|the) (?:flight|train|bus|room|hotel)|skyscanner|kiwi\.com|omio|flixbus|booking\.com"
    r"|trivago|airbnb|hostelworld|vio|google flights)(?![A-Za-z])",
    re.IGNORECASE)


def asks(text: str | None) -> bool:
    """Whether a message's words ask about prices (tickets, stays, a budget, a fare site)."""
    return bool(ASKS.search(text or ""))


# The arguments of the one call that records a price; the host fills in the three angle-bracket values.
RECORD = dict(
    zh=dict(kind="web_evidence", arguments=dict(
        type="fare", read_from="connector", url="<比价工具给的订票链接（Virail 的 bookingUrl、OUIGO 的 deepLink）；自己读的结果页就写它的网址、read_from 改 page>",
        quote="<带币种的那一行，照原样>", claim="<哪张票或哪间房、哪天、几个人>")),
    en=dict(kind="web_evidence", arguments=dict(
        type="fare", read_from="connector", url="<the booking link the fare tool gave (Virail's bookingUrl, OUIGO's "
                                                "deepLink); for a results page you read, its address, with read_from page>",
        quote="<the line with the price and its currency, as given>", claim="<which ticket or room, which day, for how many>")))

# Virail's connector (https://virail.ai/mcp) prices trains and buses. In tries on 2026-12-15 with invented 2027 trips,
# four of five first searches broke off after about 10 s and came back when sent again; in a replay with this line,
# 3 of 4 broken searches were sent again and answered. Two more traps seen in those tries (a German city name read as
# another town, options with price 0) are left out (principle 4): in the replay arm without any hint, hosts recorded no
# price-0 option and three German names were read right. docs/DATA_SOURCES.md keeps all three. The service calls none
# of it (it calls no fare tool for the host).
VIRAIL = dict(
    zh="用 Virail 时：第一次查询断了，等 15—20 秒原样重试一次。",
    en="With Virail: if the first search breaks off, wait 15–20 seconds and send it again unchanged.")

# What a ground leg of `links` adds: the host knows its own tools, so the hint names the tool and holds only when it is
# there; a host without Virail reads it as not about it and opens the pages.
GROUND_FIRST = dict(zh="宿主工具里有 Virail 的 search_transport 时，先用它查这段的价。",
                    en="If Virail's search_transport is among your tools, price this leg with it first.")

STEPS = dict(
    zh=["查价：机票用已连的比价工具（例：Kiwi.com 的 search-flight），火车、大巴用已连的 Virail 的 search_transport（法国 OUIGO 线也可用 OUIGO 的 "
        "journey_search），住宿用 trivago、Booking.com 这类（要过夜的段也查房价）；能开浏览器的（例：连着 Chrome）可以打开 "
        "Skyscanner、Booking 的结果页读价；都没有就用 query(kind='links') 给预填链接，让用户自己开。不自己估价。" + VIRAIL["zh"],
        "记价：写进回答的每个价格，写之前各记一条：query(kind='web_evidence', arguments=fares.record.arguments)，"
        "填好尖括号里的三项；几条可以同时发。记下的价 12 小时内有效。记价返回带 stay 的，写回答前照它把途中那一晚的房价也查了、记了。",
        "回答里每个价后面照抄记价返回的 cite（站点、查价时刻、链接）；没查到的价写“没查到”，不写估计值。"],
    en=["Look it up: flights with a connected fare tool (e.g. Kiwi.com's search-flight), trains and buses with Virail's "
        "search_transport when it is connected (OUIGO lines in France also with OUIGO's journey_search), stays with trivago, Booking.com "
        "and the like (a night the plan needs is priced too); a host "
        "that can open a browser (e.g. connected to Chrome) may open Skyscanner's or Booking's results page and read the "
        "price; with neither, give query(kind='links') prefilled links for the user to open. Never estimate a price. " + VIRAIL["en"],
        "Record it: each price you will quote, before you quote it, with query(kind='web_evidence', "
        "arguments=fares.record.arguments), its three angle-bracket values filled in; send several at once. A recorded "
        "fare is current for 12 hours. When a recording returns `stay`, price that night as it says before you answer.",
        "After each price in the answer, copy the `cite` its recording returned (site, time looked up, link); a price "
        "not found is said to be not found, not estimated."])

# One sentence for `next`, where a host reads first; it points to the block and adds nothing the block lacks.
POINTER = dict(zh="这一问涉及价格：写价格之前照 fares 查价，每个价先用 fares.record 记一条。",
               en="This message asks about prices: before quoting one, look it up and record it as fares says.")


def block(language: str, stay: dict | None = None) -> dict:
    """The `fares` block of a turn that answers a price question. `stay` (stays.block): the stored plan puts a night on
    the way; its step comes second, after looking up the fares, and its calls follow (2026-12-13)."""
    words = "en" if language == "en" else "zh"
    if stay:
        return dict(do=[STEPS[words][0], stay["say"], *STEPS[words][1:]], stay=stay, record=RECORD[words])
    return dict(do=STEPS[words], record=RECORD[words])


def cite(evidence: dict, language: str, zone: str | None = None) -> str:
    """What follows a recorded price in the answer: the site, the time it was looked up (in the trip's zone when there
    is one, else UTC) and the link, in one piece the host copies (2026-12-12: about a third of the prices in 18
    replayed answers said where, when and with which link they were found)."""
    from datetime import datetime
    from zoneinfo import ZoneInfo

    when = datetime.fromisoformat(str(evidence["fetched_at"]))
    try:
        when = when.astimezone(ZoneInfo(zone)) if zone else when
    except (KeyError, ValueError):
        pass  # an unknown zone keeps UTC
    stamp = when.strftime("%Y-%m-%d %H:%M ") + (when.tzname() or "UTC")
    site = str(evidence.get("source") or "").removeprefix("www.")
    url = evidence.get("url")
    if url:
        return f"（{site}，{stamp} 查，{url}）" if language != "en" else f"({site}, looked up {stamp}, {url})"
    if site:
        return f"（{site}，{stamp} 查）" if language != "en" else f"({site}, looked up {stamp})"
    return f"（{stamp} 查）" if language != "en" else f"(looked up {stamp})"


# Canonical fare-quote price extraction (D-71, 2026-12-15): used by query._same_web_record to decide whether two
# `type="fare"` records state the same price across real pages, replaced prefilled pages, and unlinked records.
# Ambiguous symbols keep distinct keys (`kr` -> "KR", bare `¥` -> "¥") unless paired with an explicit ISO-4217 code
# so e.g. SEK never collapses into NOK and JPY never collapses into CNY.
_CURRENCY_ALIASES = {
    "us$": "USD", "usd$": "USD",
    "ca$": "CAD", "cad$": "CAD", "c$": "CAD",
    "au$": "AUD", "aud$": "AUD", "a$": "AUD",
    "nz$": "NZD", "nzd$": "NZD",
    "hk$": "HKD", "hkd$": "HKD",
    "sg$": "SGD", "sgd$": "SGD", "s$": "SGD",
    "nt$": "TWD", "twd$": "TWD",
    "mx$": "MXN", "r$": "BRL",
    "jp¥": "JPY", "cn¥": "CNY",
    "sfr.": "CHF", "sfr": "CHF", "fr.": "CHF",
    "€": "EUR", "£": "GBP", "$": "USD", "¥": "¥",
    "₹": "INR", "₩": "KRW", "₺": "TRY", "฿": "THB",
    "₫": "VND", "₱": "PHP", "₪": "ILS", "₴": "UAH",
    "kč": "CZK", "zł": "PLN", "kr.": "KR", "kr": "KR",
    "euro": "EUR", "euros": "EUR",
    "欧元": "EUR", "欧": "EUR", "美元": "USD", "英镑": "GBP",
    "瑞典克朗": "SEK", "挪威克朗": "NOK", "丹麦克朗": "DKK", "克朗": "KR",
    "瑞士法郎": "CHF", "瑞郎": "CHF", "日元": "JPY", "人民币": "CNY",
    "rmb": "CNY",
}
_ISO_CASE_INSENSITIVE = (
    "EUR", "USD", "GBP", "SEK", "NOK", "DKK", "CHF", "PLN", "CZK", "HUF", "ISK",
    "RON", "BGN", "HRK", "RSD", "UAH", "CAD", "AUD", "NZD", "JPY", "CNY", "RMB",
    "HKD", "SGD", "KRW", "INR", "THB", "BRL", "MXN", "ZAR", "AED", "SAR", "ILS",
    "TWD", "MYR", "IDR", "PHP", "VND", "BAM", "MKD", "MDL", "EGP", "QAR", "CLP",
    "COP", "ARS", "UYU", "NGN", "KES", "PKR", "BDT", "LKR",
)
# ISO codes that also spell common words or airport codes require ALL-CAPS so "24.99 all included" never matches ALL.
_ISO_UPPER_ONLY = ("TRY", "ALL", "GEL", "PEN", "MAD", "BHD", "KWD", "OMR", "TOP", "CUP", "BOB", "SOS")
_ISO_PAT = (
    r"(?<![A-Za-z])(?:"
    + r"(?i:" + "|".join(_ISO_CASE_INSENSITIVE) + r")"
    + r"|" + "|".join(_ISO_UPPER_ONLY)
    + r")(?![A-Za-z])"
)
_CURRENCY_PAT = (
    r"(?:"
    + r"(?<![A-Za-z])(?i:US\$|USD\$|CA\$|CAD\$|C\$|AU\$|AUD\$|A\$|NZ\$|NZD\$|HK\$|HKD\$|SG\$|SGD\$|S\$|NT\$|TWD\$|MX\$|R\$|JP¥|CN¥)"
    + r"|(?<![A-Za-z])(?i:SFr\.?|Fr\.)(?![A-Za-z])"
    + r"|(?<![A-Za-z])(?i:kč|zł|kr\.?)(?![A-Za-z])"
    + r"|(?<![A-Za-z])Ft(?![A-Za-z])"
    + r"|" + _ISO_PAT
    + r"|(?<![A-Za-z])(?i:euros?)(?![A-Za-z])"
    + r"|瑞典克朗|挪威克朗|丹麦克朗|瑞士法郎|人民币|欧元|美元|英镑|克朗|瑞郎|日元|欧(?!洲)"
    + r"|[€£$¥₹₩₺฿₫₱₪₴]"
    + r")"
)
_AMOUNT_CORE = (
    r"(?:"
    + r"\d{1,3}(?:,\d{3})+(?:\.\d+)?"
    + r"|[1-9]\d{0,2}(?:\.\d{3})+(?:,\d+)?"
    + r"|[1-9]\d{0,2}(?: \d{3})+(?:[.,]\d{1,2})?"
    + r"|\d+[.,]\d+"
    + r"|\d+"
    + r")"
)
_AMOUNT_BEFORE = r"(?<![A-Za-z0-9])(?<!\d[-./:])"
_AMOUNT_AFTER = r"(?![\d:%]|[-./,]\d)"
# Tight hyphen (`24.99-34.99`), range dashes (`–`, `—`, `−`, `~`), or `to` — never spaced ` - ` (clause separator).
_RANGE_SEP = r"(?:\s*[–—−~]\s*|-(?! )|\s+(?i:to)\s+)"

_QUOTE_PRICE_RE = re.compile(
    rf"(?P<p_rcur>{_CURRENCY_PAT})\s*(?P<p_r1>{_AMOUNT_CORE}){_RANGE_SEP}(?P<p_r2>{_AMOUNT_CORE}){_AMOUNT_AFTER}"
    rf"(?:\s*(?P<p_rsuf>{_ISO_PAT})(?!\s*\d))?"
    rf"|{_AMOUNT_BEFORE}(?P<s_r1>{_AMOUNT_CORE}){_RANGE_SEP}(?P<s_r2>{_AMOUNT_CORE})\s*(?P<s_rcur>{_CURRENCY_PAT})"
    rf"|(?P<p_cur>{_CURRENCY_PAT})\s*(?P<p_num>{_AMOUNT_CORE}){_AMOUNT_AFTER}"
    rf"(?:\s*(?P<p_suf>{_ISO_PAT})(?!\s*\d))?"
    rf"|{_AMOUNT_BEFORE}(?P<s_num>{_AMOUNT_CORE})\s*(?P<s_cur>{_CURRENCY_PAT})"
)


def _normalize_currency(raw: str) -> str:
    low = raw.casefold()
    if low in _CURRENCY_ALIASES:
        return _CURRENCY_ALIASES[low]
    if raw == "Ft":
        return "HUF"
    return raw.upper()


def _parse_amount(raw: str) -> Decimal:
    cleaned = raw.replace(" ", "")
    if "," in cleaned and "." in cleaned:
        cleaned = cleaned.replace(".", "").replace(",", ".") if cleaned.rfind(",") > cleaned.rfind(".") else cleaned.replace(",", "")
    elif "," in cleaned:
        cleaned = cleaned.replace(",", "") if re.fullmatch(r"\d{1,3}(?:,\d{3})+", cleaned) else cleaned.replace(",", ".")
    elif "." in cleaned and re.fullmatch(r"[1-9]\d{0,2}(?:\.\d{3})+", cleaned):
        cleaned = cleaned.replace(".", "")
    return Decimal(cleaned)


def quote_prices(text: str | None) -> tuple[tuple[Decimal, str], ...]:
    """Extract every `(Decimal, currency)` pair stated in a fare `quote`, in order, or `()` when none is recognized.
    Normalizes symbols (`€` -> `EUR`, `£` -> `GBP`, `$` -> `USD`, `CA$` / `$ ... CAD` -> `CAD`, `kr` -> `KR`),
    thousands separators (space, comma, dot), and decimal commas, while ignoring dates, clock times, and percentages."""
    if not text:
        return ()
    normalized = re.sub(r"[ \t\u00a0\u202f]+", " ", unicodedata.normalize("NFKC", str(text)))
    found: list[tuple[Decimal, str]] = []
    for match in _QUOTE_PRICE_RE.finditer(normalized):
        if prefix_range_cur := match.group("p_rcur"):
            suffix_iso = match.group("p_rsuf")
            currency = _normalize_currency(suffix_iso) if (suffix_iso and not prefix_range_cur.isalpha()) else _normalize_currency(prefix_range_cur)
            found.append((_parse_amount(match.group("p_r1")), currency))
            found.append((_parse_amount(match.group("p_r2")), currency))
        elif suffix_range_cur := match.group("s_rcur"):
            currency = _normalize_currency(suffix_range_cur)
            found.append((_parse_amount(match.group("s_r1")), currency))
            found.append((_parse_amount(match.group("s_r2")), currency))
        elif prefix_cur := match.group("p_cur"):
            suffix_iso = match.group("p_suf")
            currency = _normalize_currency(suffix_iso) if (suffix_iso and not prefix_cur.isalpha()) else _normalize_currency(prefix_cur)
            found.append((_parse_amount(match.group("p_num")), currency))
        elif suffix_cur := match.group("s_cur"):
            found.append((_parse_amount(match.group("s_num")), _normalize_currency(suffix_cur)))
    return tuple(found)
