"""Where the places of a trip are: asked once, then kept for every trip.

Two free services are asked, komoot's Photon and then OpenStreetMap's Nominatim, in one line of requests a second apart. So
names are put in line as soon as a guide is read, and nobody has to wait for them later. What is kept is a name, a city and
where that is, and nothing about who asked. A name the map does not know is a normal answer, not an error.
"""
from __future__ import annotations

import asyncio
import logging
import re
import sqlite3
import threading
import time
from collections.abc import Callable, Iterable
from concurrent.futures import Future
from dataclasses import dataclass
from functools import partial
from pathlib import Path
from typing import Any, Protocol

from starlette.concurrency import run_in_threadpool

from tripwright.providers.base import Place, ProviderUnavailable, Sourced
from tripwright.platform.place_time import query_allowed
from tripwright.providers.photon import SHORT, PhotonProvider
from tripwright.query import kilometres

log = logging.getLogger("tripwright.planner")
SAME_CITY_KM = 40  # an airport or a palace outside still belongs to its city
ASK_AGAIN_S = 30 * 24 * 3600  # for a name the map did not know
APART_S = 1.0
LOOK_EVERY_S = 1.0
PAUSE_S, LONGEST_PAUSE_S = 15.0, 600.0
SPELLINGS = 3
Where = tuple[float, float]  # latitude, longitude
Name = tuple[str, str]  # a place and its city; an empty place is the city itself
# Words that describe an activity, a verb or a list of activities rather than a place name. A model sometimes writes a
# whole sentence ("在…挑战…并沐浴…" or "Ski down the slopes and enjoy the sunshine") or an activity list
# ("滑雪、攀岩、徒步") into `place`; that must never become a map query.
_ACTIVITY_CUT = re.compile(
    r"[,，;；。！？!?\n、·（(]|(?:并且|并|同时|以及|还有|或者|或|然后|挑战|沐浴|滑雪|攀岩|抱石|徒步|远足|登山|露营|体验|游览|参观|散步|漫步|骑行|游泳|冲浪|拍照|打卡|享受|欣赏|观赏|出发|沿海|看|逛|玩|吃|喝|住|前往|走)",
    re.I,
)
_ACTIVITY = re.compile(r"滑雪|攀岩|抱石|徒步|远足|登山|露营|沐浴|挑战|体验|游览|参观|散步|漫步|骑行|游泳|冲浪|拍照|打卡|享受|欣赏|观赏|出发|沿海|落日|玩|逛", re.I)
_EN_ACTIVITY = frozenset({
    "ski", "skis", "skiing", "hike", "hikes", "hiking", "walk", "walks", "walking", "swim", "swims", "swimming",
    "kayak", "kayaks", "kayaking", "climb", "climbs", "climbing", "boulder", "bouldering", "surf", "surfing",
    "cycle", "cycling", "ride", "riding", "run", "running", "jog", "jogging", "explore", "exploring",
    "sightsee", "sightseeing", "shop", "shopping", "dine", "dining", "eat", "eating", "drink", "drinking",
    "relax", "relaxing", "stroll", "strolling", "wander", "wandering", "enjoy", "enjoying", "sunbathing",
    "picnic", "picnicking", "nap", "napping", "drive", "driving", "see", "seeing", "watch", "watching",
    "look", "looking", "discover", "discovering", "taste", "tasting", "try", "trying", "spend", "spending",
    "play", "playing", "buy", "buying", "take", "taking", "go", "going", "visit", "visiting", "stroll",
})
_ABBREVIATION = re.compile(r"\b(?:St|Dr|Mr|Mrs|Ms|No|Ave|Rd|Str|Mt|Blvd)\.", re.I)
_SENTENCE = re.compile(r"[。！？!?；;\n]")
_GENERIC = {"雪场", "滑雪场", "岩馆", "攀岩馆", "抱石馆", "山", "湖边", "海边", "码头", "海岸", "海岸线", "酒店", "住处", "车站", "市中心", "老城", "公园",
            "ski resort", "slope", "gym", "hotel", "station", "park", "downtown", "old town"}
_LEADING_EN = re.compile(r"^(?:visit|go to|eat at|lunch at|dinner at|breakfast at|stay at|see|explore)\s+", re.I)


def clean_place_name(value: Any) -> str:
    """A short place name fit for a map query, or '' when the text is only an activity or a sentence.

    A full sentence that starts with a place (``在哈尔施塔特滑雪、攀岩、徒步挑战并沐浴…``) keeps the leading place name;
    an activity-only sentence (``滑雪、攀岩、徒步`` or ``参观博物馆`` or ``Ski down the slopes and enjoy the sunshine``)
    gives nothing. Real landmarks such as ``St. Stephen’s Cathedral`` keep their punctuation. Never returns a list or a verb phrase.
    """
    text = " ".join(str(value or "").split())
    if not text:
        return ""
    probe = _ABBREVIATION.sub(lambda match: match.group(0)[:-1], text)
    if _SENTENCE.search(probe) or re.search(r"\.(?:\s|$)", probe) or len(text) > 120:
        return ""
    text = _LEADING_EN.sub("", text)
    text = re.sub(r"^(?:在|去|到|于|往|从)\s*", "", text)
    if any(word in _EN_ACTIVITY for word in re.findall(r"[A-Za-z][A-Za-z’'-]*", text.casefold())):
        return ""
    cut = _ACTIVITY_CUT.split(text, maxsplit=1)[0].strip(" :：,，-—")
    cut = re.sub(r"(?:的时候|时候|附近)?$", "", cut).strip()
    if not cut or len(cut) > 60 or cut.casefold() in _GENERIC or _ACTIVITY.search(cut):
        return ""
    if len(cut.split()) > 8:
        return ""
    return cut


def clean_area(value: Any) -> str:
    """One clean area name from an area field that may hold an activity list; '' when nothing clean is left."""
    text = str(value or "").strip()
    if not text:
        return ""
    for part in re.split(r"[,，、/|;；]+", text):
        cleaned = clean_place_name(part)
        if cleaned:
            return cleaned
    return ""


@dataclass(frozen=True)
class Spot:
    """``state``: waiting, found or unknown."""

    state: str
    at: Where | None = None


def minutes_between(one: Where, other: Where) -> int:
    """From door to door in a city, roughly: on foot when it is near, otherwise by public transport with a wait."""
    km = kilometres(one, other) * 1.3
    return round(min(km * 13, 9 + km * 3.2))


def named(name: str, city: str) -> Name:
    return " ".join(name.split()).casefold()[:120], " ".join(city.split()).casefold()[:80]


class PlaceBook:
    def __init__(self, directory: Path, *, clock: Callable[[], float] = time.time) -> None:
        self._clock = clock
        self._lock = threading.RLock()
        self._db = sqlite3.connect(directory / "places.sqlite", check_same_thread=False, isolation_level=None)
        self._db.execute("PRAGMA busy_timeout=5000")
        self._db.execute("PRAGMA journal_mode=WAL")
        self._db.execute("CREATE TABLE IF NOT EXISTS places (name TEXT NOT NULL, city TEXT NOT NULL, state TEXT NOT NULL DEFAULT 'waiting', "
                         "lat REAL, lon REAL, urgent INTEGER NOT NULL DEFAULT 0, changed_at REAL NOT NULL, PRIMARY KEY (name, city))")
        # Old rows may come from before the filter: drop anything that must not have been kept.
        for name, city in self._db.execute("SELECT name, city FROM places").fetchall():
            if not query_allowed(name, city):
                self._db.execute("DELETE FROM places WHERE name = ? AND city = ?", (name, city))

    def close(self) -> None:
        with self._lock:
            self._db.close()

    def want(self, names: Iterable[tuple[str, str]], *, urgent: bool = False) -> None:
        """Put in line what nobody asked for yet, each after its city; an empty name is the city itself. A name without a
        city is left out: the same name is in many towns. ``urgent``: somebody is waiting for the answer."""
        cleaned_names = []
        for name, city in names:
            if not city.strip():
                continue
            if name.strip():
                name = clean_place_name(name)
                if not name:
                    continue
            if query_allowed(name, city):
                cleaned_names.append((name, city))
        keys = dict.fromkeys(key for name, city in cleaned_names
                             for key in (named("", city), named(name, city)))
        with self._lock:
            for key in keys:
                self._db.execute("INSERT INTO places (name, city, urgent, changed_at) VALUES (?, ?, ?, ?) ON CONFLICT DO UPDATE SET "
                                 "urgent = max(urgent, excluded.urgent) WHERE state = 'waiting'", (*key, urgent, self._clock()))

    def look(self, name: str, city: str) -> Spot:
        if name.strip():
            name = clean_place_name(name)
        if not query_allowed(name, city):
            return Spot("unknown")
        with self._lock:
            row = self._db.execute("SELECT state, lat, lon FROM places WHERE name = ? AND city = ?", named(name, city)).fetchone()
        return Spot("waiting") if row is None else Spot(row[0], (row[1], row[2]) if row[0] == "found" else None)

    def waiting(self, names: Iterable[tuple[str, str]]) -> bool:
        return any(city.strip() and self.look(name, city).state == "waiting" for name, city in names)

    def next(self) -> Name | None:
        with self._lock:
            return self._db.execute("SELECT name, city FROM places WHERE state = 'waiting' ORDER BY urgent DESC, changed_at, rowid LIMIT 1").fetchone()

    def later(self, name: Name) -> None:
        """Let the others go first."""
        with self._lock:
            self._db.execute("UPDATE places SET changed_at = ? WHERE name = ? AND city = ?", (self._clock(), *name))

    def answer(self, name: Name, at: Where | None) -> None:
        with self._lock:
            self._db.execute("UPDATE places SET state = ?, lat = ?, lon = ?, urgent = 0, changed_at = ? WHERE name = ? AND city = ?",
                             ("found" if at else "unknown", *(at or (None, None)), self._clock(), *name))

    def expire(self) -> None:
        with self._lock:
            self._db.execute("DELETE FROM places WHERE state = 'unknown' AND changed_at < ?", (self._clock() - ASK_AGAIN_S,))


class Nominatim(Protocol):
    async def search(self, text: str, *, limit: int = 5) -> Sourced[list[Place]]: ...


class PlaceFinder:
    """Answers what waits in the book. ``submit`` runs a request where the engine runs its own, so the requests that the
    engine sends to Nominatim and these keep one pace. Without ``photon`` only Nominatim is asked."""

    def __init__(self, book: PlaceBook, submit: Callable[[Any], Future], nominatim: Nominatim, photon: PhotonProvider | None) -> None:
        self.book, self._submit, self._nominatim, self._photon = book, submit, nominatim, photon
        self._last = 0.0

    async def run(self, stopping: asyncio.Event) -> None:
        pauses = 0
        while not stopping.is_set():
            wait = LOOK_EVERY_S
            try:
                if waiting := await run_in_threadpool(self.book.next):
                    await run_in_threadpool(self.book.answer, waiting, await self._find(*waiting))
                    wait = pauses = 0
            except (ProviderUnavailable, OSError, TimeoutError) as error:
                wait = min(LONGEST_PAUSE_S, PAUSE_S * 2 ** pauses)
                pauses += 1
                await run_in_threadpool(self.book.later, waiting)
                log.warning("planner: no map service answers (%s); next try in %d s", type(error).__name__, wait)
            except Exception as error:
                log.error("planner: a place could not be looked up: %s", type(error).__name__, exc_info=True)
                await run_in_threadpool(self.book.answer, waiting, None)
            try:
                await asyncio.wait_for(stopping.wait(), wait)
            except TimeoutError:
                continue

    async def _find(self, name: str, city: str) -> Where | None:
        if name.strip():
            name = clean_place_name(name)
        if not query_allowed(name, city):
            return None
        if not name:
            hits = await self._ask(lambda: self._nominatim.search(city, limit=1))
            return (hits[0].lat, hits[0].lon) if hits else None
        if self.book.look("", city).state == "waiting":
            self.book.answer(("", city), await self._find("", city))
        if (center := self.book.look("", city).at) is None:
            return None
        photon = [partial(self._photon.search, spelling, within=_frame(center)) for spelling in _spellings(name)] if self._photon else []
        # Nominatim finds a code like "BER" in the names of travel agencies.
        nominatim = [partial(self._nominatim.search, spelling, limit=5) for spelling in (f"{name}, {city}", name)] if len(name) > SHORT or not name.isascii() else []
        down: ProviderUnavailable | None = None
        for asks in (photon, nominatim):
            try:
                for ask in asks:
                    for hit in await self._ask(ask):
                        if kilometres(center, (hit.lat, hit.lon)) <= SAME_CITY_KM:
                            return hit.lat, hit.lon
            except ProviderUnavailable as error:
                if error.retryable or "HTTP 403" in str(error):  # otherwise it is this name that the service does not take
                    down = error
        if down is not None:
            raise down
        return None

    async def _ask(self, request: Callable[[], Any]) -> list[Place]:
        await asyncio.sleep(max(0.0, self._last + APART_S - time.monotonic()))
        self._last = time.monotonic()
        return (await asyncio.wrap_future(self._submit(request()))).value or []


def _spellings(name: str) -> list[str]:
    """A guide writes a place with its name in a second language, or with the street of the branch behind it."""
    parts = [name, re.sub(r"[(（].*?[)）]", " ", name), *re.findall(r"[(（](.+?)[)）]", name), *re.split(r"[/|·]", name),
             re.split(r"\s(?:am|an der|im|in der|bei|at|near)\s", name)[0]]
    return list(dict.fromkeys(cleaned for part in parts if len(cleaned := " ".join(part.split())) > 1))[:SPELLINGS]


def _frame(center: Where) -> tuple[float, float, float, float]:
    lat, lon = center
    return lon - 0.6, lat - 0.4, lon + 0.6, lat + 0.4
