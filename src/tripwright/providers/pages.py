"""One fetch of a web page to see whether a quoted sentence is on it (A5 web evidence).

The host reads rules, opening hours and events on the web and records them with the sentence it read. With network,
the service may fetch the page once and say whether that sentence is there: `true`, `false`, or `unchecked` with the
reason (no network, a page that needs scripts, a PDF). Only http and https to public addresses; private, loopback and
link-local addresses are refused, redirects included, so a remote service cannot be pointed at its own network.
"""

from __future__ import annotations

import asyncio
import ipaddress
import re
import unicodedata
from html.parser import HTMLParser
from urllib.parse import urljoin, urlsplit

import httpx

from .common import user_agent


class PageUnavailable(Exception):
    """The page could not be read; `reason` is shown with `quote_found: unchecked`."""

    def __init__(self, reason: str):
        super().__init__(reason)
        self.reason = reason


def public_url(url: str) -> tuple[str, int]:
    parts = urlsplit(url)
    if parts.scheme not in ("http", "https") or not parts.hostname:
        raise ValueError("must be an http or https address with a host")
    return parts.hostname, parts.port or (443 if parts.scheme == "https" else 80)


async def refuse_private(host: str, port: int):
    try:
        addresses = await asyncio.get_running_loop().getaddrinfo(host, port, type=0)
    except OSError as error:
        raise PageUnavailable(f"cannot resolve {host}: {error}") from None
    for *_, address in addresses:
        ip = ipaddress.ip_address(address[0].split("%")[0])
        if not ip.is_global or ip.is_multicast:
            raise PageUnavailable(f"{host} is not a public address; the page was not fetched")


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


def page_text(body: str, content_type: str) -> str:
    if "html" not in content_type:
        return body
    parser = Text()
    parser.feed(body)
    parser.close()
    return " ".join(parser.parts)


SAME = str.maketrans({"‘": "'", "’": "'", "‚": "'", "“": '"', "”": '"', "„": '"',
                      "–": "-", "—": "-", "−": "-", " ": " ", " ": " "})


def plain(text: str) -> str:
    """Text compared loosely: compatible forms, case, typographic quotes and dashes, and runs of spaces are the same."""
    return re.sub(r"\s+", " ", unicodedata.normalize("NFKC", text).translate(SAME).casefold()).strip()


_CLOCK_RE = re.compile(r"\b\d{1,2}[:.]\d{2}\b")
_TABLE_SEP_RE = re.compile(r"[:;|\n]")


def _normalize_ranges(text: str) -> str:
    """Collapse spaces around hyphens inside time/weekday ranges (e.g. '08:00 - 23:00' <-> '08:00-23:00')."""
    return re.sub(r"(\w)\s*-\s*(\w)", r"\1-\2", text)


_QUOTE_TOKEN_RE = re.compile(r"\b\d{1,2}[:.]\d{2}\b|\b\d+\b|[^\W\d_]{2,}", re.UNICODE)


def _elided_from(wanted: list[str], tokens: list[str], start: int) -> bool:
    """Whether `wanted` is `tokens[start:]` with some tokens left out, none of them a clock time: a quote may drop
    words between its parts, never a time (dropping one would attach a later time to an earlier label)."""
    position = start
    for item in wanted:
        while position < len(tokens) and tokens[position] != item:
            if _CLOCK_RE.fullmatch(tokens[position]):
                return False
            position += 1
        if position == len(tokens):
            return False
        position += 1
    return True


def _table_quote_on(pq: str, pt: str) -> bool:
    """Match an opening-hours quote that leaves out words between table/column cells.

    HTML tables and multi-column layouts flatten into runs like 'Climbing: Bistro: Warm kitchen: Mo - So: 9.00 to
    22.00', so a host quoting 'Climbing: Mo - So: 9.00 to 22.00' misses a strict substring check. Only enabled when
    the quote carries a cell separator and clock times. The quote must be the page's own words with some left out,
    the way a quotation uses an ellipsis: every word, number and time in the page's order, within one compact
    window, no time skipped. A quote that reorders the page (swapped ranges or weekdays, a label moved), adds a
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
        span = [token for token, seen in zip(tokens[start:], found[start:]) if seen.start() - match.start() <= window_span]
        if _elided_from(wanted, span, 0):
            return True
    return False


def quote_on(quote: str, text: str) -> bool:
    pq = plain(quote)
    if not pq:
        return False
    pt = plain(text)
    if pq in pt:
        return True
    if _normalize_ranges(pq) in _normalize_ranges(pt):
        return True
    return _table_quote_on(pq, pt)


def _clock_key(clock: str) -> str:
    """A clock time as hours:minutes without a leading zero, so 09:00, 9:00 and 9.00 are one time."""
    hours, minutes = re.split(r"[:.]", clock)
    return f"{int(hours)}:{minutes}"


def hours_excerpt(text: str, quote: str, *, limit: int = 200) -> str | None:
    """Short verbatim excerpt from a fetched page around its opening-hours times, for retry guidance: the window that
    holds the most of the quote's clock times (09:00 = 9.00), the earliest of equals. The first shared time alone can
    sit in an exception: on a cable car's page (fix46, 33rd replay set) it was a one-day holiday sentence before the
    season table the host had quoted, so the excerpt offered nothing to copy for the planned date."""
    compact = re.sub(r"\s+", " ", text or "").strip()
    if not compact:
        return None
    clocks = list(_CLOCK_RE.finditer(compact))
    if not clocks:
        return None
    half = max(40, limit // 2)
    wanted = {_clock_key(clock) for clock in _CLOCK_RE.findall(plain(quote))}

    def covered(match: re.Match) -> tuple[int, bool, int]:
        around = compact[max(0, match.start() - half):match.end() + half]
        return (len(wanted & {_clock_key(clock) for clock in _CLOCK_RE.findall(around)}),
                _clock_key(match.group(0)) in wanted, -match.start())

    anchor = max(clocks, key=covered)
    lo = max(0, anchor.start() - half)
    hi = min(len(compact), anchor.end() + half)
    if lo > 0:
        space = compact.find(" ", lo)
        if space != -1 and space < anchor.start():
            lo = space + 1
    if hi < len(compact):
        space = compact.rfind(" ", anchor.end(), hi)
        if space != -1 and space > anchor.end():
            hi = space
    return compact[lo:hi].strip() or None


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

    async def text(self, url: str) -> str:
        for _ in range(self.redirects + 1):
            try:
                host, port = public_url(url)
            except ValueError as error:
                raise PageUnavailable(f"{url}: {error}") from None
            if self.check_address:
                await refuse_private(host, port)
            try:
                async with self.client.stream("GET", url, timeout=self.timeout, follow_redirects=False,
                                              headers={"User-Agent": self.user_agent, "Accept": "text/html,text/plain;q=0.9"}) as response:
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
                    return page_text(body.decode(response.encoding or "utf-8", errors="replace"), content_type)
            except httpx.HTTPError as error:
                raise PageUnavailable(f"the page could not be fetched: {type(error).__name__}") from None
        raise PageUnavailable("too many redirects")

    async def aclose(self):
        if self.owns_client:
            await self.client.aclose()
