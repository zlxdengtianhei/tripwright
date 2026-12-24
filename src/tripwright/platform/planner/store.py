"""How far the site is with each trip it plans: one row for each time somebody asked, and what its finished steps brought.

What the steps brought is there only until the plan is saved or given up. A row belongs to a trip's ledger key and goes with
it (``erase``); who owns the ledger only the trip index knows, so nothing here moves when accounts are joined.
"""
from __future__ import annotations

import json
import secrets
import sqlite3
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from tripwright.platform.allowance import Origin

DAY_S = 24 * 3600
KEPT_FOR_S = 30 * DAY_S  # how it ended is shown that long
_OPEN = "state IN ('waiting', 'working')"
_FIELDS = "id, ledger, lang, browser, network, state, step, error, brought, asked_at, changed_at, deadline"
_LEGACY = {"calls", "usd", "worked_s", "pending_usd", "pending_at", "pending_work"}


@dataclass(frozen=True)
class Run:
    """``state``: waiting, working, done, failed or stopped. ``step`` is the one to do next: requests, places, draft, check,
    fix or save. ``deadline`` is the wall-clock time by which the plan has to be saved, set when its work begins."""

    id: str
    ledger: str
    lang: str
    browser: str
    network: str
    state: str
    step: str
    error: str
    brought: dict[str, Any]  # by the finished steps
    asked_at: float
    changed_at: float
    deadline: float = 0.0

    @property
    def is_open(self) -> bool:
        return self.state in ("waiting", "working")

    @property
    def origin(self) -> Origin:
        return Origin(self.browser, self.network)


class RunStore:
    def __init__(self, directory: Path, *, clock: Callable[[], float] = time.time) -> None:
        self._clock = clock
        self._lock = threading.RLock()
        self._db = sqlite3.connect(directory / "plans.sqlite", check_same_thread=False, isolation_level=None)
        self._db.row_factory = sqlite3.Row
        self._db.execute("PRAGMA busy_timeout=5000")
        self._db.execute("PRAGMA journal_mode=WAL")
        self._db.execute("PRAGMA secure_delete=ON")
        self._open()
        self._db.executescript(
            f"""
            CREATE INDEX IF NOT EXISTS runs_ledger ON runs(ledger);
            CREATE UNIQUE INDEX IF NOT EXISTS runs_open ON runs(ledger) WHERE {_OPEN};
            """
        )

    def _open(self) -> None:
        columns = {row["name"] for row in self._db.execute("PRAGMA table_info(runs)")}
        if columns and not (columns & _LEGACY) and "deadline" in columns:
            return
        with self._lock:
            self._db.execute("BEGIN IMMEDIATE")
            try:
                if columns:
                    self._db.execute("ALTER TABLE runs RENAME TO runs_old")
                self._db.execute(
                    "CREATE TABLE runs (id TEXT PRIMARY KEY, ledger TEXT NOT NULL, lang TEXT NOT NULL, browser TEXT NOT NULL, "
                    "network TEXT NOT NULL, state TEXT NOT NULL, step TEXT NOT NULL, error TEXT NOT NULL, brought TEXT NOT NULL, "
                    "asked_at REAL NOT NULL, changed_at REAL NOT NULL, deadline REAL NOT NULL DEFAULT 0)"
                )
                if columns:
                    copied = [name for name in _FIELDS.split(", ") if name in columns]
                    selected = [name if name != "deadline" or "deadline" in columns else "0 AS deadline" for name in copied]
                    self._db.execute(f"INSERT INTO runs ({', '.join(copied)}) SELECT {', '.join(selected)} FROM runs_old")
                    self._db.execute("DROP TABLE runs_old")
                self._db.execute("COMMIT")
            except BaseException:
                self._db.execute("ROLLBACK")
                raise

    def close(self) -> None:
        with self._lock:
            self._db.close()

    def _runs(self, where: str, *values: object) -> list[Run]:
        with self._lock:
            rows = self._db.execute(f"SELECT {_FIELDS} FROM runs WHERE {where} ORDER BY rowid", values).fetchall()
        return [Run(**{**dict(row), "brought": json.loads(row["brought"])}) for row in rows]

    def last(self, ledger: str) -> Run | None:
        return next(iter(self._runs("ledger = ?", ledger)[-1:]), None)

    def open_runs(self) -> list[Run]:
        """Those under way first, then the others in the order they were asked for."""
        return sorted(self._runs(_OPEN), key=lambda run: run.state != "working")

    def begin(self, ledger: str, lang: str, origin: Origin) -> Run:
        now = self._clock()
        run = Run(id=secrets.token_hex(8), ledger=ledger, lang=lang, browser=origin.browser, network=origin.network, state="waiting",
                  step="requests", error="", brought={}, asked_at=now, changed_at=now)
        with self._lock:
            self._db.execute("BEGIN IMMEDIATE")
            try:
                self._db.execute("DELETE FROM runs WHERE ledger = ?", (ledger,))
                self._db.execute(f"INSERT INTO runs ({_FIELDS}) VALUES ({', '.join('?' * 12)})",
                                 tuple({**vars(run), "brought": "{}"}.values()))
                self._db.execute("COMMIT")
            except BaseException:
                self._db.execute("ROLLBACK")
                raise
        return run

    def change(self, run: Run, **values: Any) -> Run | None:
        """The run as it is then; None when it was stopped, ended or deleted meanwhile."""
        values = {**values, "changed_at": self._clock()}
        stored = {**values, "brought": json.dumps(values["brought"], ensure_ascii=False)} if "brought" in values else values
        with self._lock:
            there = self._db.execute(f"UPDATE runs SET {', '.join(f'{name} = ?' for name in stored)} WHERE id = ? AND {_OPEN}",
                                     (*stored.values(), run.id)).rowcount
        return Run(**{**vars(run), **values}) if there else None

    def end(self, run: Run, state: str, error: str = "") -> None:
        """What the steps brought goes, and where it was asked from: a plan that was saved is counted elsewhere."""
        self.change(run, state=state, error=error, brought={}, browser="", network="")

    def expire(self) -> None:
        for run in self.open_runs():
            if run.changed_at < self._clock() - DAY_S:  # the site was off, or no longer plans trips
                self.end(run, "failed", "expired")
        with self._lock:
            self._db.execute(f"DELETE FROM runs WHERE NOT {_OPEN} AND changed_at < ?", (self._clock() - KEPT_FOR_S,))

    def erase(self, ledger: str) -> None:
        with self._lock:
            self._db.execute("DELETE FROM runs WHERE ledger = ?", (ledger,))
            self._db.execute("PRAGMA wal_checkpoint(TRUNCATE)")
