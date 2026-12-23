"""What AI apps were given: client registrations and connections. Must outlive a restart, or every app disconnects.

One approval starts one connection (``family_id``). It lives in the refresh tokens descended from that approval, and every
access token names it, so removing those rows ends the app's access at once.
"""
from __future__ import annotations

import hashlib
import json
import sqlite3
import threading
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any


@dataclass(frozen=True)
class RegisteredOAuthClient:
    client_id: str
    client_name: str
    redirect_uris: tuple[str, ...]
    grant_types: tuple[str, ...]
    response_types: tuple[str, ...]
    token_endpoint_auth_method: str
    created_at: int
    client_secret_hash: str | None = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "client_id": self.client_id,
            "client_name": self.client_name,
            "redirect_uris": list(self.redirect_uris),
            "grant_types": list(self.grant_types),
            "response_types": list(self.response_types),
            "token_endpoint_auth_method": self.token_endpoint_auth_method,
            "client_id_issued_at": self.created_at,
        }


@dataclass(frozen=True)
class RefreshGrant:
    user_id: str
    client_id: str
    resource: str
    scopes: tuple[str, ...]
    family_id: str
    expires_at: float


@dataclass(frozen=True)
class Connection:
    user_id: str
    client_id: str
    app_name: str  # what the app calls itself; empty when it connected before this was recorded
    return_host: str  # where the approval was sent
    connected_at: float


def hash_secret(value: str) -> str:
    """Secrets here are random and long, so a plain digest is enough to make a stolen database useless."""
    return hashlib.sha256(value.encode("utf-8")).hexdigest()


# ChatGPT registers when the connection is added, and the person may sign in days later.
UNUSED_CLIENT_TTL_S = 30 * 86400
# A registration is at most 16 KB, so these take at most 80 MB.
MAX_UNUSED_CLIENTS = 5000
_NEVER_APPROVED = "client_id NOT IN (SELECT client_id FROM oauth_approved_clients)"


def _marks(values: Sequence[str]) -> str:
    return ", ".join("?" * len(values))


class OAuthGrantStore:
    """SQLite store. Secrets and tokens are kept only as digests."""

    def __init__(self, db_path: str | Path = ":memory:") -> None:
        self._lock = threading.RLock()
        self._conn = sqlite3.connect(str(db_path), check_same_thread=False, isolation_level=None)
        self._conn.execute("PRAGMA journal_mode=WAL")
        self._conn.execute("PRAGMA busy_timeout=5000")
        self._conn.execute("PRAGMA secure_delete=ON")
        self._conn.executescript(
            """
            CREATE TABLE IF NOT EXISTS oauth_clients (
                client_id TEXT PRIMARY KEY,
                metadata TEXT NOT NULL,
                client_secret_hash TEXT
            );
            CREATE TABLE IF NOT EXISTS oauth_refresh_tokens (
                token_hash TEXT PRIMARY KEY,
                user_id TEXT NOT NULL,
                client_id TEXT NOT NULL,
                resource TEXT NOT NULL,
                scopes TEXT NOT NULL,
                family_id TEXT NOT NULL,
                expires_at REAL NOT NULL,
                used INTEGER NOT NULL DEFAULT 0
            );
            CREATE INDEX IF NOT EXISTS idx_oauth_refresh_family ON oauth_refresh_tokens(family_id);
            CREATE INDEX IF NOT EXISTS idx_oauth_refresh_user ON oauth_refresh_tokens(user_id);
            CREATE TABLE IF NOT EXISTS oauth_connections (
                family_id TEXT PRIMARY KEY,
                app_name TEXT NOT NULL,
                return_host TEXT NOT NULL,
                connected_at REAL NOT NULL
            );
            CREATE TABLE IF NOT EXISTS oauth_approved_clients (client_id TEXT PRIMARY KEY);
            INSERT OR IGNORE INTO oauth_approved_clients SELECT DISTINCT client_id FROM oauth_refresh_tokens;
            """
        )

    def close(self) -> None:
        with self._lock:
            self._conn.close()

    def save_client(self, client: RegisteredOAuthClient) -> None:
        """Anyone may register, so registrations that nobody has approved are dropped: the old ones, then the oldest."""
        with self._lock:
            self._conn.execute(
                f"DELETE FROM oauth_clients WHERE {_NEVER_APPROVED} AND json_extract(metadata, '$.client_id_issued_at') < ?",
                (client.created_at - UNUSED_CLIENT_TTL_S,))
            self._conn.execute(
                f"DELETE FROM oauth_clients WHERE rowid IN (SELECT rowid FROM oauth_clients WHERE {_NEVER_APPROVED} "
                "ORDER BY rowid DESC LIMIT -1 OFFSET ?)", (MAX_UNUSED_CLIENTS - 1,))
            self._conn.execute(
                "INSERT INTO oauth_clients (client_id, metadata, client_secret_hash) VALUES (?, ?, ?)",
                (client.client_id, json.dumps(client.to_dict()), client.client_secret_hash),
            )

    def keep_client(self, client_id: str) -> None:
        """A person approved this app: it may come back with this registration at any time."""
        with self._lock:
            self._conn.execute(
                "INSERT OR IGNORE INTO oauth_approved_clients SELECT client_id FROM oauth_clients WHERE client_id = ?", (client_id,))

    def get_client(self, client_id: str) -> RegisteredOAuthClient | None:
        with self._lock:
            row = self._conn.execute(
                "SELECT metadata, client_secret_hash FROM oauth_clients WHERE client_id = ?", (client_id,)
            ).fetchone()
        if row is None:
            return None
        meta = json.loads(row[0])
        return RegisteredOAuthClient(
            client_id=meta["client_id"],
            client_name=meta["client_name"],
            redirect_uris=tuple(meta["redirect_uris"]),
            grant_types=tuple(meta["grant_types"]),
            response_types=tuple(meta["response_types"]),
            token_endpoint_auth_method=meta["token_endpoint_auth_method"],
            created_at=meta["client_id_issued_at"],
            client_secret_hash=row[1],
        )

    def open_connection(self, token: str, grant: RefreshGrant, *, app_name: str, return_host: str, now: float) -> None:
        with self._lock:
            self._conn.execute("BEGIN IMMEDIATE")
            try:
                self._conn.execute("DELETE FROM oauth_refresh_tokens WHERE expires_at < ?", (now,))
                self._conn.execute(
                    "INSERT INTO oauth_refresh_tokens "
                    "(token_hash, user_id, client_id, resource, scopes, family_id, expires_at) VALUES (?, ?, ?, ?, ?, ?, ?)",
                    (hash_secret(token), *self._columns(grant)),
                )
                self._conn.execute("INSERT INTO oauth_connections VALUES (?, ?, ?, ?)",
                                   (grant.family_id, app_name, return_host, now))
                self._conn.execute("DELETE FROM oauth_connections WHERE family_id NOT IN (SELECT family_id FROM oauth_refresh_tokens)")
                self._conn.execute("COMMIT")
            except BaseException:
                self._conn.execute("ROLLBACK")
                raise

    def extend_connection(self, token: str, grant: RefreshGrant) -> bool:
        """Add the next refresh token. False when the connection ended meanwhile: a disconnect must not be undone."""
        with self._lock:
            added = self._conn.execute(
                "INSERT INTO oauth_refresh_tokens "
                "(token_hash, user_id, client_id, resource, scopes, family_id, expires_at) "
                "SELECT ?, ?, ?, ?, ?, ?, ? WHERE EXISTS (SELECT 1 FROM oauth_refresh_tokens WHERE family_id = ?)",
                (hash_secret(token), *self._columns(grant), grant.family_id),
            )
            return added.rowcount == 1

    @staticmethod
    def _columns(grant: RefreshGrant) -> tuple[Any, ...]:
        return (grant.user_id, grant.client_id, grant.resource, " ".join(grant.scopes), grant.family_id, grant.expires_at)

    def is_connected(self, family_id: str) -> bool:
        with self._lock:
            return self._conn.execute(
                "SELECT 1 FROM oauth_refresh_tokens WHERE family_id = ? LIMIT 1", (family_id,)).fetchone() is not None

    def is_connected_since_before_naming(self, user_ids: Sequence[str], client_id: str) -> bool:
        """For access tokens issued before they named their connection. One made since then does not vouch for them."""
        with self._lock:
            return self._conn.execute(
                f"SELECT 1 FROM oauth_refresh_tokens WHERE client_id = ? AND user_id IN ({_marks(user_ids)}) "
                "AND family_id NOT IN (SELECT family_id FROM oauth_connections) LIMIT 1", (client_id, *user_ids)).fetchone() is not None

    def list_connections(self, user_ids: Sequence[str], *, now: float, refresh_ttl_s: float) -> list[Connection]:
        with self._lock:
            rows = self._conn.execute(
                "SELECT t.user_id, t.client_id, COALESCE(c.app_name, ''), COALESCE(c.return_host, ''), "
                "COALESCE(c.connected_at, MIN(t.expires_at) - ?) "
                "FROM oauth_refresh_tokens t LEFT JOIN oauth_connections c USING (family_id) "
                f"WHERE t.user_id IN ({_marks(user_ids)}) GROUP BY t.family_id HAVING MAX(t.expires_at) >= ?",
                (refresh_ttl_s, *user_ids, now)).fetchall()
        return [Connection(*row) for row in rows]

    def family_of(self, refresh_token: str) -> tuple[str, str] | None:
        """The (family_id, client_id) of a refresh token, spent or not."""
        with self._lock:
            return self._conn.execute("SELECT family_id, client_id FROM oauth_refresh_tokens WHERE token_hash = ?",
                                      (hash_secret(refresh_token),)).fetchone()

    def end_connection(self, family_id: str) -> None:
        with self._lock:
            self._conn.execute("DELETE FROM oauth_refresh_tokens WHERE family_id = ?", (family_id,))

    def end_app(self, user_ids: Sequence[str], client_id: str) -> bool:
        """End every connection of one app to one person."""
        with self._lock:
            ended = self._conn.execute(
                f"DELETE FROM oauth_refresh_tokens WHERE client_id = ? AND user_id IN ({_marks(user_ids)})", (client_id, *user_ids))
            return ended.rowcount > 0

    def erase(self, user_ids: Sequence[str]) -> None:
        """Remove every connection of one person. The apps' own registrations stay: they name nobody."""
        with self._lock:
            self._conn.execute(f"DELETE FROM oauth_refresh_tokens WHERE user_id IN ({_marks(user_ids)})", tuple(user_ids))
            self._conn.execute("DELETE FROM oauth_connections WHERE family_id NOT IN (SELECT family_id FROM oauth_refresh_tokens)")

    def redeem_refresh_token(
        self, token: str, *, now: float, check: Callable[[RefreshGrant], None]
    ) -> RefreshGrant | None:
        """Spend a token once; None means it is not worth anything. ``check`` may raise, which leaves it unspent.

        Presenting a spent token ends the connection: one of the two holders stole it.
        """
        digest = hash_secret(token)
        with self._lock:
            row = self._conn.execute(
                "SELECT user_id, client_id, resource, scopes, family_id, expires_at, used "
                "FROM oauth_refresh_tokens WHERE token_hash = ?", (digest,)
            ).fetchone()
            if row is None or now > row[5]:
                return None
            grant = RefreshGrant(row[0], row[1], row[2], tuple(row[3].split()), row[4], row[5])
            if not row[6]:
                check(grant)
                spent = self._conn.execute(
                    "UPDATE oauth_refresh_tokens SET used = 1 WHERE token_hash = ? AND used = 0", (digest,)
                )
                if spent.rowcount == 1:
                    return grant
            self.end_connection(grant.family_id)
            return None
