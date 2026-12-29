"""Which trips a signed-in traveler has, under which key the engine keeps each one, and which one a conversation is on.

The engine keeps every record under an owner string. Here that string is the trip's *ledger key*: it is made once and
never changes, so a trip can be renamed or move to another account without touching what is stored in it.
"""
from __future__ import annotations

import hashlib
import re
import secrets
import sqlite3
import threading
import time
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from tripwright.storage import Erased

# The trip someone starts by simply talking. It is listed, under the name its plan gives it, once a plan is saved.
FIRST_TRIP = "first-trip"
TRIP_ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{0,47}")
CONVERSATION_DAYS = 180

_FIELDS = "user_id, trip_id, title, created_at, updated_at, is_active, ledger_key, deleted_at"


def _utc_now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="microseconds")


@dataclass(frozen=True)
class TripRecord:
    user_id: str
    trip_id: str
    title: str
    created_at: str
    updated_at: str
    is_active: bool
    ledger_key: str
    deleted_at: str | None = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "trip_id": self.trip_id,
            "owner_user_id": self.user_id,
            "title": self.title,
            "created_at": self.created_at,
            "updated_at": self.updated_at,
            "is_active": self.is_active,
            "deleted_at": self.deleted_at,
        }


@dataclass(frozen=True)
class ErasedTrip:
    """A deleted trip whose records elsewhere may still have to go."""

    ledger_key: str
    user_id: str
    trip_id: str
    erased_at: str


class NameTaken(ValueError):
    """The traveler already has a trip with this ID."""


class CloudTripIndex:
    """Persistent SQLite index of travelers' trips, their conversations and the browser sessions they signed out of."""

    def __init__(self, db_path: str | Path = ":memory:") -> None:
        self._lock = threading.RLock()
        self._path = str(db_path)
        self._conn = sqlite3.connect(self._path, check_same_thread=False, isolation_level=None)
        self._conn.row_factory = sqlite3.Row
        self._conn.execute("PRAGMA secure_delete=ON")
        self._erased_ledgers: set[str] = set()  # a request that is still running may hold one of these until we restart
        self._erased_users: set[str] = set()
        if self._path != ":memory:":
            self._conn.execute("PRAGMA journal_mode=WAL")
            self._conn.execute("PRAGMA busy_timeout=5000")
        self._conn.executescript(
            """
            CREATE TABLE IF NOT EXISTS cloud_user_trips (
                user_id TEXT NOT NULL,
                trip_id TEXT NOT NULL,
                title TEXT NOT NULL,
                created_at TEXT NOT NULL,
                updated_at TEXT NOT NULL,
                is_active INTEGER NOT NULL DEFAULT 0,
                deleted_at TEXT,
                PRIMARY KEY (user_id, trip_id)
            );
            CREATE INDEX IF NOT EXISTS idx_cloud_user_trips_user ON cloud_user_trips(user_id, updated_at DESC);
            CREATE TABLE IF NOT EXISTS revoked_sessions (
                jti TEXT PRIMARY KEY,
                expires_at REAL NOT NULL
            );
            CREATE TABLE IF NOT EXISTS conversation_trips (
                user_id TEXT NOT NULL,
                conversation TEXT NOT NULL,
                ledger_key TEXT NOT NULL,
                used_at REAL NOT NULL,
                PRIMARY KEY (user_id, conversation)
            );
            CREATE TABLE IF NOT EXISTS erased_trips (
                ledger_key TEXT PRIMARY KEY,
                user_id TEXT NOT NULL,
                trip_id TEXT NOT NULL,
                erased_at TEXT NOT NULL
            );
            """
        )
        columns = {row["name"] for row in self._conn.execute("PRAGMA table_info(cloud_user_trips)")}
        if "ledger_key" not in columns:
            self._conn.execute("ALTER TABLE cloud_user_trips ADD COLUMN ledger_key TEXT")
        if "deleted_at" not in columns:
            self._conn.execute("ALTER TABLE cloud_user_trips ADD COLUMN deleted_at TEXT")
        # Trips made before ledger keys were stored are kept under this one.
        self._conn.execute("UPDATE cloud_user_trips SET ledger_key = user_id || ':' || trip_id WHERE ledger_key IS NULL")
        self._conn.execute("CREATE UNIQUE INDEX IF NOT EXISTS idx_cloud_user_trips_ledger ON cloud_user_trips(ledger_key)")
        self._erased_ledgers.update(trip.ledger_key for trip in self.erased())

    def close(self) -> None:
        with self._lock:
            self._conn.close()

    # --- browser sessions ---------------------------------------------------------------

    def revoke_session(self, jti: str, expires_at: float) -> None:
        with self._lock:
            self._conn.execute(
                "INSERT OR REPLACE INTO revoked_sessions (jti, expires_at) VALUES (?, ?)",
                (jti, float(expires_at)),
            )
            self._conn.execute("DELETE FROM revoked_sessions WHERE expires_at <= ?", (time.time(),))

    def is_session_revoked(self, jti: str, now_ts: float) -> bool:
        with self._lock:
            row = self._conn.execute(
                "SELECT expires_at FROM revoked_sessions WHERE jti = ?",
                (jti,),
            ).fetchone()
            return bool(row and float(row["expires_at"]) > now_ts)

    # --- trips --------------------------------------------------------------------------

    def first_ledger(self, user_id: str) -> str:
        """Where a traveler without any trip works until the first message opens one. Never where a deleted trip was."""
        ledger, number = f"{user_id}:{FIRST_TRIP}", 2
        while ledger in self._erased_ledgers:
            ledger, number = f"{user_id}:{FIRST_TRIP}:{number}", number + 1
        return ledger

    def open(self, user_id: str, trip_id: str, title: str = "") -> TripRecord:
        """Add a trip. Raises NameTaken when the traveler has one of that name; two calls at once cannot both succeed."""
        now = _utc_now()
        with self._lock:
            if user_id in self._erased_users:
                raise Erased("This account was deleted")
            ledger = self.first_ledger(user_id)
            if trip_id != FIRST_TRIP or self.by_ledger(ledger) is not None:
                ledger = f"{user_id}:{trip_id}:{secrets.token_hex(4)}"
            old = self._conn.execute("SELECT ledger_key, deleted_at FROM cloud_user_trips WHERE user_id = ? AND trip_id = ?",
                                     (user_id, trip_id)).fetchone()
            if old is not None and old["deleted_at"] is not None:
                # A new trip with the name of a soft-deleted trip replaces it; the old one is cleared for good.
                self._conn.execute("INSERT OR REPLACE INTO erased_trips (ledger_key, user_id, trip_id, erased_at) VALUES (?, ?, ?, ?)",
                                   (old["ledger_key"], user_id, trip_id, now))
                self._conn.execute("DELETE FROM cloud_user_trips WHERE ledger_key = ?", (old["ledger_key"],))
                self._conn.execute("DELETE FROM conversation_trips WHERE ledger_key = ?", (old["ledger_key"],))
                self._erased_ledgers.add(old["ledger_key"])
            try:
                self._conn.execute(
                    f"INSERT INTO cloud_user_trips ({_FIELDS}) VALUES (?, ?, ?, ?, ?, 0, ?, NULL)",
                    (user_id, trip_id, title or trip_id, now, now, ledger),
                )
            except sqlite3.IntegrityError:
                raise NameTaken(trip_id) from None
            return self.set_active(user_id, trip_id)

    def forget(self, record: TripRecord) -> None:
        """Take back a trip that was opened and never written to."""
        with self._lock:
            self._conn.execute("DELETE FROM cloud_user_trips WHERE ledger_key = ?", (record.ledger_key,))
            self._conn.execute("DELETE FROM conversation_trips WHERE ledger_key = ?", (record.ledger_key,))

    def rename(self, record: TripRecord, trip_id: str) -> TripRecord:
        with self._lock:
            old = self._conn.execute("SELECT ledger_key, deleted_at FROM cloud_user_trips WHERE user_id = ? AND trip_id = ? AND ledger_key != ?",
                                     (record.user_id, trip_id, record.ledger_key)).fetchone()
            if old is not None and old["deleted_at"] is not None:
                # The name belonged to a soft-deleted trip: the new trip takes it and the old one is cleared for good.
                now = _utc_now()
                self._conn.execute("INSERT OR REPLACE INTO erased_trips (ledger_key, user_id, trip_id, erased_at) VALUES (?, ?, ?, ?)",
                                   (old["ledger_key"], record.user_id, trip_id, now))
                self._conn.execute("DELETE FROM cloud_user_trips WHERE ledger_key = ?", (old["ledger_key"],))
                self._conn.execute("DELETE FROM conversation_trips WHERE ledger_key = ?", (old["ledger_key"],))
                self._erased_ledgers.add(old["ledger_key"])
            try:
                self._conn.execute("UPDATE cloud_user_trips SET trip_id = ? WHERE ledger_key = ?", (trip_id, record.ledger_key))
            except sqlite3.IntegrityError:
                raise NameTaken(trip_id) from None
            return self.by_ledger(record.ledger_key)  # type: ignore[return-value]

    def saved(self, ledger_key: str, title: str | None) -> None:
        """The trip has a new version: it is the one last worked on."""
        with self._lock:
            record = self.by_ledger(ledger_key)
            if record is not None:
                self._conn.execute("UPDATE cloud_user_trips SET title = ? WHERE ledger_key = ?", (title or record.title, ledger_key))
                self.set_active(record.user_id, record.trip_id)

    def set_active(self, user_id: str, trip_id: str) -> TripRecord:
        """The trip a new conversation starts on. Only writing to a trip or opening it in a conversation changes it."""
        with self._lock:
            self._conn.execute("UPDATE cloud_user_trips SET is_active = (trip_id = ?) WHERE user_id = ?", (trip_id, user_id))
            self._conn.execute(
                "UPDATE cloud_user_trips SET updated_at = ? WHERE user_id = ? AND trip_id = ?",
                (_utc_now(), user_id, trip_id),
            )
            return self.get(user_id, trip_id)  # type: ignore[return-value]

    def _one(self, where: str, values: tuple, *, include_deleted: bool = False) -> TripRecord | None:
        with self._lock:
            base, order, rest = where.partition(" ORDER BY ")
            clause = base if include_deleted else f"{base} AND deleted_at IS NULL"
            if order:
                clause += " ORDER BY " + rest
            row = self._conn.execute(f"SELECT {_FIELDS} FROM cloud_user_trips WHERE {clause} LIMIT 1", values).fetchone()
            return self._row(row) if row else None

    def get(self, user_id: str, trip_id: str, *, include_deleted: bool = False) -> TripRecord | None:
        return self._one("user_id = ? AND trip_id = ?", (user_id, trip_id), include_deleted=include_deleted)

    def by_ledger(self, ledger_key: str, *, include_deleted: bool = False) -> TripRecord | None:
        return self._one("ledger_key = ?", (ledger_key,), include_deleted=include_deleted)

    def active_for(self, user_id: str) -> TripRecord | None:
        return self._one("user_id = ? ORDER BY is_active DESC, updated_at DESC", (user_id,))

    def list_for(self, user_id: str) -> list[TripRecord]:
        with self._lock:
            rows = self._conn.execute(
                f"SELECT {_FIELDS} FROM cloud_user_trips WHERE user_id = ? AND deleted_at IS NULL ORDER BY is_active DESC, updated_at DESC",
                (user_id,),
            ).fetchall()
            return [self._row(r) for r in rows]

    def list_deleted_for(self, user_id: str) -> list[TripRecord]:
        with self._lock:
            rows = self._conn.execute(
                f"SELECT {_FIELDS} FROM cloud_user_trips WHERE user_id = ? AND deleted_at IS NOT NULL ORDER BY deleted_at DESC",
                (user_id,),
            ).fetchall()
            return [self._row(r) for r in rows]

    def soft_delete(self, record: TripRecord) -> None:
        """Hide a trip from the active list and its apps, keeping every record so it can be restored."""
        with self._lock:
            self._conn.execute("UPDATE cloud_user_trips SET deleted_at = ?, is_active = 0 WHERE ledger_key = ?",
                               (_utc_now(), record.ledger_key))

    def restore(self, record: TripRecord) -> TripRecord | None:
        with self._lock:
            self._conn.execute("UPDATE cloud_user_trips SET deleted_at = NULL, updated_at = ? WHERE ledger_key = ?",
                               (_utc_now(), record.ledger_key))
            return self.get(record.user_id, record.trip_id)

    @staticmethod
    def _row(row: sqlite3.Row) -> TripRecord:
        values = dict(row)
        values["is_active"] = bool(values["is_active"])
        values.setdefault("deleted_at", None)
        return TripRecord(**values)

    # --- conversations ------------------------------------------------------------------

    @staticmethod
    def _digest(conversation: str) -> str:
        return hashlib.sha256(conversation.encode("utf-8")).hexdigest()[:32]

    def on_trip(self, user_id: str, conversation: str) -> TripRecord | None:
        """The trip this conversation settled on."""
        with self._lock:
            row = self._conn.execute(
                "SELECT ledger_key FROM conversation_trips WHERE user_id = ? AND conversation = ?",
                (user_id, self._digest(conversation)),
            ).fetchone()
            record = self.by_ledger(row["ledger_key"]) if row else None
            return record if record is not None and record.user_id == user_id else None

    def settle(self, user_id: str, conversation: str, record: TripRecord) -> None:
        now = time.time()
        with self._lock:
            self._conn.execute(
                "INSERT OR REPLACE INTO conversation_trips (user_id, conversation, ledger_key, used_at) SELECT ?, ?, ?, ? "
                "WHERE EXISTS (SELECT 1 FROM cloud_user_trips WHERE ledger_key = ?)",  # it may have been deleted meanwhile
                (user_id, self._digest(conversation), record.ledger_key, now, record.ledger_key),
            )

    def expire(self) -> None:
        with self._lock:
            self._conn.execute("DELETE FROM conversation_trips WHERE used_at < ?", (time.time() - CONVERSATION_DAYS * 86400,))

    # --- deleting -----------------------------------------------------------------------

    def erase(self, record: TripRecord) -> None:
        """The trip is gone for its owner and their apps, and its ledger is on the list of what else has to go."""
        self._erase("ledger_key = ?", (record.ledger_key,))

    def erase_users(self, user_ids: Sequence[str]) -> None:
        """The same for every trip of these accounts. They can open no new one."""
        with self._lock:
            self._erased_users.update(user_ids)
            self._erase(f"user_id IN ({', '.join('?' * len(user_ids))})", tuple(user_ids))

    def _erase(self, chosen: str, values: tuple[str, ...]) -> None:
        with self._lock:
            self._conn.execute("BEGIN IMMEDIATE")
            try:
                self._conn.execute(f"INSERT INTO erased_trips SELECT ledger_key, user_id, trip_id, ? FROM cloud_user_trips WHERE {chosen}",
                                   (_utc_now(), *values))
                self._conn.execute(f"DELETE FROM cloud_user_trips WHERE {chosen}", values)
                self._conn.execute(f"DELETE FROM conversation_trips WHERE {chosen} OR ledger_key IN (SELECT ledger_key FROM erased_trips)", values)
                self._conn.execute("COMMIT")
            except BaseException:
                if self._conn.in_transaction:
                    self._conn.execute("ROLLBACK")
                raise
            self._erased_ledgers.update(trip.ledger_key for trip in self.erased())

    def erased(self) -> list[ErasedTrip]:
        with self._lock:
            return [ErasedTrip(**dict(row)) for row in self._conn.execute(
                "SELECT ledger_key, user_id, trip_id, erased_at FROM erased_trips ORDER BY erased_at, ledger_key")]

    def forget_erased(self, ledger_key: str) -> None:
        """Nothing of this trip is left anywhere."""
        with self._lock:
            self._conn.execute("DELETE FROM erased_trips WHERE ledger_key = ?", (ledger_key,))
            self._conn.execute("PRAGMA wal_checkpoint(TRUNCATE)")

    # --- joining two accounts -----------------------------------------------------------

    def names_in(self, from_user_id: str, to_user_id: str) -> dict[str, str]:
        """The trips of one account whose ID the other also uses, each with an ID that is free in both."""
        with self._lock:
            taken = {record.trip_id for record in self.list_for(to_user_id)}
            moving = sorted(record.trip_id for record in self.list_for(from_user_id))
        names: dict[str, str] = {}
        for name in moving:
            free, number = name, 2
            while free in taken or (free != name and free in moving):
                free, number = f"{name[:44]}-{number}", number + 1
            taken.add(free)
            if free != name:
                names[name] = free
        return names

    def move(self, from_user_id: str, to_user_id: str) -> int:
        """Give every trip and conversation of one account to the other, all or nothing."""
        with self._lock:
            self._conn.execute("BEGIN IMMEDIATE")
            try:
                moved = self._conn.execute(
                    "UPDATE cloud_user_trips SET user_id = ?, is_active = 0 WHERE user_id = ?", (to_user_id, from_user_id)
                ).rowcount
                self._conn.execute("UPDATE OR REPLACE conversation_trips SET user_id = ? WHERE user_id = ?", (to_user_id, from_user_id))
                self._conn.execute("UPDATE erased_trips SET user_id = ? WHERE user_id = ?", (to_user_id, from_user_id))
                self._conn.execute("COMMIT")
            except BaseException:
                self._conn.execute("ROLLBACK")
                raise
        return moved
