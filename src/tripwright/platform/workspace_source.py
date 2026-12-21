"""Read the small YAML allowlist for a preview and project safe display fields."""
from __future__ import annotations

import html
import json
import os
import re
import stat
import unicodedata
from collections import Counter
from datetime import date, datetime
from decimal import Decimal
from pathlib import Path
from urllib.parse import unquote, urlsplit

import yaml

from tripwright.genui.evidence_graph import _is_ai_noise
from tripwright.genui.guard import find_bare_price_literal
from tripwright.site import privacy

_URL = re.compile(r"https?://[^\s<>，。；、）]+", re.I)
_STAY = re.compile(r"住处|住宿地址|住宿地|门牌|门禁|住址|home|lodging|门锁|房号|入住地址", re.I)
_POLICY = privacy.Policy(blocks=privacy.PUBLIC_BLOCKS + privacy.REDACTED_BLOCKS)
_CURRENCY = {"€": "EUR", "$": "USD", "£": "GBP", "￥": "CNY", "元": "CNY"}
_UNIT = r"EUR|USD|GBP|CNY|CHF|HUF|SEK|NOK|DKK|JPY|CAD|AUD|HKD|[€$£￥元]"
_AMOUNT = r"\d{1,6}(?:[.,]\d{1,2})?"
_MONEY = re.compile(rf"({_UNIT})\s*({_AMOUNT})(?![\d.,]\d|\d)|(?<![\d.,])({_AMOUNT})\s*({_UNIT})", re.I)


_FLIGHT_CONTEXT = re.compile(
    r"飞|航班|航空|机场|航司|登机|起降|[中外国东南海法德瑞英日美加澳泰韩新联廉]航|"
    r"(?<![a-z])(?:flight|airport|airlines?|airways|boarding|takeoff|landing|[a-z]*air|[a-z]*jet|fly)(?![a-z])", re.I)


def _redact_code(match):
    code = match.group()
    if not privacy.flight_numbers(code):
        return code
    before = match.string[max(0, match.start() - 24):match.start()]
    after = match.string[match.end():match.end() + 24]
    boundary = r"[。；;，,\n!?！？]"
    context = re.split(boundary, before)[-1] + " " + re.split(boundary, after)[0]
    return "[航班已隐去]" if _FLIGHT_CONTEXT.search(context) else "[代号已略]"


def _shorten(value, limit):
    if len(value) <= limit:
        return value
    cut = max(0, limit - 1)
    if cut and value[cut].isascii() and value[cut].isalnum():
        while cut and value[cut - 1].isascii() and value[cut - 1].isalnum():
            cut -= 1
    pairs = {"(": ")", "（": "）", "[": "]", "【": "】"}
    opened = []
    for index, char in enumerate(value[:cut]):
        if char in pairs:
            opened.append((index, pairs[char]))
        elif opened and char == opened[-1][1]:
            opened.pop()
    if opened:
        cut = opened[0][0]
    return value[:cut].rstrip(" :：,，;；") + "…"


_WALK_TIME = r"(?:步行|走路)?\s*(?:大约|约|需)?\s*\d+(?:\s*[-–~至]\s*\d+)?\s*(?:分钟|分|min\b)"
_GROUPED_PHONE = re.compile(r"(?<![\d:])(?:\+?\d{1,4}[ \t]+){2,7}\d{2,4}(?![\d:])")


def _hide_home_directions(text):
    def outbound(match):
        leg = re.sub(r"^从家里?(?:步行到|走到|走去|到)", "前往", match[0])
        leg = re.sub(r"^从家里?(?:出发)?", "出发", leg)
        leg = re.sub(rf"\(\s*{_WALK_TIME}\s*\)", "", leg)
        leg = re.sub(rf"\(\s*{_WALK_TIME}\s*$", "(", leg)
        return re.sub(rf"[, ]*{_WALK_TIME}", "", leg)

    text = re.sub(rf"从家[^,;。→\n]*(?:,\s*{_WALK_TIME})?", outbound, text)
    text = re.sub(r"\([,;、]\s*", "(", text)
    text = re.sub(rf"(?:步行|走路|走)?回家(?:\s*\({_WALK_TIME}\)|{_WALK_TIME})?", "返程", text)
    text = re.sub(r"\(\s*隔壁\s*\)", "", text)
    return re.sub(r"\(\s*隔壁\s*[,;、]\s*", "(", text)


def sanitize_private_text(text: str) -> str:
    """Never retain embedded links. Validated official origins are handled separately."""
    text = unicodedata.normalize("NFKC", unquote(html.unescape(text)))
    text = _hide_home_directions(_URL.sub("", text))
    text = re.sub(r"(?i)(?:bearer\s+|(?:password|token|secret|密码|口令|密钥)\s*[:=：]\s*)[^\s，。；]+", "[已隐去]", text)
    # Consume the entire grouped number before shorter phone patterns see its prefix.
    text = _GROUPED_PHONE.sub(lambda m: "[电话已隐去]" if sum(c.isdigit() for c in m[0]) >= 7 else m[0], text)
    text = re.sub(r"(?<!\d)\+[1-9](?:[\s().-]?\d){7,14}(?!\d)", "[电话已隐去]", text)
    text = re.sub(r"(?i)\b(?:www\.|[\w.-]+\.[a-z]{2,}/)\S+|[a-f0-9]{32,}", "", text)
    text = re.sub(r":fare\[.*?\]", "", text, flags=re.I)
    for pattern in (*privacy.CREDENTIAL, *privacy.BOOKING, *privacy.IDENTITY,
                    privacy.CARD, privacy.EMAIL, *privacy.ORDER):
        text = pattern.sub("[已隐去]", text)
    for value in privacy.phone_numbers(text):
        text = text.replace(value, "[电话已隐去]")
    text = privacy.FLIGHT.sub(_redact_code, text)
    text = " ".join(text.split()).rstrip(" :：")
    if privacy.scan_text(text, _POLICY):
        return "[已隐去]"
    return text


def _origin(raw):
    if not isinstance(raw, str) or len(raw) > 180:
        return None
    try:
        parts = urlsplit(raw)
        host = parts.hostname or ""
        if (parts.scheme in ("https", "http") and not parts.username and not parts.password
                and re.fullmatch(r"[a-z0-9.-]+\.[a-z]{2,}", host)
                and not re.search(r"[a-f0-9]{32,}|affiliate|tracking", host)
                and not privacy.scan_text(host, _POLICY)):
            return f"{parts.scheme}://{host}"
    except ValueError:
        pass
    return None


def iso_date(value):
    try:
        return date.fromisoformat(str(value)[:10]).isoformat()
    except ValueError:
        return ""


def _read(directory: int, name: str):
    try:
        fd = os.open(name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=directory)
        with os.fdopen(fd, "rb") as stream:
            mode = os.fstat(fd)
            if not stat.S_ISREG(mode.st_mode) or mode.st_nlink > 1:
                raise ValueError("Unsafe workspace input")
            return yaml.safe_load(stream)
    except (OSError, yaml.YAMLError, UnicodeError):
        raise ValueError("Cannot read workspace YAML") from None


def _records(directory: int, pattern: str):
    """Descend by directory descriptor so a symlink can never redirect a read."""
    head, _, rest = pattern.partition("/")
    names = sorted(os.listdir(directory))
    for name in names if "*" in head else [head]:
        if name == "raw" or name not in names or (head == "*.yaml" and not name.endswith(".yaml")):
            continue
        if rest:
            if head == "*" and not stat.S_ISDIR(os.stat(name, dir_fd=directory, follow_symlinks=False).st_mode):
                continue
            try:
                child = os.open(name, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=directory)
            except OSError:
                raise ValueError("Unsafe workspace directory") from None
            try:
                yield from _records(child, rest)
            finally:
                os.close(child)
        else:
            data = _read(directory, name)
            if isinstance(data, dict):
                key = name.removesuffix(".yaml")
                data = data[key] if isinstance(data.get(key), list) else [data]
            for row in data or ():
                if isinstance(row, dict) and not _is_ai_noise(row):
                    yield row


def _private(place):
    return (place.get("kind") == "lodging" or str(place.get("id", "")).lower() == "home"
            or any(_STAY.search(str(place.get(key))) for key in ("name", "name_local")))


def _read_version_meta(directory: int) -> tuple[int | None, str | None]:
    """Count version entries and read only the latest timestamp from plan/versions.jsonl safely."""
    try:
        plan_fd = os.open("plan", os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=directory)
    except OSError:
        return None, None
    try:
        fd = os.open("versions.jsonl", os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=plan_fd)
    except OSError:
        return None, None
    finally:
        os.close(plan_fd)
    try:
        with os.fdopen(fd, "rb") as stream:
            mode = os.fstat(fd)
            if not stat.S_ISREG(mode.st_mode) or mode.st_nlink > 1:
                raise ValueError("Unsafe workspace versions file")
            count = 0
            last_line = b""
            for raw in stream:
                stripped = raw.strip()
                if stripped:
                    count += 1
                    last_line = stripped
    except OSError:
        return None, None
    if count == 0:
        return None, None
    committed_at: str | None = None
    try:
        entry = json.loads(last_line.decode("utf-8"))
        raw_ts = entry.get("committed_at") if isinstance(entry, dict) else None
        if isinstance(raw_ts, str):
            parsed = datetime.fromisoformat(raw_ts.replace("Z", "+00:00"))
            committed_at = parsed.strftime("%Y-%m-%d %H:%M UTC")
    except (ValueError, UnicodeError):
        committed_at = None
    return count, committed_at


class WorkspaceSource:
    def __init__(self, path: Path):
        if "raw" in path.parts or path.is_symlink() or "raw" in path.resolve().parts:
            raise ValueError("Unsafe workspace root")
        fd = os.open(path, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
        try:
            self.trip = _read(fd, "trip.yaml")
            places = list(_records(fd, "plan/places.yaml"))
            self.bookings = list(_records(fd, "plan/bookings.yaml"))
            self.days = sorted(_records(fd, "plan/days/*.yaml"), key=lambda d: str(d.get("date")))
            self.items = list(_records(fd, "ledger/items/*.yaml"))
            self.checks = list(_records(fd, "ledger/checks/*.yaml"))
            self.evidence = list(_records(fd, "evidence/*/*.yaml"))
            self.version_number, self.version_committed_at = _read_version_meta(fd)
        finally:
            os.close(fd)
        if not isinstance(self.trip, dict) or not self.days or not all(iso_date(d.get("date")) for d in self.days):
            raise ValueError("Expected trip metadata and dated days")
        self.hidden = {"home"}
        self.excluded = set()
        for place in filter(_private, places):
            self.hidden.add(place.get("id"))
            for key in ("name", "name_local", "address", "street", "door"):
                if place.get(key):
                    self.excluded.add(str(place[key]).casefold())
            self.excluded.update(str(a).casefold() for a in place.get("aliases") or [] if a)
            if len(str(place.get("id") or "")) >= 3:
                self.excluded.add(str(place["id"]).casefold())
        self.hidden.discard(None)
        self.places = [p for p in places if p.get("id") and p["id"] not in self.hidden]
        self.bookings = [b for b in self.bookings if b.get("place") not in self.hidden and not _private(b)
                         and b.get("status", "to_buy") in ("to_buy", "on_site", "pending", "planned", "unbooked")]
        self.evidence = [e for e in self.evidence if e.get("place_id") not in self.hidden
                         and not e.get("synthetic")]

    def clean(self, value, limit=120):
        if isinstance(value, dict):
            value = value.get("zh") or value.get("en")
        if not isinstance(value, str) or not value:
            return ""
        value = sanitize_private_text(value)
        if _STAY.search(value) or any(s in value.casefold() for s in self.excluded):
            return ""
        value = _MONEY.sub("（见预算）", value)
        for _ in range(20):
            price = find_bare_price_literal(value)
            if not price:
                break
            if price not in value:
                return ""
            value = value.replace(price, "（见预算）")
        value = _shorten(value, limit)
        return "" if find_bare_price_literal(value) or privacy.scan_text(value, _POLICY) else value

    def link(self, row):
        hours = row.get("hours_source") or {}
        for link in [row.get("url"), *list(row.get("links") or []), hours.get("url")]:
            origin = _origin(link.get("url") if isinstance(link, dict) else link)
            if origin and not any(term in origin for term in self.excluded):
                return origin
        return None


def _price(value, currency=None):
    if isinstance(value, dict):
        currency = value.get("currency") or currency
        if value.get("amount_minor") is not None:
            cents = value["amount_minor"]
            if type(cents) is int and 0 <= cents < 100000000 and re.fullmatch(r"[a-zA-Z]{3}", str(currency or "")):
                return currency.upper(), cents
            return None
        value = value.get("amount_per_person", value.get("amount"))
    text = str(value).strip()
    if re.match(r"^[-−]", text):
        return None
    if currency and re.fullmatch(_AMOUNT, text):
        text += " " + str(currency)
    matches = list(_MONEY.finditer(text))
    if len(matches) != 1 or re.search(r"\d\s*[-–~至]\s*\d", text):
        return None
    prefix, number, before, suffix = matches[0].groups()
    unit = (prefix or suffix).upper()
    return _CURRENCY.get(unit, unit), int(Decimal((number or before).replace(",", ".")) * 100)


def price_rows(source):
    rows = []
    for place in source.places:
        prices = place.get("price")
        if not prices:
            continue
        if not isinstance(prices, dict) or {"amount", "amount_minor"} & prices.keys():
            prices = {"entry": prices}
        for key, raw in prices.items():
            if key in ("source", "checked", "note", "currency", "url"):
                continue
            money = _price(raw, prices.get("currency") or place.get("currency"))
            if money:
                rows.append((place, str(key), money, raw if isinstance(raw, dict) else {}))
    for booking in source.bookings:
        for fare in booking.get("fares") or []:
            money = _price(fare)
            if money and not fare.get("included_in"):
                rows.append((booking, fare.get("ticket") or "交通票", money, fare))
    counts = Counter(currency for _, _, (currency, _), _ in rows)
    primary = "EUR" if "EUR" in counts or not counts else counts.most_common(1)[0][0]
    return primary, [(row, key, amount, raw) for row, key, (curr, amount), raw in rows if curr == primary]
