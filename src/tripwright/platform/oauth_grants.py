"""What AI apps were given: client registrations and refresh tokens. Must outlive a restart, or every app disconnects."""
from __future__ import annotations

import hashlib
import json
import sqlite3
import threading
from collections.abc import Callable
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


def hash_secret(value: str) -> str:
    """Secrets here are random and long, so a plain digest is enough to make a stolen database useless."""
    return hashlib.sha256(value.encode("utf-8")).hexdigest()


class OAuthGrantStore:
    """SQLite store. Secrets and tokens are kept only as digests."""

    def __init__(self, db_path: str | Path = ":memory:") -> None:
        self._lock = threading.RLock()
        self._conn = sqlite3.connect(str(db_path), check_same_thread=False, isolation_level=None)
        self._conn.execute("PRAGMA journal_mode=WAL")
        self._conn.execute("PRAGMA busy_timeout=5000")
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
            """
        )

    def close(self) -> None:
        with self._lock:
            self._conn.close()

    def save_client(self, client: RegisteredOAuthClient) -> None:
        with self._lock:
            self._conn.execute(
                "INSERT INTO oauth_clients (client_id, metadata, client_secret_hash) VALUES (?, ?, ?)",
                (client.client_id, json.dumps(client.to_dict()), client.client_secret_hash),
            )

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

    def save_refresh_token(self, token: str, grant: RefreshGrant, *, now: float) -> None:
        with self._lock:
            self._conn.execute("DELETE FROM oauth_refresh_tokens WHERE expires_at < ?", (now,))
            self._conn.execute(
                "INSERT INTO oauth_refresh_tokens "
                "(token_hash, user_id, client_id, resource, scopes, family_id, expires_at) VALUES (?, ?, ?, ?, ?, ?, ?)",
                (hash_secret(token), grant.user_id, grant.client_id, grant.resource, " ".join(grant.scopes),
                 grant.family_id, grant.expires_at),
            )

    def redeem_refresh_token(
        self, token: str, *, now: float, check: Callable[[RefreshGrant], None]
    ) -> RefreshGrant | None:
        """Spend a token once; None means it is not worth anything. ``check`` may raise, which leaves it unspent.

        Presenting a spent token revokes every token descended from the same sign-in: one of the two holders stole it.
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
            self._conn.execute("DELETE FROM oauth_refresh_tokens WHERE family_id = ?", (grant.family_id,))
            return None
