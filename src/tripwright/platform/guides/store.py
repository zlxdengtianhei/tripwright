"""What the site keeps about uploaded guides besides the text in the trip's ledger: which files came, how far each page
is, and the pictures.

One small database and one directory per trip, under names that say nothing. An upload has as many bytes as its file on
the disk, so a transfer goes on where it broke off, also after a restart. Everything belongs to a trip's ledger key and
goes with it (``erase``); who owns the ledger only the trip index knows, so nothing here moves when accounts are joined.
"""
from __future__ import annotations

import hashlib
import json
import secrets
import shutil
import sqlite3
import threading
import time
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

MB = 1024 * 1024
KEPT_FOR_S = 23 * 3600  # /privacy says a day; what is older is cleared once an hour
FILE_TRIES = 6  # how often one file may break the process that unpacks it, or the server, before it is given up


@dataclass(frozen=True)
class Limits:
    """Every limit is a setting of the site. ``piece`` is one request of an upload."""

    file: int = 500 * MB
    unpacked: int = 2048 * MB
    trip_pages: int = 300
    account: int = 2048 * MB
    site: int = 20 * 1024 * MB
    piece: int = 16 * MB


class Full(Exception):
    """There is no room. ``code`` says where: trip_full, account_full, site_full."""

    def __init__(self, code: str) -> None:
        super().__init__(code)
        self.code = code


class Gone(Exception):
    """The file was deleted while something was still being read from it."""


@dataclass(frozen=True)
class File:
    """``state``: arriving, unpacking, unpacked or failed."""

    id: str
    ledger: str
    name: str
    size: int
    link: str
    state: str
    error: str
    unpacked: int  # pages dealt with, so work goes on behind them
    repeated: int
    tries: int
    held: int  # bytes the original takes, or will take when it has arrived
    changed_at: float


@dataclass(frozen=True)
class Page:
    """``state``: waiting, reading, done or failed. ``text`` may be there before ``finds``: words that came as text, or
    that the traveler corrected, are not transcribed."""

    id: str
    file: str
    ledger: str
    n: int
    name: str
    unit: str
    slices: int
    state: str
    error: str
    text: str | None
    finds: list[dict[str, str]]
    edited: bool
    kept: bool  # ``text`` is in the trip's ledger too
    tries: int
    not_before: float
    made_at: float  # stays, so nothing waits longer than a day because it is tried again and again


_FILE = "id, ledger, name, size, link, state, error, unpacked, repeated, tries, held, changed_at"
_PAGE = "id, file, ledger, n, name, unit, slices, state, error, text, finds, edited, kept, tries, not_before, made_at"


class GuideStore:
    def __init__(self, directory: Path, *, clock: Callable[[], float] = time.time) -> None:
        self._clock = clock
        self._lock = threading.RLock()
        self.directory = directory / "guides"
        self.directory.mkdir(mode=0o700, exist_ok=True)
        self._db = sqlite3.connect(directory / "guides.sqlite", check_same_thread=False, isolation_level=None)
        self._db.row_factory = sqlite3.Row
        self._db.execute("PRAGMA busy_timeout=5000")
        self._db.execute("PRAGMA journal_mode=WAL")
        self._db.execute("PRAGMA secure_delete=ON")
        self._db.executescript(
            """
            CREATE TABLE IF NOT EXISTS files (
                id TEXT PRIMARY KEY, ledger TEXT NOT NULL, name TEXT NOT NULL, size INTEGER NOT NULL, link TEXT NOT NULL DEFAULT '',
                state TEXT NOT NULL, error TEXT NOT NULL DEFAULT '', unpacked INTEGER NOT NULL DEFAULT 0,
                repeated INTEGER NOT NULL DEFAULT 0, tries INTEGER NOT NULL DEFAULT 0, held INTEGER NOT NULL, changed_at REAL NOT NULL
            );
            CREATE INDEX IF NOT EXISTS files_ledger ON files(ledger);
            CREATE TABLE IF NOT EXISTS pages (
                id TEXT PRIMARY KEY, file TEXT NOT NULL, ledger TEXT NOT NULL, n INTEGER NOT NULL, name TEXT NOT NULL, unit TEXT NOT NULL,
                digest TEXT, slices INTEGER NOT NULL DEFAULT 0, size INTEGER NOT NULL DEFAULT 0, state TEXT NOT NULL,
                error TEXT NOT NULL DEFAULT '', text TEXT, finds TEXT NOT NULL DEFAULT '[]', edited INTEGER NOT NULL DEFAULT 0,
                kept INTEGER NOT NULL DEFAULT 0, tries INTEGER NOT NULL DEFAULT 0, not_before REAL NOT NULL DEFAULT 0, made_at REAL NOT NULL,
                UNIQUE (file, n)
            );
            CREATE UNIQUE INDEX IF NOT EXISTS pages_once ON pages(ledger, digest);
            CREATE INDEX IF NOT EXISTS pages_open ON pages(state) WHERE state IN ('waiting', 'reading');
            """
        )

    def close(self) -> None:
        with self._lock:
            self._db.close()

    # --- where things are -----------------------------------------------------------------------------------------------

    def _trip(self, ledger: str) -> Path:
        return self.directory / hashlib.sha256(ledger.encode()).hexdigest()[:32]

    def folder(self, file: File | Page) -> Path:
        return self._trip(file.ledger) / (file.id if isinstance(file, File) else file.file)

    def original(self, file: File) -> Path:
        return self.folder(file) / "original"

    def picture(self, page: Page) -> Path:
        return self.folder(page) / f"{page.n}.jpg"

    def slices(self, page: Page) -> list[Path]:
        return [self.folder(page) / f"{page.n}-{number}.jpg" for number in range(page.slices)]

    @staticmethod
    def answer(piece: Path) -> Path:
        """What the model said about one slice, until all of them are read."""
        return piece.with_suffix(".json")

    # --- files ----------------------------------------------------------------------------------------------------------

    def _files(self, where: str, *values: object) -> list[File]:
        with self._lock:
            return [File(**dict(row)) for row in self._db.execute(f"SELECT {_FILE} FROM files WHERE {where} ORDER BY rowid", values)]

    def file(self, file_id: str) -> File | None:
        return next(iter(self._files("id = ?", file_id)), None)

    def files(self, ledger: str) -> list[File]:
        return self._files("ledger = ?", ledger)

    def open_file(self, ledger: str, name: str, size: int, limits: Limits, account: Sequence[str], *, link: str = "") -> File:
        """Room is taken for the whole file when it is announced. ``account``: the ledgers of the person's trips."""
        with self._lock:
            if max(self._count("pages", ledger), self._count("files", ledger)) >= limits.trip_pages:
                raise Full("trip_full")
            if self.taken(account) + size > limits.account:
                raise Full("account_full")
            if self.taken() + size > limits.site:
                raise Full("site_full")
            file = File(id=secrets.token_hex(8), ledger=ledger, name=name, size=size, link=link, state="arriving", error="",
                        unpacked=0, repeated=0, tries=0, held=size, changed_at=self._clock())
            self.folder(file).mkdir(mode=0o700, parents=True)
            self.original(file).touch(mode=0o600)
            self._db.execute(f"INSERT INTO files ({_FILE}) VALUES ({', '.join('?' * 12)})", tuple(vars(file).values()))
        return file

    def arrived(self, file: File) -> int:
        """How many bytes are here."""
        return self.original(file).stat().st_size if file.state == "arriving" else file.size

    def change_file(self, file: File, **values: object) -> bool:
        """False when the file was deleted meanwhile. Without values it notes that something happened to it just now."""
        values["changed_at"] = self._clock()
        with self._lock:
            return self._db.execute(f"UPDATE files SET {_set(values)} WHERE id = ?", (*values.values(), file.id)).rowcount == 1

    def next_file(self) -> File | None:
        """The first that arrived; one that broke the process before lets the others go first."""
        return min(self._files("state = 'unpacking'"), key=lambda file: file.tries, default=None)

    def end_file(self, file: File, error: str = "") -> None:
        """Nothing more comes out of it, so the original goes."""
        self.original(file).unlink(missing_ok=True)
        nothing = not self.pages_of(file.id) and not (self.file(file.id) or file).repeated
        self.change_file(file, state="failed" if error and nothing else "unpacked", error=error, held=0)

    def drop_file(self, file: File) -> None:
        """Remove a file and its pages."""
        with self._lock:
            self._db.execute("DELETE FROM pages WHERE file = ?", (file.id,))
            self._db.execute("DELETE FROM files WHERE id = ?", (file.id,))
        _remove(self.folder(file))

    # --- pages ----------------------------------------------------------------------------------------------------------

    def _pages(self, where: str, *values: object) -> list[Page]:
        with self._lock:
            rows = self._db.execute(f"SELECT {_PAGE} FROM pages WHERE {where}", values).fetchall()
        return [Page(**{**dict(row), "finds": json.loads(row["finds"]), "edited": bool(row["edited"]), "kept": bool(row["kept"])}) for row in rows]

    def page(self, page_id: str) -> Page | None:
        return next(iter(self._pages("id = ?", page_id)), None)

    def pages(self, ledger: str) -> list[Page]:
        return self._pages("ledger = ? ORDER BY (SELECT rowid FROM files WHERE id = file), n", ledger)

    def pages_of(self, file_id: str) -> list[Page]:
        return self._pages("file = ? ORDER BY n", file_id)

    def add_page(self, file: File, limits: Limits, account: Sequence[str], *, n: int, name: str, unit: str, digest: str | None = None,
                 slices: int = 0, size: int = 0, text: str | None = None, error: str = "") -> Page | None:
        """The next page of a file; None when the trip already has the same one. A page that could not be read before gets a
        new chance when it is sent again."""
        made = Page(id=secrets.token_hex(8), file=file.id, ledger=file.ledger, n=n, name=name, unit=unit, slices=slices,
                    state="failed" if error else "waiting", error=error, text=text, finds=[], edited=False, kept=False, tries=0,
                    not_before=0, made_at=self._clock())
        with self._lock:
            if self.file(file.id) is None:
                self._sweep(made)
                raise Gone
            for old in self._pages("ledger = ? AND digest = ?", file.ledger, digest) if digest else []:
                if old.state == "failed" and old.text is None:
                    self.drop_page(old)
                    continue
                if old.state == "failed":
                    self.change_page(old, state="waiting", error="", tries=0, not_before=0)
                self._sweep(made)
                self._db.execute("UPDATE files SET unpacked = ?, repeated = repeated + 1 WHERE id = ?", (n, file.id))
                return None
            if self._count("pages", file.ledger) >= limits.trip_pages:
                self._sweep(made)
                raise Full("trip_full")
            for whose, limit, code in ((account, limits.account, "account_full"), ((), limits.site, "site_full")):
                if self.taken(whose) + size > limit:
                    self._sweep(made)
                    raise Full(code)
            self._db.execute("BEGIN IMMEDIATE")  # both or neither: a page that is made twice would be taken for a repeated one
            try:
                self._db.execute(f"INSERT INTO pages ({_PAGE}, digest, size) VALUES ({', '.join('?' * 18)})",
                                 (*{**vars(made), "finds": "[]"}.values(), digest, size))
                self._db.execute("UPDATE files SET unpacked = ? WHERE id = ?", (n, file.id))
                self._db.execute("COMMIT")
            except BaseException:
                self._db.execute("ROLLBACK")
                raise
        return made

    def change_page(self, page: Page, **values: object) -> bool:
        """False when the page was deleted, or its text corrected, after ``page`` was looked up."""
        if "finds" in values:
            values["finds"] = json.dumps(values["finds"], ensure_ascii=False)
        with self._lock:
            return self._db.execute(f"UPDATE pages SET {_set(values)} WHERE id = ? AND text IS ?", (*values.values(), page.id, page.text)).rowcount == 1

    def next_pages(self, busy: set[str], room: int) -> list[Page]:
        """What to read now, the trips in turn: a trip with 300 pages does not keep one with a single page waiting."""
        ready = [page for page in self._pages("state IN ('waiting', 'reading') AND not_before <= ? ORDER BY made_at, n", self._clock())]
        load: dict[str, int] = {}
        for page in ready:
            load[page.ledger] = load.get(page.ledger, 0) + (page.id in busy)
        chosen: list[Page] = []
        waiting = [page for page in ready if page.id not in busy]
        while waiting and len(chosen) < room:
            page = min(waiting, key=lambda page: load[page.ledger])
            load[page.ledger] += 1
            waiting.remove(page)
            chosen.append(page)
        return chosen

    def end_page(self, page: Page, **values: object) -> bool:
        """The page is read: the slices for the model go, the picture for the traveler stays."""
        there = self.change_page(page, state="done", error="", slices=0, size=self._kept(page), **values)
        if there:
            self._sweep(page, keep_picture=True)
        return there

    def drop_page(self, page: Page) -> None:
        with self._lock:
            self._db.execute("DELETE FROM pages WHERE id = ?", (page.id,))
        self._sweep(page)

    def ask_again(self, page: Page) -> bool:
        """Forget what the model said about it."""
        for piece in self.slices(page):
            self.answer(piece).unlink(missing_ok=True)
        return self.change_page(page, state="waiting", error="", tries=0, not_before=0)

    def _sweep(self, page: Page, *, keep_picture: bool = False) -> None:
        pieces = self.slices(page)
        for path in [*pieces, *map(self.answer, pieces), *([] if keep_picture else [self.picture(page)])]:
            path.unlink(missing_ok=True)

    # --- room and time ---------------------------------------------------------------------------------------------------

    def _kept(self, page: Page) -> int:
        """Bytes of the picture that stays."""
        picture = self.picture(page)
        return picture.stat().st_size if picture.is_file() else 0

    def _count(self, table: str, ledger: str) -> int:
        with self._lock:
            return self._db.execute(f"SELECT COUNT(*) FROM {table} WHERE ledger = ?", (ledger,)).fetchone()[0]

    def taken(self, ledgers: Sequence[str] = ()) -> int:
        """Bytes on the disk, and those announced: of these trips, or of the whole site."""
        where = f"WHERE ledger IN ({', '.join('?' * len(ledgers))})" if ledgers else ""
        with self._lock:
            return sum(self._db.execute(f"SELECT COALESCE(SUM({column}), 0) FROM {table} {where}", tuple(ledgers)).fetchone()[0]
                       for table, column in (("files", "held"), ("pages", "size")))

    def expire(self) -> None:
        """An upload nobody went on with, and originals and slices nobody could read in a day. The pictures stay."""
        old = self._clock() - KEPT_FOR_S
        for file in self._files("state = 'arriving' AND changed_at < ?", old):
            self.drop_file(file)
        for file in self._files("state = 'unpacking' AND changed_at < ?", old):
            self.end_file(file, "expired")
        for page in self._pages("slices > 0 AND state IN ('waiting', 'reading', 'failed') AND made_at < ?", old):
            self._sweep(page, keep_picture=True)
            self.change_page(page, state="failed", slices=0, size=self._kept(page), error=page.error or "expired")

    def erase(self, ledger: str) -> None:
        with self._lock:
            for table in ("pages", "files"):
                self._db.execute(f"DELETE FROM {table} WHERE ledger = ?", (ledger,))
        _remove(self._trip(ledger))
        with self._lock:
            self._db.execute("PRAGMA wal_checkpoint(TRUNCATE)")


def _set(values: dict[str, object]) -> str:
    return ", ".join(f"{name} = ?" for name in values)


def _remove(folder: Path) -> None:
    """A page that was being written while its folder went leaves the folder not empty; look again before giving up."""
    for left in range(4, -1, -1):
        try:
            shutil.rmtree(folder)
            return
        except FileNotFoundError:
            if not folder.exists():
                return
            if not left:
                raise
            time.sleep(0.2)
        except OSError:
            if not left:
                raise
            time.sleep(0.2)
