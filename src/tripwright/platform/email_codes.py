"""Six-digit codes that prove an email address: when one may be sent, and whether a typed one is right.

One row is one email that was asked for, and it goes after a day. The limits are counted from these rows, so a restart resets
none of them. A row holds digests of the mailbox, the network, the browser and the code, under a key that is not in the database.
"""
from __future__ import annotations

import hmac
import math
import re
import secrets
import sqlite3
import threading
import time
import unicodedata
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path

from tripwright.platform.auth import AuthError
from tripwright.platform.mail import NotMailed

CODE_TTL_S = 600
TRIES = 5
HOUR_S, DAY_S = 3600, 86400

_ADDRESS = re.compile(r"[a-z0-9!#$%&'*+/=?^_`{|}~-]+(\.[a-z0-9!#$%&'*+/=?^_`{|}~-]+)*@([a-z0-9]([a-z0-9-]*[a-z0-9])?\.)+[a-z]([a-z0-9-]*[a-z0-9])")
# These deliver name+anything to name. Elsewhere the two can be different people, so there the address stays as it is.
_PLUS_IS_A_LABEL = frozenset({
    "gmail.com", "outlook.com", "hotmail.com", "live.com", "msn.com", "icloud.com", "me.com", "mac.com", "proton.me", "protonmail.com",
    "pm.me", "fastmail.com",
})


@dataclass(frozen=True)
class EmailLimits:
    address_hour: int = 3
    network_hour: int = 10
    site_day: int = 40
    # Wrong codes for one address, over all its emails: a new code must not start the count of guesses again (NIST SP 800-63B-4, 3.1.3.2).
    wrong_day: int = 20


class EmailRefused(AuthError):
    """``facts`` fill the sentence that the page has for ``code``."""

    def __init__(self, code: str, status_code: int = 400, **facts: object) -> None:
        super().__init__(code, code=code, status_code=status_code)
        self.facts = facts


def read_address(typed: str) -> str:
    """The address to write to. Refuses what is not one, and addresses that anybody can open for ten minutes."""
    address = typed.strip().lower()
    local, _, domain = address.partition("@")
    if len(address) > 254 or len(local) > 64 or not _ADDRESS.fullmatch(address):
        raise EmailRefused("email_invalid")
    labels = domain.split(".")
    if any(".".join(labels[start:]) in _disposable_domains() for start in range(len(labels) - 1)):
        raise EmailRefused("email_disposable")
    return address


def mailbox_of(address: str) -> str:
    """One name for every way to write the same mailbox, so that one person does not become a hundred accounts."""
    local, _, domain = address.partition("@")
    domain = "gmail.com" if domain == "googlemail.com" else domain
    if domain in _PLUS_IS_A_LABEL:
        local = local.partition("+")[0] or local
    if domain == "gmail.com":  # support.google.com/mail/answer/7436150: "you own all dotted versions of your address"
        local = local.replace(".", "")
    return f"{local}@{domain}"


@lru_cache(maxsize=1)
def _disposable_domains() -> frozenset[str]:
    lines = Path(__file__).with_name("disposable_domains.txt").read_text(encoding="ascii").splitlines()
    return frozenset(line for line in lines if line and not line.startswith("#"))


class EmailCodes:
    """At most one code works for a mailbox, once, for ten minutes, in the browser that asked."""

    def __init__(self, db_path: str | Path, key: bytes, *, limits: EmailLimits = EmailLimits(), clock: Callable[[], float] = time.time) -> None:
        self._key, self._limits, self._clock = key, limits, clock
        self._lock = threading.RLock()
        self._conn = sqlite3.connect(str(db_path), check_same_thread=False, isolation_level=None)
        self._conn.execute("PRAGMA journal_mode=WAL")
        self._conn.execute("PRAGMA busy_timeout=5000")
        self._conn.execute("PRAGMA secure_delete=ON")
        self._conn.execute(
            "CREATE TABLE IF NOT EXISTS email_codes (id INTEGER PRIMARY KEY, asked_at REAL NOT NULL, mailbox TEXT NOT NULL, "
            "network TEXT NOT NULL, mailed INTEGER NOT NULL DEFAULT 1, browser TEXT NOT NULL DEFAULT '', for_user TEXT NOT NULL DEFAULT '', "
            "code TEXT NOT NULL DEFAULT '', wrong INTEGER NOT NULL DEFAULT 0)")

    def close(self) -> None:
        with self._lock:
            self._conn.close()

    @contextmanager
    def sending(self, mailbox: str, *, browser: str, network: str, for_user: str = "") -> Iterator[str]:
        """Count one more email and give its code; send it inside the ``with``. The code works once that ended well, and then
        no earlier code for this mailbox does. NotMailed takes the email off the count of the mailbox and of the day. After any
        other error it stays counted, because it may be on its way.

        With ``for_user`` the code adds the address to that account; without, it signs in."""
        box, code = self._digest("mailbox", mailbox), f"{secrets.randbelow(10**6):06d}"
        email = self._count_one_more(box, self._digest("network", network))
        try:
            yield code
        except NotMailed:
            with self._writing() as db:
                db.execute("UPDATE email_codes SET mailed = 0 WHERE id = ?", (email,))
            raise
        with self._writing() as db:
            db.execute("UPDATE email_codes SET code = '' WHERE mailbox = ? AND id < ?", (box, email))
            db.execute("UPDATE email_codes SET browser = ?, for_user = ?, code = ? WHERE id = ? "
                       "AND NOT EXISTS (SELECT 1 FROM email_codes later WHERE later.mailbox = ? AND later.id > ? AND later.code <> '')",
                       (self._digest("browser", browser), self._digest("user", for_user), self._digest("code", mailbox, code), email, box, email))

    def redeem(self, mailbox: str, typed: str, *, browser: str, for_user: str = "") -> None:
        """Spend the code. Returns only when it is the one sent to this mailbox for this browser and this purpose."""
        code = re.sub(r"[\s-]", "", unicodedata.normalize("NFKC", typed))
        if not re.fullmatch(r"[0-9]{6}", code):
            raise EmailRefused("email_code_format")
        box = self._digest("mailbox", mailbox)
        with self._writing() as db:
            sent = self._working(box, browser)
            if sent is None:
                raise EmailRefused("email_code_expired")
            email, purpose, right_code, wrong = sent
            if not hmac.compare_digest(purpose, self._digest("user", for_user)):
                raise AuthError("Session changed while linking", code="link_session_changed", status_code=403)
            right = hmac.compare_digest(right_code, self._digest("code", mailbox, code))
            if right:
                db.execute("UPDATE email_codes SET code = '', wrong = 0 WHERE mailbox = ?", (box,))
            else:
                db.execute("UPDATE email_codes SET wrong = ?, code = ? WHERE id = ?", (wrong + 1, right_code if wrong + 1 < TRIES else "", email))
        if not right:  # said after the count of tries is stored
            left = TRIES - wrong - 1
            raise EmailRefused("email_code_wrong", left=left) if left else EmailRefused("email_code_spent", tries=TRIES)

    def is_waiting(self, mailbox: str, *, browser: str) -> bool:
        """Whether this browser can still enter a code for this mailbox."""
        with self._lock:
            return self._working(self._digest("mailbox", mailbox), browser) is not None

    def expire(self) -> None:
        with self._writing() as db:
            db.execute("DELETE FROM email_codes WHERE asked_at <= ?", (self._clock() - DAY_S,))

    def _working(self, box: str, browser: str) -> tuple[int, str, str, int] | None:
        return self._conn.execute(
            "SELECT id, for_user, code, wrong FROM email_codes WHERE mailbox = ? AND browser = ? AND code <> '' AND asked_at > ?",
            (box, self._digest("browser", browser), self._clock() - CODE_TTL_S)).fetchone()

    def _count_one_more(self, box: str, network: str) -> int:
        """The new row, or a refusal. Counted before sending, so that emails asked for at the same moment count each other."""
        limits, now = self._limits, self._clock()
        self.expire()
        with self._writing() as db:
            def full(since: float, limit: int, where: str, *values: object) -> float | None:
                """When the limit was reached, how long until the oldest that counts no longer does."""
                row = db.execute(f"SELECT asked_at FROM email_codes WHERE {where} AND asked_at > ? ORDER BY asked_at DESC LIMIT 1 OFFSET ?",
                                 (*values, now - since, limit - 1)).fetchone()
                return row[0] + since - now if row else None

            if (wait := full(HOUR_S, limits.address_hour, "mailbox = ? AND mailed", box)) is not None:
                raise EmailRefused("email_often", 429, minutes=math.ceil(wait / 60))
            if db.execute("SELECT TOTAL(wrong) FROM email_codes WHERE mailbox = ?", (box,)).fetchone()[0] >= limits.wrong_day:
                raise EmailRefused("email_guesses", 429)
            if (wait := full(HOUR_S, limits.network_hour, "network = ?", network)) is not None:
                raise EmailRefused("email_network", 429, minutes=math.ceil(wait / 60))
            if full(DAY_S, limits.site_day, "mailed") is not None:
                raise EmailRefused("email_day_full", 429)
            return int(db.execute("INSERT INTO email_codes (asked_at, mailbox, network) VALUES (?, ?, ?)", (now, box, network)).lastrowid or 0)

    @contextmanager
    def _writing(self) -> Iterator[sqlite3.Connection]:
        with self._lock:
            self._conn.execute("BEGIN IMMEDIATE")
            try:
                yield self._conn
                self._conn.execute("COMMIT")
            except BaseException:
                if self._conn.in_transaction:
                    self._conn.execute("ROLLBACK")
                raise

    def _digest(self, *what: str) -> str:
        return hmac.digest(self._key, "\0".join(what).encode(), "sha256").hex()
