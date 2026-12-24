"""How many people use the hosted site, counted on the server.

One row per day, action and account. No cookie, no address, no browser name and no content is stored, and rows are
deleted after 13 months. Read it with ``python -m tripwright.platform.usage`` on the server.
"""
from __future__ import annotations

import os
import sqlite3
import sys
import threading
import time
from collections.abc import Callable
from datetime import datetime, timedelta, timezone
from pathlib import Path

VISIT, SIGN_IN, WEB, AI_APP = "visit", "sign_in", "web", "ai_app"
# Links on pages people share carry ?ref=<name>. Only known names count, so a stranger cannot fill the table.
SOURCES = frozenset({"share", "github", "pypi", "friends", "v2ex", "x", "reddit", "hn", "xhs", "douyin", "sspai"})
_KEEP_DAYS = 400


class UsageLog:
    def __init__(self, path: str | Path = ":memory:", *, clock: Callable[[], float] = time.time) -> None:
        self._clock = clock
        self._lock = threading.Lock()
        self._conn = sqlite3.connect(str(path), check_same_thread=False, isolation_level=None)
        self._conn.execute("PRAGMA busy_timeout=2000")
        self._conn.execute("PRAGMA journal_mode=WAL")
        self._conn.execute("PRAGMA secure_delete=ON")
        self._erased: set[str] = set()
        self._conn.execute(
            "CREATE TABLE IF NOT EXISTS usage_days (day TEXT NOT NULL, action TEXT NOT NULL, account TEXT NOT NULL, "
            "times INTEGER NOT NULL, PRIMARY KEY (day, action, account)) WITHOUT ROWID"
        )
        self._tidied = ""
        self._tidy()

    def _tidy(self) -> None:
        """Drop what is older than the privacy page says, once a day: a server can run for months."""
        if self._tidied != self._day():
            self._conn.execute("DELETE FROM usage_days WHERE day < ?", (self._day(-_KEEP_DAYS),))
            self._tidied = self._day()

    def expire(self) -> None:
        with self._lock:
            self._tidy()

    def _day(self, offset: int = 0) -> str:
        return (datetime.fromtimestamp(self._clock(), timezone.utc) + timedelta(days=offset)).date().isoformat()

    def note(self, action: str, account: str = "") -> None:
        """Count one action. Counting never breaks the request it counts."""
        try:
            with self._lock:
                if account in self._erased:
                    return
                self._tidy()
                self._conn.execute(
                    "INSERT INTO usage_days VALUES (?, ?, ?, 1) ON CONFLICT DO UPDATE SET times = times + 1",
                    (self._day(), action, account),
                )
        except sqlite3.Error as exc:
            print(f"usage: not counted: {type(exc).__name__}", file=sys.stderr)

    def note_visit(self, source: str | None) -> None:
        self.note(VISIT)
        if source in SOURCES:
            self.note(f"{VISIT}:{source}")

    def close(self) -> None:
        self._conn.close()

    def reassign(self, source_account: str, target_account: str) -> int:
        """Two accounts became one: the same person must not count twice. No trip moves here, so it reports none."""
        with self._lock:
            self._conn.execute(
                "INSERT INTO usage_days SELECT day, action, ?, times FROM usage_days WHERE account = ? "
                "ON CONFLICT DO UPDATE SET times = times + excluded.times", (target_account, source_account),
            )
            self._conn.execute("DELETE FROM usage_days WHERE account = ?", (source_account,))
        return 0

    def erase(self, account: str) -> None:
        """Remove one account's counts. A request of it that is still running is not counted again."""
        with self._lock:
            self._erased.add(account)
            self._conn.execute("DELETE FROM usage_days WHERE account = ?", (account,))
            self._conn.execute("PRAGMA wal_checkpoint(TRUNCATE)")

    def people(self, first_day: str, last_day: str, *actions: str) -> int:
        marks = ",".join("?" * len(actions))
        with self._lock:
            return self._conn.execute(
                f"SELECT COUNT(DISTINCT account) FROM usage_days WHERE day BETWEEN ? AND ? AND action IN ({marks})",
                (first_day, last_day, *actions),
            ).fetchone()[0]

    def times(self, day: str, action: str) -> int:
        with self._lock:
            return self._conn.execute(
                "SELECT COALESCE(SUM(times), 0) FROM usage_days WHERE day = ? AND action = ?", (day, action)
            ).fetchone()[0]

    def report(self, days: int = 14) -> str:
        lines = ["day (UTC)   people  on site  AI apps  sign-ins  AI requests  visits  from shared pages"]
        for offset in range(-days + 1, 1):
            day = self._day(offset)
            lines.append(
                f"{day}  {self.people(day, day, WEB, AI_APP):6}  {self.people(day, day, WEB):7}  "
                f"{self.people(day, day, AI_APP):7}  {self.times(day, SIGN_IN):8}  {self.times(day, AI_APP):11}  "
                f"{self.times(day, VISIT):6}  {self.times(day, VISIT + ':share'):17}"
            )
        lines.append(f"last 30 days: {self.people(self._day(-29), self._day(), WEB, AI_APP)} people")
        return "\n".join(lines)


def main() -> None:
    path = Path(os.environ.get("TRIPWRIGHT_DATA_DIR", ".")) / "usage.sqlite"
    if not path.is_file():
        sys.exit(f"no usage file at {path}")
    print(UsageLog(path).report())


if __name__ == "__main__":
    main()
