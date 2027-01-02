"""Deterministic repeated-topic detection for turn.page_cue."""
from __future__ import annotations

import re
import sqlite3
import json
import threading
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Iterable, Protocol

from tripwright.guidance.pack import TopicCluster, TopicTrackerConfig


@dataclass
class TopicState:
    hits: int = 0
    hit_turns: tuple[int, ...] = ()
    last_turn: int = 0
    last_cue_turn: int | None = None
    page_exists: bool = False
    updated_at: float = 0.0


@dataclass(frozen=True)
class PageCue:
    action: str
    topic_key: str
    slug: str
    kind: str
    title_zh: str
    title_en: str
    hits: int
    fare_n: int = 0
    existing_url: str = ""

    def as_signals(self) -> dict[str, Any]:
        return {
            "topic_cue_action": self.action,
            "hits": self.hits,
            "topic_key": self.topic_key,
            "topic_label": self.title_zh,
            "fare_n": self.fare_n,
            "slug": self.slug,
            "kind": self.kind,
            "zh": self.title_zh,
            "en": self.title_en,
            "existing_url": self.existing_url,
        }


class TopicBackend(Protocol):
    def get(self, owner: str, trip_id: str, cluster_id: str) -> TopicState: ...
    def put(self, owner: str, trip_id: str, cluster_id: str, state: TopicState) -> None: ...


class MemoryTopicBackend:
    def __init__(self):
        self.rows: dict[tuple[str, str, str], TopicState] = {}

    def get(self, owner: str, trip_id: str, cluster_id: str) -> TopicState:
        row = self.rows.get((owner, trip_id, cluster_id))
        if row is None:
            return TopicState()
        return TopicState(**row.__dict__)

    def put(self, owner: str, trip_id: str, cluster_id: str, state: TopicState) -> None:
        self.rows[(owner, trip_id, cluster_id)] = TopicState(**state.__dict__)


class SQLiteTopicBackend:
    """Small private table inside the same state.sqlite file, without changing the existing Store schema."""

    def __init__(self, connection_or_path: sqlite3.Connection | str | Path | Any):
        self.owns_connection = False
        if isinstance(connection_or_path, sqlite3.Connection):
            self.connection = connection_or_path
        elif isinstance(connection_or_path, (str, Path)):
            path = Path(connection_or_path).expanduser()
            path.parent.mkdir(parents=True, exist_ok=True)
            self.connection = sqlite3.connect(str(path), check_same_thread=False, isolation_level=None)
            self.owns_connection = True
        elif hasattr(connection_or_path, "connection"):
            self.connection = connection_or_path.connection
        else:
            raise TypeError("SQLiteTopicBackend needs a sqlite3.Connection, a path, or a Store-like object")
        self.lock = getattr(connection_or_path, "lock", None) or threading.RLock()
        with self.lock:
            if self.owns_connection:
                self.connection.execute("PRAGMA busy_timeout=15000")
                self.connection.execute("PRAGMA journal_mode=WAL")
            self.connection.execute(
                "CREATE TABLE IF NOT EXISTS guidance_topic_hits ("
                "owner TEXT NOT NULL, trip_id TEXT NOT NULL, cluster_id TEXT NOT NULL, "
                "hits INTEGER NOT NULL, hit_turns TEXT NOT NULL DEFAULT '[]', last_turn INTEGER NOT NULL, last_cue_turn INTEGER, "
                "page_exists INTEGER NOT NULL DEFAULT 0, updated_at REAL NOT NULL, "
                "PRIMARY KEY(owner, trip_id, cluster_id))"
            )
            columns = {row[1] for row in self.connection.execute("PRAGMA table_info(guidance_topic_hits)")}
            if "hit_turns" not in columns:
                self.connection.execute("ALTER TABLE guidance_topic_hits ADD COLUMN hit_turns TEXT NOT NULL DEFAULT '[]'")
            self._commit()

    def _commit(self) -> None:
        try:
            self.connection.commit()
        except sqlite3.OperationalError:
            pass

    def get(self, owner: str, trip_id: str, cluster_id: str) -> TopicState:
        with self.lock:
            row = self.connection.execute(
                "SELECT hits,hit_turns,last_turn,last_cue_turn,page_exists,updated_at FROM guidance_topic_hits "
                "WHERE owner=? AND trip_id=? AND cluster_id=?",
                (owner, trip_id, cluster_id),
            ).fetchone()
        if row is None:
            return TopicState()
        try:
            hit_turns = tuple(int(item) for item in json.loads(row[1] or "[]"))
        except (TypeError, ValueError, json.JSONDecodeError):
            hit_turns = ()
        return TopicState(hits=int(row[0]), hit_turns=hit_turns, last_turn=int(row[2]), last_cue_turn=row[3], page_exists=bool(row[4]), updated_at=float(row[5]))

    def put(self, owner: str, trip_id: str, cluster_id: str, state: TopicState) -> None:
        with self.lock:
            self.connection.execute(
                "INSERT INTO guidance_topic_hits(owner,trip_id,cluster_id,hits,hit_turns,last_turn,last_cue_turn,page_exists,updated_at) "
                "VALUES(?,?,?,?,?,?,?,?,?) "
                "ON CONFLICT(owner,trip_id,cluster_id) DO UPDATE SET hits=excluded.hits,hit_turns=excluded.hit_turns,last_turn=excluded.last_turn,"
                "last_cue_turn=excluded.last_cue_turn,page_exists=excluded.page_exists,updated_at=excluded.updated_at",
                (owner, trip_id, cluster_id, state.hits, json.dumps(list(state.hit_turns), separators=(",", ":")), state.last_turn, state.last_cue_turn, int(state.page_exists), state.updated_at),
            )
            self._commit()

    def close(self) -> None:
        if self.owns_connection:
            self.connection.close()


class StoragePortTopicBackend:
    """Backend-neutral TopicTracker persistence stored inside any StoragePort (SQLiteStore or PostgresStore).

    Uses the platform 'canvases' table with a dedicated reserved prefix and record_kind='topic_tracker'
    so it never collides with core trip tables such as 'carry' read by ledger.py.
    """

    TABLE = "canvases"
    PREFIX = "__tw_topic__:"

    def __init__(self, store: Any):
        self.store = store
        self.lock = threading.RLock()

    def _record_id(self, trip_id: str, cluster_id: str) -> str:
        return f"{self.PREFIX}{trip_id}:{cluster_id}"

    def get(self, owner: str, trip_id: str, cluster_id: str) -> TopicState:
        rec_id = self._record_id(trip_id, cluster_id)
        with self.lock:
            try:
                rec = self.store.get(self.TABLE, owner, rec_id)
            except (KeyError, ValueError):
                return TopicState()
        return TopicState(
            hits=int(rec.get("hits", 0)),
            hit_turns=tuple(int(x) for x in (rec.get("hit_turns") or ())),
            last_turn=int(rec.get("last_turn", 0)),
            last_cue_turn=rec.get("last_cue_turn"),
            page_exists=bool(rec.get("page_exists", False)),
            updated_at=float(rec.get("updated_at", 0.0)),
        )

    def put(self, owner: str, trip_id: str, cluster_id: str, state: TopicState) -> None:
        rec_id = self._record_id(trip_id, cluster_id)
        payload = {
            "id": rec_id,
            "record_kind": "topic_tracker",
            "kind": "guidance_topic_hits",
            "trip_id": trip_id,
            "cluster_id": cluster_id,
            "hits": state.hits,
            "hit_turns": list(state.hit_turns),
            "last_turn": state.last_turn,
            "last_cue_turn": state.last_cue_turn,
            "page_exists": bool(state.page_exists),
            "updated_at": float(state.updated_at),
        }
        with self.lock:
            self.store.put(self.TABLE, owner, payload)


# Used only when an explicit page request names no configured subject.
_COMPARISON_PAGE = TopicCluster("comparison", "comparison", "compare", "方案对比", "Comparison",
                                ("做个对比页", "比价页"), ("compare page", "comparison page"))


class TopicTracker:
    """Zero-model repeated-topic counter with memory, SQLite and StoragePort (PG/SQLite) persistence backends."""

    def __init__(self, config: TopicTrackerConfig, backend: TopicBackend | sqlite3.Connection | str | Path | Any | None = None, *, cooldown_turns: int = 5):
        self.config = config
        if backend is None:
            self.backend: TopicBackend = MemoryTopicBackend()
        elif isinstance(backend, (sqlite3.Connection, str, Path)):
            self.backend = SQLiteTopicBackend(backend)
        elif hasattr(backend, "backend_name") and hasattr(backend, "get") and hasattr(backend, "put"):
            self.backend = StoragePortTopicBackend(backend)
        elif hasattr(backend, "connection"):
            self.backend = SQLiteTopicBackend(backend)
        else:
            self.backend = backend
        self.cooldown_turns = cooldown_turns

    def observe(
        self,
        owner: str,
        trip_id: str,
        text: str,
        turn_no: int,
        *,
        fare_count: int = 0,
        allow_auto_budget: bool = True,
        option_count: int | None = None,
        existing_pages: Iterable[str] | dict[str, str] | None = None,
    ) -> PageCue | None:
        """Record one user turn and return one PageCue only when the deterministic threshold is met."""
        if not self.config.enabled:
            return None
        normalized = _normalize(text)
        explicit = self._explicit_request(normalized)
        pages = _page_map(existing_pages)
        matches: list[tuple[TopicCluster, list[str], TopicState]] = []
        clusters = self.config.clusters
        if explicit and clusters:
            clusters = (*clusters, _COMPARISON_PAGE)
        for cluster in clusters:
            if cluster is _COMPARISON_PAGE and matches:
                break
            matched = [word for word in (*cluster.keywords_zh, *cluster.keywords_en) if word and _normalize(word) in normalized]
            if not matched:
                continue
            state = self.backend.get(owner, trip_id, cluster.topic_key)
            hit_turns = list(state.hit_turns)
            if turn_no not in hit_turns:
                hit_turns.append(turn_no)
            if self.config.window_turns > 0:
                hit_turns = [turn for turn in hit_turns if turn_no - turn < self.config.window_turns]
            state.hit_turns = tuple(hit_turns)
            state.hits = len(hit_turns)
            state.last_turn = turn_no
            state.updated_at = time.time()
            self.backend.put(owner, trip_id, cluster.topic_key, state)
            matches.append((cluster, matched, state))

        budget_cluster = next((cluster for cluster in self.config.clusters if cluster.default_slug == "budget"), None)
        if allow_auto_budget and budget_cluster is not None and fare_count >= self.config.budget_min_fares and "budget" not in pages:
            state = self.backend.get(owner, trip_id, budget_cluster.topic_key)
            cue = self._cue_if_allowed(owner, trip_id, budget_cluster, state, turn_no, "create", "", fare_count)
            if cue is not None:
                return cue

        best: tuple[TopicCluster, list[str], TopicState] | None = None
        for candidate in matches:
            if best is None or candidate[2].hits > best[2].hits:
                best = candidate
        if best is None:
            return None
        cluster, matched, state = best
        threshold = 1 if explicit else max(1, self.config.default_repeat_threshold)
        if state.hits < threshold:
            return None
        if not explicit:
            count = option_count if option_count is not None else self._inferred_option_count(normalized, matched, fare_count, repeated=state.hits >= threshold)
            if count < self.config.min_options_or_vars:
                return None
        existing_url = pages.get(cluster.default_slug, "")
        action = "update" if cluster.default_slug in pages else "create"
        return self._cue_if_allowed(owner, trip_id, cluster, state, turn_no, action, existing_url, fare_count)

    def mark_page_created(self, owner: str, trip_id: str, topic_key: str) -> None:
        """Mark that the host actually created the page; later observations stay silent instead of nagging."""
        state = self.backend.get(owner, trip_id, topic_key)
        state.page_exists = True
        state.updated_at = time.time()
        self.backend.put(owner, trip_id, topic_key, state)

    def mark_page_removed(self, owner: str, trip_id: str, topic_key: str) -> None:
        """Allow future creation without resetting the conversation or cooldown."""
        state = self.backend.get(owner, trip_id, topic_key)
        state.page_exists = False
        state.updated_at = time.time()
        self.backend.put(owner, trip_id, topic_key, state)

    def state(self, owner: str, trip_id: str, topic_key: str) -> TopicState:
        return self.backend.get(owner, trip_id, topic_key)

    def _cue_if_allowed(self, owner: str, trip_id: str, cluster: TopicCluster, state: TopicState, turn_no: int, action: str, existing_url: str, fare_count: int) -> PageCue | None:
        if state.page_exists and action != "update":
            return None
        if state.last_cue_turn is not None and turn_no - state.last_cue_turn < self.cooldown_turns:
            return None
        state.last_cue_turn = turn_no
        state.updated_at = time.time()
        self.backend.put(owner, trip_id, cluster.topic_key, state)
        return PageCue(
            action=action,
            topic_key=cluster.topic_key,
            slug=cluster.default_slug,
            kind=cluster.kind,
            title_zh=cluster.title_zh,
            title_en=cluster.title_en,
            hits=state.hits,
            fare_n=fare_count,
            existing_url=existing_url,
        )

    def _explicit_request(self, normalized: str) -> bool:
        words = (*self.config.explicit_request_keywords_zh, *self.config.explicit_request_keywords_en)
        return any(word and _normalize(word) in normalized for word in words)

    def _inferred_option_count(self, normalized: str, matched: list[str], fare_count: int, *, repeated: bool) -> int:
        numeric_or_price = len(re.findall(r"(?:\d+(?:[.,]\d+)?\s*(?:€|eur|元|块|人|天|日|晚|次|家)|\d+)", normalized))
        compare_markers = len(re.findall(r"两家|几家|哪些|对比|比较|还是|vs\.?", normalized))
        repeated_signal = 1 if repeated else 0
        return len(set(matched)) + min(2, numeric_or_price) + min(1, compare_markers) + min(2, max(0, fare_count)) + repeated_signal


def _normalize(text: str) -> str:
    return re.sub(r"\s+", " ", text.casefold()).strip()


def _page_map(existing_pages: Iterable[str] | dict[str, str] | None) -> dict[str, str]:
    if existing_pages is None:
        return {}
    if isinstance(existing_pages, dict):
        return {str(slug): str(url) for slug, url in existing_pages.items()}
    return {str(slug): "" for slug in existing_pages}
