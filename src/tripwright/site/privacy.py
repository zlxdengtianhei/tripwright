from __future__ import annotations

import html
import re
from collections.abc import Iterable
from urllib.parse import quote, unquote


EMAIL = re.compile(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}")
ORDER = (
    re.compile(r"(?<![0-9a-f])[0-9a-f]{64}(?![0-9a-f])", re.I),
    re.compile(r"\bHM[A-Z0-9]{8,}\b"),
    re.compile(r"(?<![\d.,])\d{9,}(?![\d.,])"),
    re.compile(r"(?:订单号|订单编号|预订号|确认号|确认码|预订码|订座号|取票号|取票码|票号|护照号|Buchungsnummer|Reservierungsnummer|Bestellnummer|"
               r"Booking\s*(?:number|no\.?|reference|ref\.?|code|id)|(?:confirmation|reservation|order|ticket)\s*(?:number|no\.?|code|id)|PNR)"
               r"\s*[:：#]?\s*[A-Za-z0-9][A-Za-z0-9-]{4,}", re.I),
)
# A flight number: a two-character airline designator, then 1–4 digits (ZQ731, U2 1234, W6 2345). Transit lines and
# trains must pass: REX 7, RJX 19959 and VAB 1 have three letters; U6, S7 and 18 路 have no number after the designator;
# N25 and S45 have one digit after a letter-digit designator; times, decimals and counted units are not numbers here.
# Two-letter train categories and common abbreviations are not airlines on a trip page.
FLIGHT = re.compile(r"(?<![A-Za-z0-9])(?P<carrier>[A-Z]{2}|[A-Z][0-9]|[0-9][A-Z])(?P<space>\s?)(?P<number>[0-9]{1,4})[A-Z]?"
                    r"(?![A-Za-z0-9]|[:.,][0-9]|\s?(?:站|路|号|个|個|次|分|楼|层|人|天|晚|km|min|m\b|h\b|′|'|″|stops?\b|Min))")
NOT_AIRLINES = frozenset("IC EC EN NJ RJ RE RB IR ER EX RS RX SB SE SN SV TL CJ WB EG OG UG DG AM PM KW CO NR XL XS".split())
PHONE = (
    re.compile(r"(?<![\w+])(?:\+|00)[1-9][0-9]{0,2}(?:[ ./-]?\(?[0-9]{1,4}\)?){2,6}(?![0-9])"),
    re.compile(r"(?<![\w.,:/-])0[0-9]{1,4}(?:[ /-][0-9]{2,}){1,4}(?![0-9:.,])"),
    re.compile(r"(?<![0-9])1[3-9][0-9](?:[ -]?[0-9]{4}){2}(?![0-9])"),
)
WEB_ADDRESS = re.compile(r"(?i)(?:https?://|www\.)[^\s，。]+|\b[a-z0-9-]+(?:\.[a-z0-9-]+)+(?:/[^\s]*)?\b")
POLICY_WORD = "private policy word"

# What a public page may never carry, whatever the plan says (the user, 2026-12-12: privacy is not the main burden; the
# trip, its search results, the number of travellers, the addresses and the companions go public as the private
# repository has them). Only what someone holding the page could use directly is stopped: keys and tokens, payment card
# numbers, identity document numbers and booking or ticket references. This is the one place to change that list: add
# a category here and give its patterns in BLOCKED; `Policy.blocks` and the share pages read it from here.
PUBLIC_BLOCKS = ("credential", "door code", "bank card", "identity document", "booking reference")  # credential: keys, tokens, passwords
# What a traveler's own trip does not take either: nothing there needs it, and every AI app they connect would read it.
# The code of the door and the number of a booking belong in it; they stay out of what is copied or shared.
OWN_TRIP_BLOCKS = ("credential", "bank card", "identity document")
# What stays here when a trip goes to a model: also the same five things in looser words (LOOSE below). On a page those
# patterns would stop a share for a description ("password: at the desk"); a model loses little by not seeing a line.
# The door code has its own pattern there: a page stops at "door code" and any word, a model may read "ask for the door code".
MODEL_BLOCKS = (*(block for block in PUBLIC_BLOCKS if block != "door code"), "secret in loose words")
# The older, stricter scan (`share.yaml` redact: true, and the private site build): every category above, plus emails,
# phone numbers, flight numbers and any long number that looks like an order.
REDACTED_BLOCKS = ("email", "order-like identifier", "flight number", "phone number", "credential", "door code", "bank card", "identity document")

CREDENTIAL = (
    re.compile(r"(?<![0-9a-f])[0-9a-f]{64}(?![0-9a-f])", re.I),
    re.compile(r"(?<![A-Za-z0-9])(?:sk|pk|rk)-[A-Za-z0-9_-]{20,}"),
    re.compile(r"(?<![A-Za-z0-9])(?:gh[pousr]_[A-Za-z0-9]{30,}|github_pat_[A-Za-z0-9_]{30,}|glpat-[A-Za-z0-9_-]{20,})"),
    re.compile(r"(?<![A-Za-z0-9])xox[abprs]-[A-Za-z0-9-]{10,}"),
    re.compile(r"(?<![A-Za-z0-9])(?:AKIA|ASIA)[0-9A-Z]{16}(?![0-9A-Z])"),
    re.compile(r"(?<![A-Za-z0-9])AIza[0-9A-Za-z_-]{35}"),
    re.compile(r"(?<![A-Za-z0-9])eyJ[A-Za-z0-9_-]{10,}\.eyJ[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{10,}"),
    re.compile(r"-----BEGIN [A-Z ]*PRIVATE KEY-----"),
    # a labelled key or password: its value has a digit (a word after "secret:" is a description, not a key)
    re.compile(r"(?:api[ _-]?key|access[ _-]?token|auth[ _-]?token|secret|password|passwd|wi-?fi\s*(?:password|key)|密码|口令|密钥|令牌)"
               r"\s*[:=：]\s*(?=[A-Za-z0-9_\-+/=.]*\d)[A-Za-z0-9_\-+/=.]{6,}", re.I),
)
# the code that opens the door of the stay, whose address the page shows
_DOOR = (r"(?:门禁码|门禁密码|门锁密码|开门密码|密码锁|钥匙盒|door\s*code|key\s*(?:box|safe)\s*code|lock\s*box\s*code|keybox|"
         r"T[üu]rcode|Schl[üu]sselsafe|code\s*(?:de\s*la\s*)?porte|digicode)")
DOOR = (
    # after "is", letters alone count only in capitals: "is BLUE" is a code, "is sent by email" is not
    re.compile(_DOOR + r"\s*(?:[:：#]?\s*[A-Za-z0-9#*]{3,}|(?:is|=|是|为|est|ist)\s*"
                       r"(?:(?=[A-Za-z#*]*\d)[A-Za-z0-9#*]{3,}|(?-i:[A-Z]{3,}\b)))", re.I),
)
CARD = re.compile(r"(?<![\d+.,/-])(?:\d{4}[ -]){3}\d{1,7}(?![\d.,])|(?<![\d+.,/-])\d{13,19}(?![\d.,])")
IDENTITY = (
    re.compile(r"(?:护照号码?|护照|身份证号码?|身份证|证件号码?|港澳通行证|台胞证|passport\s*(?:no\.?|number|#)?|"
               r"(?<![A-Za-z])(?:national\s*)?id(?:entity)?\s*card\s*(?:no\.?|number)?|Reisepass(?:nummer)?|Ausweis(?:nummer)?|"
               r"num[ée]ro\s*de\s*passeport)\s*[:：#]?\s*[A-Za-z]{0,2}[0-9][A-Za-z0-9]{5,}", re.I),
    re.compile(r"(?<![0-9])[1-9][0-9]{5}(?:19|20)[0-9]{2}(?:0[1-9]|1[0-2])(?:0[1-9]|[12][0-9]|3[01])[0-9]{3}[0-9Xx](?![0-9])"),
)
BOOKING = (
    re.compile(r"\bHM[A-Z0-9]{8,}\b"),
    re.compile(r"(?:订单号|订单编号|预订号|确认号|确认码|预订码|订座号|取票号|取票码|票号|电子客票号?|Buchungsnummer|Reservierungsnummer|"
               r"Bestellnummer|Buchungscode|Booking\s*(?:number|no\.?|reference|ref\.?|code|id)|"
               r"(?:confirmation|reservation|order|ticket|e-?ticket)\s*(?:number|no\.?|code|id)|PNR|r[ée]f[ée]rence\s*de\s*r[ée]servation)"
               r"\s*[:：#]?\s*[A-Za-z0-9][A-Za-z0-9-]{4,}", re.I),
)

# The words people really write: "Check-in 门禁 4711#", "the wifi password is letmein", "Booking confirmation: 4123.456.789".
# No list of these is ever complete, so the site says beside the box that a trip is sent, and the privacy page that this check
# misses some. Do not promise more on the strength of a longer list.
_PASSWORD = (r"(?:pass\s?(?:word|wd|code|phrase|key)|pass?wort|kennwort|mot\s*de\s*passe|contrase[ñn]a|wachtwoord|l[öo]senord|"
             r"(?:wi-?fi|login)\s*(?:key|code)|api[ _-]?key|(?:access|auth)[ _-]?token|密码|密碼|口令|暗号|密钥|令牌)")
_IS = r"\b(?:is|are|was|ist|est|es|är)\b|是|为"
_NOT_A_DATE = r"(?!\d{4}-\d\d|\d{1,2}[:.]\d\d\b(?!\.?\d)|\d{1,2}[./]\d{1,2}[./]\d{2,4}\b)"
_NOT_AN_AMOUNT = (r"(?!\d*\s*(?:年|元|円|日元|欧|米|公里|点|分|人|步|路|号|站|楼|层|起|"
                  r"(?i:yen|jpy|eur|usd|sek|chf|gbp|kr|km|m|min|minutes?|people|steps)\b|[€$£¥%]))")
LOOSE = (
    re.compile(_DOOR + r"\s*(?:[:：#]\s*[A-Za-z0-9#*]{3,}|(?:is|=|是|为|est|ist)?\s*(?:(?=[A-Za-z#*]*\d)[A-Za-z0-9#*]{3,}|(?-i:[A-Z]{3,}\b)))", re.I),
    re.compile(_PASSWORD + rf"[^。.;；!?！？]{{0,30}}?(?:[:=：]|{_IS})\s*\S{{3,}}", re.I),
    # without a colon, a value shows itself by a digit or a sign ("WiFi 密码 abcdef12，退房 11 点") …
    re.compile(_PASSWORD + r"[\s\"'“”「(（]*" + _NOT_A_DATE + r"(?=[^\s,;，；。]*[\d@!#$%^&*])[^\s,;，；。]{4,}", re.I),
    # … or by filling the line ("Wifi password sunshine")
    re.compile(r"^\s*(?:[\w-]+\s+){0,2}" + _PASSWORD + r"\s*[A-Za-z0-9_\-+/=.]{3,}\s*$", re.I),
    re.compile(r"(?i:门禁|门锁|开门|大门|房门|单元门|钥匙盒|密码锁|智能锁|保险箱|验证码|安全码|(?<!postal )(?<!post )(?<!zip )(?<!area )\bcode\b|\bpin\b|\bcv[vc]2?\b|"
               r"lock\s?box|key\s?(?:box|safe)|keypad|combination|digicode|t[üu]rcode|portkod|d[öo]rrkod)[^\d。;；!?！？]{0,15}" + _NOT_AN_AMOUNT + _NOT_A_DATE + r"\d{3,}"),
    re.compile(r"(?:(?:订单|预订|预定|确认|订座|取票|出票|车票|机票|票|凭证)(?:号码?|编号|单号|代码|码)|"
               r"(?i:\b(?:booking|confirmation|reservation|r[ée]servation|order|ticket|e-?ticket|voucher|locator|pnr|reference|ref|"
               r"buchungsnummer|buchungscode|bestellnummer|reservierungsnummer|bokningsnummer|bokningskod|ordernummer)\b))"
               rf"[^\d。;；!?！？]{{0,20}}?(?:[:：#\s]|{_IS})\s*" + _NOT_A_DATE + _NOT_AN_AMOUNT
               + r"(?:(?=(?:[A-Z0-9-]*\d){2})[A-Z0-9][A-Z0-9.-]{4,}|[A-Z]{6}\b|(?=[A-Za-z]*\d)(?=\d*[A-Za-z])[A-Za-z0-9]{6}\b)"),
    re.compile(r"(?i:护照|身份证|证件|通行证|台胞证|驾照|驾驶证|passe?port|\bid\s*(?:card|number)|identity\s*card|driv\w*\s*licen[cs]e|personnummer|reisepass|ausweis|"
               r"carte\s*d['’]identit[ée])[^\d。;；!?！？]{0,20}?" + _NOT_A_DATE + r"(?:[A-Za-z]{0,2}(?:\d[ -]?){6,}|\b(?=(?:[A-Za-z0-9]*\d){4})[A-Za-z0-9]{7,})"),
)
LOOSE_CARD = re.compile(r"(?<![\d+])(?:\d{4}([ .-]?)\d{6}\1\d{4,5}|\d{4}([ .-])\d{4}\2\d{4}\2\d{1,7})(?!\d)")


def luhn(digits: str) -> bool:
    total, double = 0, False
    for character in reversed(digits):
        value = int(character) * (2 if double else 1)
        total += value - 9 if value > 9 else value
        double = not double
    return total % 10 == 0


def bank_cards(text: str) -> list[str]:
    """Payment card numbers: 13 to 19 digits, alone or in groups of four, that pass the Luhn check."""
    found = []
    for match in CARD.finditer(text):
        digits = re.sub(r"\D", "", match.group(0))
        if 13 <= len(digits) <= 19 and luhn(digits) and len(set(digits)) > 1:
            found.append(match.group(0))
    return found


def identity_numbers(text: str) -> list[str]:
    found = [match.group(0) for match in IDENTITY[0].finditer(text)]
    for match in IDENTITY[1].finditer(text):
        value = match.group(0).upper()
        weights = (7, 9, 10, 5, 8, 4, 2, 1, 6, 3, 7, 9, 10, 5, 8, 4, 2)
        if "10X98765432"[sum(int(digit) * weight for digit, weight in zip(value, weights)) % 11] == value[-1]:
            found.append(match.group(0))
    return found


# category → whether a line carries it; the categories a scan looks for are a policy's `blocks`
DETECTORS = {
    "email": lambda line: bool(EMAIL.search(line)),
    "web address": lambda line: bool(WEB_ADDRESS.search(line)),
    "order-like identifier": lambda line: any(pattern.search(line) for pattern in ORDER),
    "credential": lambda line: any(pattern.search(line) for pattern in CREDENTIAL),
    "secret in loose words": lambda line: any(pattern.search(line) for pattern in LOOSE)
                                          or any(luhn(re.sub(r"\D", "", found[0])) for found in LOOSE_CARD.finditer(line)),
    "door code": lambda line: any(pattern.search(line) for pattern in DOOR),
    "bank card": lambda line: bool(bank_cards(line)),
    "identity document": lambda line: bool(identity_numbers(line)),
    "booking reference": lambda line: any(pattern.search(line) for pattern in BOOKING),
}

# A stay is shown as its district and type, never as a point: the way in and out of it is written as for any other
# place (line, stops, times), without what pins it to one corner of the district: minutes of walking from the door
# ("步行 4 分钟", "walk 5′", "a 4 minute walk") and door wording ("门口", "楼下", "at the door").
WALK_MINUTES = re.compile(r"(?:步行|走路|走)\s*[0-9０-９]+\s*(?:分钟|分|[′'])|(?:walk(?:ed|s|ing)?|foot)\b[^。\n;；]{0,12}?\b[0-9]+\s*"
                          r"(?:分钟|分\b|\bmin\b|\bminutes?|[′'])|[0-9０-９]+\s*[-–~]?\s*[0-9０-９]*\s*(?:分钟|分\b|\bmin\b|\bminutes?|[′'])\s*"
                          r"(?:步行|walks?|on foot)", re.I)
AT_THE_DOOR = re.compile(r"门口|门前|楼下|\bdoors?\b|\bdoorstep\b|\bdoor step\b", re.I)
STAY_WORDS = re.compile(r"住处|住宿|\bour stay\b|\bour lodging\b|\bthe lodging\b", re.I)
CLAUSE_END = re.compile(r"(?<=[，,;；。])")
CONNECTORS = " +,，;；:：→-–"


def stay_text(text: str) -> str | None:
    """A text of a segment that starts or ends at a stay, without what pins the stay to one point: walking minutes are
    cut out of their clause, a clause with door wording or minutes next to the lodging's own words is dropped. The line,
    the stops and the times stay. None when nothing is left."""
    kept = []
    for clause in CLAUSE_END.split(text or ""):
        if AT_THE_DOOR.search(clause) or (STAY_WORDS.search(clause) and re.search(r"[0-9０-９]+\s*(?:分钟|分\b|\bmin\b|\bminutes?\b)", clause, re.I)):
            continue
        body, tail = re.match(r"(.*?)([，,;；。]?\s*)$", clause, re.S).groups()
        cleaned = WALK_MINUTES.sub("", body)
        if cleaned != body:
            cleaned = re.sub(r"(?:\s*\+\s*){2,}", " + ", cleaned).strip(CONNECTORS)
            cleaned = re.sub(r"^(?:to|towards)\s+", "", cleaned, flags=re.I)
            if len(re.findall(r"[A-Za-z0-9\u3400-\u9fff]", cleaned)) < 3:
                continue
        kept.append(cleaned + tail)
    result = re.sub(r"\s{2,}", " ", "".join(kept)).strip(CONNECTORS)
    return result or None


class PrivacyError(ValueError):
    pass


def flight_numbers(text: str) -> list[str]:
    """Flight numbers in a text, as written."""
    found = []
    for match in FLIGHT.finditer(text):
        carrier, number = match.group("carrier"), match.group("number")
        if carrier in NOT_AIRLINES:
            continue
        if not carrier.isalpha() and len(number) < 2 and not match.group("space"):
            continue  # N25, S45: a night bus or a train line, not a flight
        found.append(match.group(0))
    return found


def phone_numbers(text: str) -> list[str]:
    found = []
    for pattern in PHONE:
        for match in pattern.finditer(text):
            digits = sum(character.isdigit() for character in match.group(0))
            if digits >= (8 if match.group(0).startswith(("+", "00")) else 7):
                found.append(match.group(0))
    return found


def phone_digits(number: str) -> str:
    digits = re.sub(r"\D", "", number)
    return digits[2:] if number.lstrip().startswith("00") else digits


def word_pattern(word: str) -> re.Pattern:
    return re.compile(rf"(?<![A-Za-z0-9]){re.escape(word)}(?![A-Za-z0-9])", re.I)


class Policy:
    """Private words: each line is `word` (denied) or `word => replacement` (replaced, then denied if still there).

    `add` takes the same with a category, which a scan reports instead of the word. `flight` replaces flight numbers.
    `public_phones` (digits) are a business's published numbers, which a scan lets through. `blocks` are the categories
    a scan looks for besides the words: the stricter REDACTED_BLOCKS unless given (a share page in full gives
    PUBLIC_BLOCKS)."""

    def __init__(self, lines: Iterable[str] = (), *, flight: str | None = None, blocks: Iterable[str] = REDACTED_BLOCKS):
        self.blocks = tuple(blocks)
        self.replacements = []
        self.forbidden = []
        self.categories: dict[re.Pattern, str] = {}
        self.swaps: list[tuple[str, str]] = []
        self.flight = flight
        self.public_phones: set[str] = set()
        for raw in lines:
            line = raw.strip()
            if not line or line.startswith("#"):
                continue
            word, separator, replacement = (part.strip() for part in line.partition("=>"))
            self.add(word, replacement if separator and replacement else None)

    def add(self, word: str, replacement: str | None = None, category: str = POLICY_WORD, *, deny: bool = True):
        pattern = word_pattern(word)
        if deny:
            self.forbidden.append(pattern)
            self.categories[pattern] = category
        if replacement:
            self.swaps.append((word, replacement))
            self.replacements.append((pattern, replacement))
            # longer words first, so a full name or address is replaced before a part of it
            self.replacements.sort(key=lambda pair: -len(pair[0].pattern))
        return pattern


def redact(text: str, policy: Policy) -> str:
    for pattern, replacement in policy.replacements:
        text = pattern.sub(lambda match: replacement, text)
    if policy.flight:
        for number in sorted(set(flight_numbers(text)), key=len, reverse=True):
            text = re.sub(rf"(?<![A-Za-z0-9]){re.escape(number)}(?![A-Za-z0-9])", policy.flight, text)
    return text


def swap_words(text: str, policy: Policy) -> str:
    """Replace the policy's words wherever they are in a finished page, also as written in HTML or in a URL, and flight
    numbers as `policy.flight`. The words with a replacement only; a page is still scanned afterwards."""
    for word, replacement in sorted(policy.swaps, key=lambda pair: -len(pair[0])):
        for form in dict.fromkeys((word, html.escape(word), html.escape(word, quote=False), quote(word), quote(word, safe=""))):
            text = word_pattern(form).sub(lambda match: replacement, text)
    if policy.flight:
        for number in sorted(set(flight_numbers(text)), key=len, reverse=True):
            text = re.sub(rf"(?<![A-Za-z0-9]){re.escape(number)}(?![A-Za-z0-9])", policy.flight, text)
    return text


def redact_values(value, policy: Policy):
    if type(value) is str:
        return redact(value, policy)
    if isinstance(value, dict):
        return {key: redact_values(item, policy) for key, item in value.items()}
    if isinstance(value, list):
        return [redact_values(item, policy) for item in value]
    if isinstance(value, tuple):
        return tuple(redact_values(item, policy) for item in value)
    return value


def scan_text(text: str, policy: Policy | None = None) -> list[tuple[int, str]]:
    """(line number, category) for each private finding; the found words themselves are never returned."""
    policy = policy or Policy()
    findings = []
    blocks = policy.blocks
    for number, line in enumerate(unquote(html.unescape(text)).splitlines(), 1):
        for category in blocks:
            if category == "flight number":
                hit = bool(flight_numbers(line))
            elif category == "phone number":
                hit = any(phone_digits(found) not in policy.public_phones for found in phone_numbers(line))
            else:
                hit = DETECTORS[category](line)
            if hit:
                findings.append((number, category))
        for category in dict.fromkeys(policy.categories.get(pattern, POLICY_WORD) for pattern in policy.forbidden if pattern.search(line)):
            findings.append((number, category))
    return findings


def publication_text(text: str, policy: Policy) -> str:
    findings = scan_text(text, policy)
    if findings:
        raise PrivacyError(f"Publication blocked: {len(findings)} privacy finding(s); sensitive values omitted")
    return text
