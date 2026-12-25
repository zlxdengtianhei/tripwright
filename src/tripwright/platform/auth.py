"""Unified cross-channel identity, Account Linking, Merge-on-Auth,
and MCP OAuth 2.1 (2026-07-28) metadata & token guardrails."""
from __future__ import annotations

import base64
import hashlib
import hmac
import json
import re
import secrets
import sqlite3
import threading
import time
from collections.abc import Callable, Iterable, Sequence
from dataclasses import asdict, dataclass, replace
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Literal, Protocol
from urllib.parse import urlparse

from starlette.requests import Request
from starlette.responses import JSONResponse
from starlette.routing import Route

from tripwright.platform.oauth_grants import Connection, OAuthGrantStore, RefreshGrant, RegisteredOAuthClient, hash_secret

Provider = Literal["oauth_mcp", "telegram", "wechat", "wechat_open", "email", "anonymous", "github", "google", "dev_local"]
SUPPORTED_PROVIDERS: frozenset[str] = frozenset({
    "oauth_mcp", "telegram", "wechat", "wechat_open", "email", "anonymous", "github", "google", "dev_local",
})

# Unambiguous uppercase alphabet for human-typed cross-channel linking codes (omits 0/O/1/I).
_LINK_ALPHABET = "ABCDEFGHJKLMNPQRSTUVWXYZ23456789"
_PKCE_VERIFIER_RE = re.compile(r"^[A-Za-z0-9._~-]{43,128}$")
_DEFAULT_READ_SCOPES = ("trip:read",)
_DEFAULT_SCOPES: tuple[str, ...] = ("trip:read", "trip:write")


def _utc_now(now_ts: float | None = None) -> str:
    ts = time.time() if now_ts is None else now_ts
    return datetime.fromtimestamp(ts, tz=timezone.utc).isoformat(timespec="seconds")


def _b64url_encode(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode("ascii")


def _b64url_decode(segment: str) -> bytes:
    padding = "=" * (-len(segment) % 4)
    return base64.urlsafe_b64decode((segment + padding).encode("ascii"))


def _quote_header_value(value: str) -> str:
    return value.replace("\\", "\\\\").replace('"', '\\"')


class AuthError(ValueError):
    """Structured authentication/authorization failure with stable error code and HTTP status."""

    def __init__(self, message: str, *, code: str = "auth_error", status_code: int = 401):
        super().__init__(message)
        self.code = code
        self.status_code = status_code


@dataclass(frozen=True)
class User:
    user_id: str
    display_name: str
    created_at: str

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass(frozen=True)
class UserIdentity:
    provider: str
    external_id: str
    user_id: str
    verified_at: str

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass(frozen=True)
class LinkCodeRecord:
    code: str
    user_id: str
    created_at: float
    expires_at: float
    consumed_at: float | None = None
    consumed_by_provider: str | None = None
    consumed_by_external_id: str | None = None


@dataclass(frozen=True)
class MergeResult:
    source_user_id: str
    target_user_id: str
    merged: bool
    already_merged: bool
    migrated_identities: int
    migrated_resources: int

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass(frozen=True)
class TokenClaims:
    user_id: str
    issuer: str
    resource: str
    scopes: tuple[str, ...]
    provider: str
    issued_at: int
    expires_at: int
    jti: str
    client_id: str = ""  # the AI app holding the token; empty for our own sign-in
    connection: str = ""  # the approval it came from; empty in tokens issued before this was recorded


@dataclass(frozen=True)
class ConnectedApp:
    """An AI app that can use a person's trips now."""

    client_id: str
    name: str  # what the app calls itself
    proven_host: str  # the site that published its description, or empty
    return_hosts: tuple[str, ...]  # where approvals were sent
    connected_at: float


@dataclass(frozen=True)
class OAuthConfig:
    """Configuration for MCP OAuth 2.1 (2026-07-28) protected resource & AS discovery."""

    issuer: str = "https://cloud.tripwright.app"
    resource_url: str = "https://cloud.tripwright.app/mcp"
    authorization_servers: tuple[str, ...] | None = None
    scopes_supported: tuple[str, ...] = _DEFAULT_SCOPES
    resource_name: str = "TripWright Cloud MCP"
    include_dcr_fallback: bool = True
    # The only accounts that may connect an AI app, as "provider:external id"; None: every account may.
    app_accounts: frozenset[str] | None = None

    @property
    def normalized_issuer(self) -> str:
        return normalize_resource_uri(self.issuer)

    @property
    def normalized_resource(self) -> str:
        return normalize_resource_uri(self.resource_url)

    @property
    def resolved_authorization_servers(self) -> tuple[str, ...]:
        if self.authorization_servers:
            return tuple(normalize_resource_uri(s) for s in self.authorization_servers)
        return (self.normalized_issuer,)

    @property
    def resource_metadata_url(self) -> str:
        return build_resource_metadata_url(self.normalized_resource)


class IdentityStore(Protocol):
    """Persistence contract for cross-channel users, identities, link codes, and merge tombstones."""

    def get_user(self, user_id: str) -> User | None: ...
    def save_user(self, user: User) -> None: ...
    def count_users(self) -> int: ...
    def get_identity(self, provider: str, external_id: str) -> UserIdentity | None: ...
    def list_identities(self, user_id: str) -> list[UserIdentity]: ...
    def list_all_identities(self) -> list[UserIdentity]: ...
    def save_identity(self, identity: UserIdentity) -> None: ...
    def reassign_identities(self, from_user_id: str, to_user_id: str) -> int: ...
    def save_link_code(self, record: LinkCodeRecord) -> None: ...
    def get_link_code(self, code: str) -> LinkCodeRecord | None: ...
    def consume_link_code(self, code: str, *, now_ts: float, provider: str, external_id: str) -> LinkCodeRecord: ...
    def get_merged_target(self, source_user_id: str) -> str | None: ...

    def list_merged_sources(self, target_user_id: str) -> list[str]: ...
    def record_merge(self, source_user_id: str, target_user_id: str, merged_at: str) -> bool: ...

    def erase_users(self, user_ids: Sequence[str]) -> None: ...
    def list_erased(self) -> list[str]: ...
    def forget_erased(self, user_ids: Sequence[str]) -> None: ...


class MemoryIdentityStore:
    """Thread-safe in-memory IdentityStore for tests and lightweight single-process runs."""

    def __init__(self) -> None:
        self._lock = threading.RLock()
        self._users: dict[str, User] = {}
        self._identities: dict[tuple[str, str], UserIdentity] = {}
        self._link_codes: dict[str, LinkCodeRecord] = {}
        self._merges: dict[str, str] = {}
        self._erased: set[str] = set()

    def get_user(self, user_id: str) -> User | None:
        with self._lock:
            return self._users.get(user_id)

    def save_user(self, user: User) -> None:
        with self._lock:
            self._users[user.user_id] = user

    def count_users(self) -> int:
        with self._lock:
            return len(self._users)

    def get_identity(self, provider: str, external_id: str) -> UserIdentity | None:
        with self._lock:
            return self._identities.get((provider, external_id))

    def list_identities(self, user_id: str) -> list[UserIdentity]:
        with self._lock:
            return [ident for ident in self._identities.values() if ident.user_id == user_id]

    def list_all_identities(self) -> list[UserIdentity]:
        with self._lock:
            return list(self._identities.values())

    def save_identity(self, identity: UserIdentity) -> None:
        with self._lock:
            self._identities[(identity.provider, identity.external_id)] = identity

    def reassign_identities(self, from_user_id: str, to_user_id: str) -> int:
        with self._lock:
            moved = 0
            for key, ident in list(self._identities.items()):
                if ident.user_id == from_user_id:
                    self._identities[key] = UserIdentity(
                        provider=ident.provider,
                        external_id=ident.external_id,
                        user_id=to_user_id,
                        verified_at=ident.verified_at,
                    )
                    moved += 1
            return moved

    def save_link_code(self, record: LinkCodeRecord) -> None:
        with self._lock:
            self._link_codes[record.code] = record

    def get_link_code(self, code: str) -> LinkCodeRecord | None:
        with self._lock:
            return self._link_codes.get(code)

    def consume_link_code(self, code: str, *, now_ts: float, provider: str, external_id: str) -> LinkCodeRecord:
        with self._lock:
            record = self._link_codes.get(code)
            if record is None:
                raise AuthError("Unknown link code", code="invalid_link_code", status_code=404)
            if record.consumed_at is not None:
                raise AuthError("Link code has already been used", code="link_code_consumed", status_code=409)
            if now_ts > record.expires_at:
                raise AuthError("Link code has expired", code="expired_link_code", status_code=410)
            consumed = LinkCodeRecord(
                code=record.code,
                user_id=record.user_id,
                created_at=record.created_at,
                expires_at=record.expires_at,
                consumed_at=now_ts,
                consumed_by_provider=provider,
                consumed_by_external_id=external_id,
            )
            self._link_codes[code] = consumed
            return consumed

    def get_merged_target(self, source_user_id: str) -> str | None:
        with self._lock:
            return self._merges.get(source_user_id)

    def list_merged_sources(self, target_user_id: str) -> list[str]:
        with self._lock:
            return [source for source, target in self._merges.items() if target == target_user_id]

    def record_merge(self, source_user_id: str, target_user_id: str, merged_at: str) -> bool:
        del merged_at
        with self._lock:
            existing = self._merges.get(source_user_id)
            if existing is not None:
                if existing == target_user_id:
                    return False
                raise AuthError(
                    "User was already merged into a different account",
                    code="already_merged_elsewhere",
                    status_code=409,
                )
            self._merges[source_user_id] = target_user_id
            return True

    def erase_users(self, user_ids: Sequence[str]) -> None:
        with self._lock:
            gone = {key for key, identity in self._identities.items() if identity.user_id in user_ids}
            self._identities = {key: identity for key, identity in self._identities.items() if key not in gone}
            self._link_codes = {
                code: replace(record, consumed_by_provider=None, consumed_by_external_id=None)
                if (record.consumed_by_provider, record.consumed_by_external_id) in gone else record
                for code, record in self._link_codes.items() if record.user_id not in user_ids
            }
            self._merges = {source: target for source, target in self._merges.items() if not {source, target} & set(user_ids)}
            self._users = {user_id: user for user_id, user in self._users.items() if user_id not in user_ids}
            self._erased.update(user_ids)

    def list_erased(self) -> list[str]:
        with self._lock:
            return sorted(self._erased)

    def forget_erased(self, user_ids: Sequence[str]) -> None:
        with self._lock:
            self._erased.difference_update(user_ids)


class SQLiteIdentityStore:
    """SQLite-backed IdentityStore with atomic single-use link code consumption and merge tracking."""

    def __init__(self, db_path: str | Path = ":memory:") -> None:
        self._lock = threading.RLock()
        self._path = str(db_path)
        self._conn = sqlite3.connect(self._path, check_same_thread=False, isolation_level=None)
        self._conn.row_factory = sqlite3.Row
        if self._path != ":memory:":
            self._conn.execute("PRAGMA journal_mode=WAL")
            self._conn.execute("PRAGMA busy_timeout=5000")
        self._conn.execute("PRAGMA foreign_keys=ON")
        self._conn.execute("PRAGMA secure_delete=ON")
        self._init_schema()

    def _init_schema(self) -> None:
        with self._lock:
            self._conn.executescript(
                """
                CREATE TABLE IF NOT EXISTS auth_users (
                    user_id TEXT PRIMARY KEY,
                    display_name TEXT NOT NULL,
                    created_at TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS auth_user_identities (
                    provider TEXT NOT NULL,
                    external_id TEXT NOT NULL,
                    user_id TEXT NOT NULL,
                    verified_at TEXT NOT NULL,
                    PRIMARY KEY (provider, external_id),
                    FOREIGN KEY (user_id) REFERENCES auth_users(user_id)
                );
                CREATE INDEX IF NOT EXISTS idx_auth_user_identities_user_id ON auth_user_identities(user_id);
                CREATE TABLE IF NOT EXISTS auth_link_codes (
                    code TEXT PRIMARY KEY,
                    user_id TEXT NOT NULL,
                    created_at REAL NOT NULL,
                    expires_at REAL NOT NULL,
                    consumed_at REAL,
                    consumed_by_provider TEXT,
                    consumed_by_external_id TEXT,
                    FOREIGN KEY (user_id) REFERENCES auth_users(user_id)
                );
                CREATE TABLE IF NOT EXISTS auth_merged_users (
                    source_user_id TEXT PRIMARY KEY,
                    target_user_id TEXT NOT NULL,
                    merged_at TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS auth_erased_users (user_id TEXT PRIMARY KEY);
                -- Google gives no name. Earlier versions stored such an account as if "Google" were its name.
                UPDATE auth_users SET display_name = '' WHERE display_name = 'Google'
                    AND user_id IN (SELECT user_id FROM auth_user_identities WHERE provider = 'google');
                """
            )

    def close(self) -> None:
        with self._lock:
            self._conn.close()

    def get_user(self, user_id: str) -> User | None:
        with self._lock:
            row = self._conn.execute(
                "SELECT user_id, display_name, created_at FROM auth_users WHERE user_id = ?", (user_id,)
            ).fetchone()
            return User(row["user_id"], row["display_name"], row["created_at"]) if row else None

    def save_user(self, user: User) -> None:
        with self._lock:
            self._conn.execute(
                """
                INSERT INTO auth_users (user_id, display_name, created_at)
                VALUES (?, ?, ?)
                ON CONFLICT(user_id) DO UPDATE SET display_name = excluded.display_name
                """,
                (user.user_id, user.display_name, user.created_at),
            )

    def count_users(self) -> int:
        with self._lock:
            row = self._conn.execute("SELECT COUNT(*) AS n FROM auth_users").fetchone()
            return int(row["n"]) if row else 0

    def get_identity(self, provider: str, external_id: str) -> UserIdentity | None:
        with self._lock:
            row = self._conn.execute(
                "SELECT provider, external_id, user_id, verified_at FROM auth_user_identities WHERE provider = ? AND external_id = ?",
                (provider, external_id),
            ).fetchone()
            return UserIdentity(row["provider"], row["external_id"], row["user_id"], row["verified_at"]) if row else None

    def list_identities(self, user_id: str) -> list[UserIdentity]:
        with self._lock:
            rows = self._conn.execute(
                "SELECT provider, external_id, user_id, verified_at FROM auth_user_identities WHERE user_id = ? ORDER BY provider, external_id",
                (user_id,),
            ).fetchall()
            return [UserIdentity(r["provider"], r["external_id"], r["user_id"], r["verified_at"]) for r in rows]

    def list_all_identities(self) -> list[UserIdentity]:
        with self._lock:
            rows = self._conn.execute(
                "SELECT provider, external_id, user_id, verified_at FROM auth_user_identities ORDER BY provider, external_id"
            ).fetchall()
            return [UserIdentity(r["provider"], r["external_id"], r["user_id"], r["verified_at"]) for r in rows]

    def save_identity(self, identity: UserIdentity) -> None:
        with self._lock:
            self._conn.execute(
                """
                INSERT INTO auth_user_identities (provider, external_id, user_id, verified_at)
                VALUES (?, ?, ?, ?)
                ON CONFLICT(provider, external_id) DO UPDATE
                SET user_id = excluded.user_id, verified_at = excluded.verified_at
                """,
                (identity.provider, identity.external_id, identity.user_id, identity.verified_at),
            )

    def reassign_identities(self, from_user_id: str, to_user_id: str) -> int:
        with self._lock:
            cursor = self._conn.execute(
                "UPDATE auth_user_identities SET user_id = ? WHERE user_id = ?",
                (to_user_id, from_user_id),
            )
            return cursor.rowcount

    def save_link_code(self, record: LinkCodeRecord) -> None:
        with self._lock:
            self._conn.execute(
                """
                INSERT INTO auth_link_codes (code, user_id, created_at, expires_at, consumed_at, consumed_by_provider, consumed_by_external_id)
                VALUES (?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    record.code,
                    record.user_id,
                    record.created_at,
                    record.expires_at,
                    record.consumed_at,
                    record.consumed_by_provider,
                    record.consumed_by_external_id,
                ),
            )

    def get_link_code(self, code: str) -> LinkCodeRecord | None:
        with self._lock:
            row = self._conn.execute(
                """
                SELECT code, user_id, created_at, expires_at, consumed_at, consumed_by_provider, consumed_by_external_id
                FROM auth_link_codes WHERE code = ?
                """,
                (code,),
            ).fetchone()
            if not row:
                return None
            return LinkCodeRecord(
                code=row["code"],
                user_id=row["user_id"],
                created_at=float(row["created_at"]),
                expires_at=float(row["expires_at"]),
                consumed_at=float(row["consumed_at"]) if row["consumed_at"] is not None else None,
                consumed_by_provider=row["consumed_by_provider"],
                consumed_by_external_id=row["consumed_by_external_id"],
            )

    def consume_link_code(self, code: str, *, now_ts: float, provider: str, external_id: str) -> LinkCodeRecord:
        with self._lock:
            self._conn.execute("BEGIN IMMEDIATE")
            try:
                record = self.get_link_code(code)
                if record is None:
                    raise AuthError("Unknown link code", code="invalid_link_code", status_code=404)
                if record.consumed_at is not None:
                    raise AuthError("Link code has already been used", code="link_code_consumed", status_code=409)
                if now_ts > record.expires_at:
                    raise AuthError("Link code has expired", code="expired_link_code", status_code=410)
                cursor = self._conn.execute(
                    """
                    UPDATE auth_link_codes
                    SET consumed_at = ?, consumed_by_provider = ?, consumed_by_external_id = ?
                    WHERE code = ? AND consumed_at IS NULL
                    """,
                    (now_ts, provider, external_id, code),
                )
                if cursor.rowcount != 1:
                    raise AuthError("Link code has already been used", code="link_code_consumed", status_code=409)
                self._conn.execute("COMMIT")
            except Exception:
                if self._conn.in_transaction:
                    self._conn.execute("ROLLBACK")
                raise
            return LinkCodeRecord(
                code=record.code,
                user_id=record.user_id,
                created_at=record.created_at,
                expires_at=record.expires_at,
                consumed_at=now_ts,
                consumed_by_provider=provider,
                consumed_by_external_id=external_id,
            )

    def get_merged_target(self, source_user_id: str) -> str | None:
        with self._lock:
            row = self._conn.execute(
                "SELECT target_user_id FROM auth_merged_users WHERE source_user_id = ?",
                (source_user_id,),
            ).fetchone()
            return str(row["target_user_id"]) if row else None

    def list_merged_sources(self, target_user_id: str) -> list[str]:
        with self._lock:
            rows = self._conn.execute(
                "SELECT source_user_id FROM auth_merged_users WHERE target_user_id = ?", (target_user_id,)).fetchall()
            return [str(row["source_user_id"]) for row in rows]

    def record_merge(self, source_user_id: str, target_user_id: str, merged_at: str) -> bool:
        with self._lock:
            self._conn.execute("BEGIN IMMEDIATE")
            try:
                existing = self.get_merged_target(source_user_id)
                if existing is not None:
                    self._conn.execute("ROLLBACK")
                    if existing == target_user_id:
                        return False
                    raise AuthError(
                        "User was already merged into a different account",
                        code="already_merged_elsewhere",
                        status_code=409,
                    )
                self._conn.execute(
                    "INSERT INTO auth_merged_users (source_user_id, target_user_id, merged_at) VALUES (?, ?, ?)",
                    (source_user_id, target_user_id, merged_at),
                )
                self._conn.execute("COMMIT")
                return True
            except AuthError:
                raise
            except Exception:
                if self._conn.in_transaction:
                    self._conn.execute("ROLLBACK")
                raise

    def erase_users(self, user_ids: Sequence[str]) -> None:
        """Remove a person's accounts and every way to sign in to them, and write down whose data elsewhere has to follow,
        all or nothing. ``forget_erased`` takes that note away once it has."""
        ids, marks = tuple(user_ids), ", ".join("?" * len(user_ids))
        with self._lock:
            self._conn.execute("BEGIN IMMEDIATE")
            try:
                self._conn.executemany("INSERT OR IGNORE INTO auth_erased_users VALUES (?)", [(user_id,) for user_id in ids])
                # Someone else's code this person typed in stays used, but no longer says by whom.
                self._conn.execute(
                    "UPDATE auth_link_codes SET consumed_by_provider = NULL, consumed_by_external_id = NULL WHERE EXISTS "
                    "(SELECT 1 FROM auth_user_identities i WHERE i.provider = consumed_by_provider "
                    f"AND i.external_id = consumed_by_external_id AND i.user_id IN ({marks}))", ids)
                self._conn.execute(f"DELETE FROM auth_link_codes WHERE user_id IN ({marks})", ids)
                self._conn.execute(f"DELETE FROM auth_user_identities WHERE user_id IN ({marks})", ids)
                self._conn.execute(f"DELETE FROM auth_merged_users WHERE source_user_id IN ({marks}) OR target_user_id IN ({marks})", ids * 2)
                self._conn.execute(f"DELETE FROM auth_users WHERE user_id IN ({marks})", ids)
                self._conn.execute("COMMIT")
            except BaseException:
                if self._conn.in_transaction:
                    self._conn.execute("ROLLBACK")
                raise

    def list_erased(self) -> list[str]:
        with self._lock:
            return [str(row["user_id"]) for row in self._conn.execute("SELECT user_id FROM auth_erased_users ORDER BY user_id")]

    def forget_erased(self, user_ids: Sequence[str]) -> None:
        with self._lock:
            self._conn.executemany("DELETE FROM auth_erased_users WHERE user_id = ?", [(user_id,) for user_id in user_ids])
            self._conn.execute("PRAGMA wal_checkpoint(TRUNCATE)")


# --- MCP OAuth 2.1 (2026-07-28) 5-pitfall guardrails -------------------------------------


def normalize_resource_uri(uri: str) -> str:
    """Canonicalize an RFC 8707 resource / issuer URI; reject fragments, queries, or non-HTTP(S) schemes."""
    if not isinstance(uri, str) or not uri.strip():
        raise AuthError("Resource URI is required", code="invalid_resource", status_code=400)
    parsed = urlparse(uri.strip())
    if parsed.scheme.lower() not in ("http", "https") or not parsed.netloc:
        raise AuthError("Resource URI must use http or https with a host", code="invalid_resource", status_code=400)
    if parsed.fragment or parsed.query:
        raise AuthError("Resource URI must not contain a query or fragment", code="invalid_resource", status_code=400)
    path = parsed.path.rstrip("/")
    return f"{parsed.scheme.lower()}://{parsed.netloc.lower()}{path}"


def validate_resource_indicator(
    requested_resource: str | None,
    expected_resource: str,
    *,
    status_code: int = 401,
) -> str:
    """Enforce RFC 8707 / MCP 2026-07-28 resource binding to prevent cross-service token replay."""
    if not requested_resource:
        raise AuthError("Missing required OAuth resource parameter", code="missing_resource", status_code=status_code)
    normalized_requested = normalize_resource_uri(requested_resource)
    normalized_expected = normalize_resource_uri(expected_resource)
    if not hmac.compare_digest(normalized_requested, normalized_expected):
        raise AuthError(
            "OAuth resource indicator does not match this protected resource",
            code="resource_mismatch",
            status_code=status_code,
        )
    return normalized_requested


def compute_pkce_s256(code_verifier: str) -> str:
    """Compute RFC 7636 S256 code_challenge from a validated code_verifier."""
    if not isinstance(code_verifier, str) or not _PKCE_VERIFIER_RE.match(code_verifier):
        raise AuthError("PKCE code_verifier violates RFC 7636 format/length", code="invalid_pkce", status_code=400)
    return _b64url_encode(hashlib.sha256(code_verifier.encode("ascii")).digest())


def verify_pkce_s256(code_verifier: str, code_challenge: str, *, method: str = "S256") -> None:
    """Enforce mandatory PKCE S256 verification; rejects plain or mismatched verifiers."""
    if method != "S256":
        raise AuthError("Only PKCE S256 is permitted", code="invalid_pkce_method", status_code=400)
    if not isinstance(code_challenge, str) or not code_challenge.strip():
        raise AuthError("Missing PKCE code_challenge", code="invalid_pkce", status_code=400)
    expected = compute_pkce_s256(code_verifier)
    if not hmac.compare_digest(expected, code_challenge.strip()):
        raise AuthError("PKCE S256 code_verifier mismatch", code="invalid_pkce", status_code=400)


def build_resource_metadata_url(resource_url: str) -> str:
    """Build RFC 9728 Section 3.1 protected resource metadata URL for a resource URI."""
    canonical = normalize_resource_uri(resource_url)
    parsed = urlparse(canonical)
    resource_path = parsed.path if parsed.path and parsed.path != "/" else ""
    return f"{parsed.scheme}://{parsed.netloc}/.well-known/oauth-protected-resource{resource_path}"


def build_protected_resource_metadata(
    resource_url: str,
    authorization_servers: Sequence[str],
    *,
    scopes_supported: Sequence[str] = _DEFAULT_SCOPES,
    resource_name: str = "TripWright Cloud MCP",
) -> dict[str, Any]:
    """Build RFC 9728 Protected Resource Metadata payload."""
    if not authorization_servers:
        raise ValueError("authorization_servers must not be empty")
    return {
        "resource": normalize_resource_uri(resource_url),
        "authorization_servers": [normalize_resource_uri(server) for server in authorization_servers],
        "scopes_supported": list(scopes_supported),
        "bearer_methods_supported": ["header"],
        "resource_name": resource_name,
    }


def build_authorization_server_metadata(
    issuer: str,
    *,
    scopes_supported: Sequence[str] = _DEFAULT_SCOPES,
    include_dcr_fallback: bool = True,
) -> dict[str, Any]:
    """Build RFC 8414 + MCP 2026-07-28 Authorization Server Metadata payload."""
    base = normalize_resource_uri(issuer)
    metadata: dict[str, Any] = {
        "issuer": base,
        "authorization_endpoint": f"{base}/oauth/authorize",
        "token_endpoint": f"{base}/oauth/token",
        "revocation_endpoint": f"{base}/oauth/revoke",
        "revocation_endpoint_auth_methods_supported": ["none", "client_secret_post"],
        "response_types_supported": ["code"],
        "grant_types_supported": ["authorization_code", "refresh_token"],
        "token_endpoint_auth_methods_supported": ["none", "client_secret_post"],
        "code_challenge_methods_supported": ["S256"],
        "client_id_metadata_document_supported": True,
        "authorization_response_iss_parameter_supported": True,
        "scopes_supported": list(scopes_supported),
    }
    if include_dcr_fallback:
        metadata["registration_endpoint"] = f"{base}/oauth/register"
    return metadata


def build_www_authenticate_header(
    resource_metadata_url: str,
    *,
    scope: str | None = None,
    error: str | None = None,
    error_description: str | None = None,
) -> str:
    """Format RFC 9728 / MCP WWW-Authenticate Bearer challenge pointing clients at resource_metadata."""
    parts = [f'resource_metadata="{_quote_header_value(resource_metadata_url)}"']
    if scope:
        parts.append(f'scope="{_quote_header_value(scope)}"')
    if error:
        parts.append(f'error="{_quote_header_value(error)}"')
    if error_description:
        parts.append(f'error_description="{_quote_header_value(error_description)}"')
    return "Bearer " + ", ".join(parts)


def unauthorized_response(
    resource_metadata_url: str,
    *,
    detail: str = "Authentication required",
    code: str = "unauthorized",
    scope: str = "trip:read trip:write",
    error: str | None = "invalid_token",
    status_code: int = 401,
) -> JSONResponse:
    """Return a refusal carrying the MCP WWW-Authenticate Bearer challenge that starts sign-in or scope step-up."""
    header = build_www_authenticate_header(
        resource_metadata_url,
        scope=scope,
        error=error,
        error_description=detail,
    )
    return JSONResponse(
        {"error": code, "detail": detail},
        status_code=status_code,
        headers={"WWW-Authenticate": header, "Cache-Control": "no-store"},
    )


def build_oauth_metadata_routes(oauth_config: OAuthConfig) -> list[Route]:
    """Create Starlette routes for RFC 9728 and RFC 8414 well-known discovery endpoints."""
    protected_payload = build_protected_resource_metadata(
        oauth_config.normalized_resource,
        oauth_config.resolved_authorization_servers,
        scopes_supported=oauth_config.scopes_supported,
        resource_name=oauth_config.resource_name,
    )
    as_payload = build_authorization_server_metadata(
        oauth_config.normalized_issuer,
        scopes_supported=oauth_config.scopes_supported,
        include_dcr_fallback=oauth_config.include_dcr_fallback,
    )

    async def protected_resource_metadata(_request: Request) -> JSONResponse:
        return JSONResponse(protected_payload, headers={"Cache-Control": "public, max-age=300"})

    async def authorization_server_metadata(_request: Request) -> JSONResponse:
        return JSONResponse(as_payload, headers={"Cache-Control": "public, max-age=300"})

    parsed_resource = urlparse(oauth_config.normalized_resource)
    resource_path = parsed_resource.path if parsed_resource.path and parsed_resource.path != "/" else ""
    protected_paths = ["/.well-known/oauth-protected-resource"]
    if resource_path:
        path_variant = f"/.well-known/oauth-protected-resource{resource_path}"
        if path_variant not in protected_paths:
            protected_paths.append(path_variant)

    routes = [Route(path, protected_resource_metadata, methods=["GET"]) for path in protected_paths]
    routes.append(Route("/.well-known/oauth-authorization-server", authorization_server_metadata, methods=["GET"]))
    return routes


# --- Unified Account Service -------------------------------------------------------------


def validate_redirect_uri(redirect_uri: str) -> str:
    # Python and browsers disagree on backslashes and user info, which would let the page name the wrong host.
    try:
        parsed = urlparse(redirect_uri)
        parsed.port
    except ValueError:
        parsed = None
    if parsed is None or "@" in parsed.netloc or not re.fullmatch(r"[!-\[\]-~]+", redirect_uri):
        raise AuthError("OAuth redirect_uri is malformed", code="invalid_redirect_uri", status_code=400)
    if parsed.fragment:
        raise AuthError("OAuth redirect_uri must not contain a fragment", code="invalid_redirect_uri", status_code=400)
    scheme = parsed.scheme.lower()
    host = (parsed.hostname or "").lower()
    if scheme == "https" and host:
        return redirect_uri
    if scheme == "http" and host in ("127.0.0.1", "localhost", "::1"):
        return redirect_uri
    raise AuthError("OAuth redirect_uri must use https or loopback http", code="invalid_redirect_uri", status_code=400)


def clean_client_name(name: str) -> str:
    return "".join(ch for ch in name if ch.isprintable()).strip()[:120]


@dataclass
class _PendingAuthCode:
    code: str
    user_id: str
    client_id: str
    redirect_uri: str
    code_challenge: str
    code_challenge_method: str
    resource: str
    scopes: tuple[str, ...]
    expires_at: float
    app_name: str
    consumed: bool = False


class UnifiedAuthService:
    """Cross-channel unified account engine with HMAC JWT tokens, PKCE S256, linking codes, and Merge-on-Auth."""

    def __init__(
        self,
        store: IdentityStore | None = None,
        *,
        oauth_config: OAuthConfig | None = None,
        token_secret: str | None = None,
        token_ttl_s: int = 3600,
        link_code_ttl_s: int = 600,
        merge_hooks: Sequence[Callable[[str, str], int]] = (),
        clock: Callable[[], float] | None = None,
        grants: OAuthGrantStore | None = None,
    ) -> None:
        self.store: IdentityStore = store if store is not None else MemoryIdentityStore()
        self._grants = grants if grants is not None else OAuthGrantStore()
        self._oauth_config = oauth_config or OAuthConfig()
        self._secret = (token_secret or secrets.token_urlsafe(32)).encode("utf-8")
        self.token_ttl_s = token_ttl_s
        self.link_code_ttl_s = link_code_ttl_s
        self._merge_hooks: list[Callable[[str, str], int]] = list(merge_hooks)
        self._merge_lock = threading.RLock()
        self._clock = clock or time.time
        self._auth_codes_lock = threading.RLock()
        self._auth_codes: dict[str, _PendingAuthCode] = {}
        self.refresh_token_ttl_s = 30 * 86400

    @property
    def oauth_config(self) -> OAuthConfig:
        return self._oauth_config

    def now(self) -> float:
        return float(self._clock())

    def derive_key(self, purpose: str) -> bytes:
        """A separate signing key per purpose, so a signature made for one can never be used for another."""
        return hmac.digest(self._secret, f"tripwright/{purpose}".encode(), "sha256")

    def register_merge_hook(self, hook: Callable[[str, str], int]) -> None:
        """Register a resource-ownership migration callback invoked during Merge-on-Auth."""
        self._merge_hooks.append(hook)

    def _resolve_canonical_user_id(self, user_id: str) -> str:
        current = user_id
        seen: set[str] = set()
        while current not in seen:
            seen.add(current)
            target = self.store.get_merged_target(current)
            if target is None:
                return current
            current = target
        return current

    def _every_user_id(self, user_id: str) -> list[str]:
        """This person's id and those of the accounts joined into it. What an app was given keeps the id of that day."""
        found = [self._resolve_canonical_user_id(user_id)]
        for known in found:
            found += [source for source in self.store.list_merged_sources(known) if source not in found]
        return found

    def get_user(self, user_id: str) -> User | None:
        canonical_id = self._resolve_canonical_user_id(user_id)
        return self.store.get_user(canonical_id)

    def list_identities(self, user_id: str) -> list[UserIdentity]:
        canonical_id = self._resolve_canonical_user_id(user_id)
        return self.store.list_identities(canonical_id)

    def all_identities(self) -> list[UserIdentity]:
        """Every sign-in that an account still has, for cleanup that looks at who is still there."""
        return self.store.list_all_identities()

    def may_connect_apps(self, user_id: str) -> bool:
        """Read at every call, so taking an account off the list ends what its apps can do."""
        invited = self.oauth_config.app_accounts
        return invited is None or any(f"{one.provider}:{one.external_id}" in invited for one in self.list_identities(user_id))

    def authenticate_identity(self, provider: str, external_id: str, *, display_name: str = "") -> User:
        """Resolve an existing (provider, external_id) to its canonical User or provision a new one."""
        if provider not in SUPPORTED_PROVIDERS:
            raise AuthError(f"Unsupported identity provider: {provider}", code="unsupported_provider", status_code=400)
        ext = external_id.strip()
        if not ext:
            raise AuthError("external_id must not be empty", code="invalid_identity", status_code=400)

        existing = self.store.get_identity(provider, ext)
        if existing is not None:
            canonical_id = self._resolve_canonical_user_id(existing.user_id)
            user = self.store.get_user(canonical_id)
            if user is not None:
                if provider == "google" and {one.provider for one in self.list_identities(canonical_id)} == {"google"}:
                    user = replace(user, display_name=display_name)  # earlier versions kept the person's name or address
                    self.store.save_user(user)
                return user

        now = _utc_now(self._clock())
        prefix = "anon" if provider == "anonymous" else "usr"
        user_id = f"{prefix}_{secrets.token_hex(8)}"
        name = display_name.strip() or ("Guest" if provider == "anonymous" else "")
        user = User(user_id=user_id, display_name=name, created_at=now)
        self.store.save_user(user)
        self.store.save_identity(UserIdentity(provider=provider, external_id=ext, user_id=user_id, verified_at=now))
        return user

    def shown_name(self, user: User) -> str:
        """What the site calls this account: its name, else its email address up to the @. Empty when it has neither."""
        addresses = [one.external_id for one in self.list_identities(user.user_id) if one.provider == "email"]
        return user.display_name or (addresses[0].partition("@")[0] if addresses else "")

    def link_identity(self, user_id: str, provider: str, external_id: str, *, is_unused: Callable[[str], bool] | None = None) -> None:
        """Let another sign-in open this account. One that already opens a different account is refused, unless ``is_unused`` says
        that this other account holds nothing: then it becomes part of this one."""
        existing = self.store.get_identity(provider, external_id)
        other = self._resolve_canonical_user_id(existing.user_id) if existing else user_id
        if other != user_id:
            if is_unused is None or not is_unused(other):
                raise AuthError("Identity is already linked to a different user", code="identity_conflict", status_code=409)
            self._merge_users(other, user_id, allow_non_anonymous=True)
            return
        self.store.save_identity(UserIdentity(
            provider=provider, external_id=external_id, user_id=user_id, verified_at=_utc_now(self._clock()),
        ))

    def create_anonymous_user(self, external_id: str | None = None, *, display_name: str = "Guest") -> User:
        ext = external_id or secrets.token_hex(12)
        return self.authenticate_identity("anonymous", ext, display_name=display_name)

    def derive_scopes(
        self,
        parent_scopes: Sequence[str],
        requested_scopes: Sequence[str] | None = None,
    ) -> tuple[str, ...]:
        """Single choke point enforcing privilege attenuation: derived scopes never exceed parent_scopes or scopes_supported."""
        supported = self._oauth_config.scopes_supported
        parent_set = set(parent_scopes)
        if requested_scopes is None or not tuple(requested_scopes):
            derived = tuple(s for s in supported if s in parent_set)
            if not derived:
                raise AuthError("Caller token holds no valid scopes", code="insufficient_scope", status_code=403)
            return derived
        clean_req = tuple(dict.fromkeys(str(s).strip() for s in requested_scopes if str(s).strip()))
        unsupported = [s for s in clean_req if s not in supported]
        if unsupported:
            raise AuthError(
                f"Unsupported scope(s): {', '.join(unsupported)}",
                code="invalid_scope",
                status_code=400,
            )
        missing = [s for s in clean_req if s not in parent_set]
        if missing:
            raise AuthError(
                f"Caller token lacks requested scope(s): {', '.join(missing)}",
                code="insufficient_scope",
                status_code=403,
            )
        return clean_req

    def intersect_scopes(self, *scope_sets: Sequence[str]) -> tuple[str, ...]:
        """Return the strict intersection of all provided scope collections bounded by scopes_supported."""
        supported = self._oauth_config.scopes_supported
        allowed = set(supported)
        for scopes in scope_sets:
            allowed &= set(scopes)
        return tuple(s for s in supported if s in allowed)

    def issue_link_code(self, user_id: str) -> LinkCodeRecord:
        """A code this person types into their other account to join the two. It works once, for ten minutes."""
        owner = self.get_user(user_id)
        if owner is None:
            raise AuthError("Unknown user", code="user_not_found", status_code=404)
        now = self._clock()
        for _ in range(16):
            code = "".join(secrets.choice(_LINK_ALPHABET) for _ in range(8))
            if self.store.get_link_code(code) is None:
                record = LinkCodeRecord(code=code, user_id=owner.user_id, created_at=now, expires_at=now + self.link_code_ttl_s)
                self.store.save_link_code(record)
                return record
        raise RuntimeError("Failed to allocate unique link code")

    def read_link_code(self, code: str) -> LinkCodeRecord:
        """What is known about a typed code, claimed or not, while it is still valid."""
        record = self.store.get_link_code(re.sub(r"[\s-]+", "", code or "").upper())
        if record is None:
            raise AuthError("Unknown link code", code="invalid_link_code", status_code=404)
        if self._clock() > record.expires_at:
            raise AuthError("Link code has expired", code="expired_link_code", status_code=410)
        return record

    def link_code_owner(self, code: str, *, asked_by: str) -> User:
        """Whose account a code would join. The person must be signed in to a different one."""
        owner = self.get_user(self.read_link_code(code).user_id)
        asker = self.get_user(asked_by)
        if owner is None or asker is None:
            raise AuthError("Unknown user", code="user_not_found", status_code=404)
        if owner.user_id == asker.user_id:
            raise AuthError("This code is from the same account", code="link_same_account", status_code=409)
        return owner

    def claim_link_code(self, code: str, *, user_id: str, provider: str) -> User:
        """Say that the code's account is also mine, from the sign-in ``provider``. Its owner still has to agree.

        A code can be overheard or asked for by a stranger, so typing one joins nothing.
        """
        owner = self.link_code_owner(code, asked_by=user_id)
        mine = next((identity for identity in self.list_identities(user_id) if identity.provider == provider), None)
        if mine is None:
            raise AuthError("The caller does not hold this sign-in", code="identity_proof_required", status_code=401)
        record = self.read_link_code(code)
        self.store.consume_link_code(record.code, now_ts=self._clock(), provider=mine.provider, external_id=mine.external_id)
        return owner

    def link_claimant(self, record: LinkCodeRecord) -> tuple[str, User] | None:
        """The sign-in and the person that claimed a code, or None while nobody has."""
        identity = self.store.get_identity(record.consumed_by_provider or "", record.consumed_by_external_id or "")
        user = self.get_user(identity.user_id) if identity else None
        return (identity.provider, user) if identity and user else None

    def confirm_link(self, code: str, *, user_id: str) -> MergeResult:
        """The code's owner agrees: the account that claimed the code becomes part of the owner's."""
        record, owner = self.read_link_code(code), self.get_user(user_id)
        if owner is None or self._resolve_canonical_user_id(record.user_id) != owner.user_id:
            raise AuthError("Unknown link code", code="invalid_link_code", status_code=404)
        claimed = self.link_claimant(record)
        if claimed is None:
            raise AuthError("Nobody has entered this code yet", code="link_not_claimed", status_code=409)
        return self._merge_users(claimed[1].user_id, owner.user_id, allow_non_anonymous=True)

    def create_anonymous_session(self, *, display_name: str = "Guest") -> dict[str, Any]:
        """Always provision a fresh principal. A caller-supplied ID cannot recover a guest session."""
        user = self.create_anonymous_user(display_name=display_name)
        return {
            "user": user.to_dict(),
            "anon_user_id": user.user_id,
            "access_token": self.issue_access_token(
                user.user_id, provider="anonymous", scopes=self.intersect_scopes(_DEFAULT_SCOPES),
            ),
            "anon_session_token": self.issue_anonymous_proof(user.user_id),
        }

    def _anonymous_signature(self, anon_user_id: str, exp: int) -> str:
        claims = {"purpose": "anon_merge_proof", "anon_user_id": anon_user_id, "exp": exp}
        return _b64url_encode(hmac.digest(self._secret, json.dumps(claims).encode(), "sha256"))

    def issue_anonymous_proof(self, anon_user_id: str, *, ttl_s: int | None = None) -> str:
        """For trusted session creation only. Never sign a guest ID supplied by a client."""
        exp = int(self.now()) + (self.token_ttl_s if ttl_s is None else ttl_s)
        return f"{exp}.{self._anonymous_signature(anon_user_id, exp)}"

    def verify_anonymous_proof(self, token: str | None, expected_anon_user_id: str) -> bool:
        match = re.fullmatch(r"([1-9][0-9]{0,18})\.([A-Za-z0-9_-]{43})", token) if isinstance(token, str) else None
        if match:
            exp = int(match[1])
            if self.now() < exp and hmac.compare_digest(match[2], self._anonymous_signature(expected_anon_user_id, exp)):
                return True
        raise AuthError("Invalid or expired guest session", code="invalid_anonymous_proof", status_code=403)

    def merge_anonymous(
        self, anon_user_id: str, target_user_id: str, *, anon_session_token: str | None = None, require_proof: bool = False
    ) -> MergeResult:
        """Check guest ownership before any migration, including idempotent retries."""
        if require_proof or anon_session_token is not None:
            self.verify_anonymous_proof(anon_session_token, anon_user_id)
        return self._merge_users(anon_user_id, target_user_id, allow_non_anonymous=False)

    merge_anonymous_user = merge_anonymous

    def _merge_users(self, source_user_id: str, target_user_id: str, *, allow_non_anonymous: bool) -> MergeResult:
        with self._merge_lock:
            return self._merge_two(source_user_id, target_user_id, allow_non_anonymous=allow_non_anonymous)

    def _merge_two(self, source_user_id: str, target_user_id: str, *, allow_non_anonymous: bool) -> MergeResult:
        canonical_target = self._resolve_canonical_user_id(target_user_id)
        if self.store.get_user(canonical_target) is None:
            raise AuthError("Target user not found", code="user_not_found", status_code=404)
        if source_user_id == canonical_target:
            return MergeResult(
                source_user_id=source_user_id,
                target_user_id=canonical_target,
                merged=False,
                already_merged=True,
                migrated_identities=0,
                migrated_resources=0,
            )

        existing_target = self.store.get_merged_target(source_user_id)
        if existing_target is not None:
            if self._resolve_canonical_user_id(existing_target) == canonical_target:
                return MergeResult(
                    source_user_id=source_user_id,
                    target_user_id=canonical_target,
                    merged=False,
                    already_merged=True,
                    migrated_identities=0,
                    migrated_resources=0,
                )
            raise AuthError(
                "Source user was already merged into a different account",
                code="already_merged_elsewhere",
                status_code=409,
            )

        if self.store.get_user(source_user_id) is None:
            raise AuthError("Source user not found", code="user_not_found", status_code=404)

        if not allow_non_anonymous:
            source_identities = self.store.list_identities(source_user_id)
            # The id says how the account began, not what it is now: a real account may have been joined into a guest's.
            if not source_identities or any(ident.provider != "anonymous" for ident in source_identities):
                raise AuthError(
                    "merge_anonymous only accepts anonymous source accounts",
                    code="source_not_anonymous",
                    status_code=400,
                )

        # What the account owns moves before the merge is on record: if that fails, the same merge can be done again.
        migrated_resources = sum(int(hook(source_user_id, canonical_target) or 0) for hook in self._merge_hooks)
        recorded = self.store.record_merge(source_user_id, canonical_target, _utc_now(self._clock()))
        if not recorded:
            return MergeResult(
                source_user_id=source_user_id,
                target_user_id=canonical_target,
                merged=False,
                already_merged=True,
                migrated_identities=0,
                migrated_resources=0,
            )

        migrated_identities = self.store.reassign_identities(source_user_id, canonical_target)
        return MergeResult(
            source_user_id=source_user_id,
            target_user_id=canonical_target,
            merged=True,
            already_merged=False,
            migrated_identities=migrated_identities,
            migrated_resources=migrated_resources,
        )

    def register_client(
        self,
        *,
        client_name: str = "MCP Client",
        redirect_uris: Sequence[str] = (),
        grant_types: Sequence[str] = ("authorization_code", "refresh_token"),
        response_types: Sequence[str] = ("code",),
        token_endpoint_auth_method: str = "none",
    ) -> tuple[RegisteredOAuthClient, str | None]:
        """RFC 7591 Dynamic Client Registration. The second value is the client secret; it cannot be read again."""
        if not redirect_uris:
            raise AuthError("redirect_uris must contain at least one URI", code="invalid_client_metadata", status_code=400)
        if len(redirect_uris) > 10:
            raise AuthError("Too many redirect_uris", code="invalid_client_metadata", status_code=400)
        validated_uris = tuple(validate_redirect_uri(str(uri)) for uri in redirect_uris)
        # RFC 7591 section 3.2.1: register the subset we support and say so in the answer.
        resolved_grants = tuple(g for g in grant_types if g in ("authorization_code", "refresh_token"))
        if "authorization_code" not in resolved_grants:
            raise AuthError("Only the authorization_code grant is supported", code="invalid_client_metadata", status_code=400)
        if any(r != "code" for r in response_types):
            raise AuthError("Only response_type 'code' is supported", code="invalid_client_metadata", status_code=400)
        if token_endpoint_auth_method not in ("none", "client_secret_post"):
            raise AuthError("Unsupported token_endpoint_auth_method", code="invalid_client_metadata", status_code=400)
        secret = f"tws_{secrets.token_urlsafe(32)}" if token_endpoint_auth_method == "client_secret_post" else None
        client = RegisteredOAuthClient(
            client_id=f"twc_{secrets.token_hex(12)}",
            client_name=clean_client_name(client_name) or "MCP Client",
            redirect_uris=validated_uris,
            grant_types=resolved_grants,
            response_types=("code",),
            token_endpoint_auth_method=token_endpoint_auth_method,
            created_at=int(self._clock()),
            client_secret_hash=hash_secret(secret) if secret else None,
        )
        self._grants.save_client(client)
        return client, secret

    def get_registered_client(self, client_id: str) -> RegisteredOAuthClient | None:
        return self._grants.get_client(client_id)

    def _verify_client_secret(self, client_id: str, client_secret: str | None) -> None:
        client = self.get_registered_client(client_id)
        if client is not None and client.client_secret_hash is not None:
            if not client_secret or not hmac.compare_digest(hash_secret(client_secret), client.client_secret_hash):
                raise AuthError("Invalid or missing client_secret", code="invalid_client", status_code=401)

    def _issue_token_pair(
        self, *, user_id: str, client_id: str, resource: str, scopes: tuple[str, ...], now: float,
        family_id: str = "", app_name: str = "", return_host: str = "",
    ) -> dict[str, Any]:
        """Continue the connection ``family_id``, or open a new one."""
        grant = RefreshGrant(user_id=user_id, client_id=client_id, resource=resource, scopes=scopes,
                             family_id=family_id or secrets.token_hex(12), expires_at=now + self.refresh_token_ttl_s)
        access_token = self.issue_access_token(
            user_id, provider="oauth_mcp", resource=resource, scopes=scopes, now_ts=int(now), client_id=client_id,
            connection=grant.family_id,
        )
        refresh_token = f"twr_{secrets.token_urlsafe(32)}"
        if not family_id:
            self._grants.open_connection(refresh_token, grant, app_name=app_name, return_host=return_host, now=now)
        elif not self._grants.extend_connection(refresh_token, grant):
            raise AuthError("The app was disconnected", code="invalid_grant", status_code=400)
        return {
            "access_token": access_token,
            "refresh_token": refresh_token,
            "token_type": "Bearer",
            "expires_in": self.token_ttl_s,
            "scope": " ".join(scopes),
            "resource": resource,
        }

    def exchange_refresh_token(
        self,
        *,
        refresh_token: str,
        client_id: str = "",
        client_secret: str | None = None,
        resource: str | None = None,
        now_ts: float | None = None,
    ) -> dict[str, Any]:
        """Rotate a single-use OAuth 2.1 refresh_token bound to client_id and RFC 8707 resource,
        with reuse detection that revokes the entire token family on replay."""
        now = self._clock() if now_ts is None else float(now_ts)

        def check(grant: RefreshGrant) -> None:
            if client_id != grant.client_id:
                raise AuthError("Refresh token belongs to another client", code="invalid_grant", status_code=400)
            self._verify_client_secret(grant.client_id, client_secret)
            if resource:
                validate_resource_indicator(resource, grant.resource, status_code=400)

        grant = self._grants.redeem_refresh_token(refresh_token, now=now, check=check)
        if grant is None:
            raise AuthError("Invalid, expired or already used refresh_token", code="invalid_grant", status_code=400)
        return self._issue_token_pair(
            user_id=grant.user_id, client_id=grant.client_id, resource=grant.resource, scopes=grant.scopes,
            family_id=grant.family_id, now=now,
        )

    # --- The apps a person connected -----------------------------------------------------

    def connected_apps(self, user_id: str) -> list[ConnectedApp]:
        """Newest first. An app approved twice is listed once, since it is disconnected as one."""
        found = self._grants.list_connections(self._every_user_id(user_id), now=self._clock(), refresh_ttl_s=self.refresh_token_ttl_s)
        by_app: dict[str, list[Connection]] = {}
        for connection in sorted(found, key=lambda connection: connection.connected_at):
            by_app.setdefault(connection.client_id, []).append(connection)
        apps = []
        for client_id, connections in by_app.items():
            registered = self.get_registered_client(client_id)
            hosts = [connection.return_host for connection in connections if connection.return_host]
            if registered and len(hosts) < len(connections):  # not recorded at the time: name every place it could be
                hosts += [urlparse(uri).hostname or "" for uri in registered.redirect_uris]
            proven = "" if registered else urlparse(client_id).hostname or ""
            names = [connection.app_name for connection in connections if connection.app_name]
            apps.append(ConnectedApp(
                client_id=client_id, name=names[-1] if names else registered.client_name if registered else proven or client_id,
                proven_host=proven, return_hosts=tuple(dict.fromkeys(hosts)), connected_at=connections[0].connected_at,
            ))
        return apps[::-1]

    def disconnect_app(self, user_id: str, client_id: str) -> bool:
        """The app loses every token it holds for this person at once. False when it was not connected."""
        everyone = self._every_user_id(user_id)
        with self._auth_codes_lock:  # a code approved a moment ago must not open the connection again
            self._auth_codes = {code: entry for code, entry in self._auth_codes.items()
                                if entry.client_id != client_id or entry.user_id not in everyone}
            return self._grants.end_app(everyone, client_id)

    def revoke_token(self, token: str, *, client_id: str = "", client_secret: str | None = None) -> None:
        """RFC 7009: an app gives up its connection by either token. An unknown or expired token needs no work."""
        held = self._grants.family_of(token)
        if held is None:
            try:
                claims = self.verify_access_token(token)
            except AuthError:
                return
            if not claims.client_id:
                raise AuthError("Only tokens given to an app can be revoked here", code="unsupported_token_type", status_code=400)
            held = claims.connection, claims.client_id
        family_id, owner = held
        if client_id and client_id != owner:
            raise AuthError("Token belongs to another client", code="invalid_grant", status_code=400)
        self._verify_client_secret(owner, client_secret)
        if family_id:
            self._grants.end_connection(family_id)
        else:
            self._grants.end_app(self._every_user_id(claims.user_id), owner)

    def erase_account(self, user_id: str) -> list[str]:
        """End the account and those joined into it: nobody can sign in to them, and no token of them works any more.
        Returns their ids, under which other stores still keep data. A merge that is under way finishes first."""
        with self._merge_lock, self._auth_codes_lock:
            everyone = self._every_user_id(user_id)
            self.store.erase_users(everyone)
            self._auth_codes = {code: entry for code, entry in self._auth_codes.items() if entry.user_id not in everyone}
        return everyone

    def erased_accounts(self) -> list[str]:
        """The accounts that ended and may still have data somewhere."""
        return self.store.list_erased()

    def finish_erasing(self, user_ids: Sequence[str]) -> None:
        """Every other store has let go of these accounts."""
        self._grants.erase(user_ids)
        self.store.forget_erased(user_ids)

    # --- OAuth 2.1 PKCE S256 Authorization Code + HS256 JWT tokens -----------------------

    def create_authorization_code(
        self,
        *,
        user_id: str,
        client_id: str,
        redirect_uri: str,
        code_challenge: str,
        code_challenge_method: str,
        resource: str,
        scopes: Sequence[str] = _DEFAULT_SCOPES,
        ttl_s: int = 300,
        now_ts: float | None = None,
        app_name: str = "",
    ) -> str:
        """Issue a single-use OAuth 2.1 authorization code bound to PKCE S256 and a specific resource URI."""
        canonical_id = self._resolve_canonical_user_id(user_id)
        if self.store.get_user(canonical_id) is None:
            raise AuthError("Unknown user", code="user_not_found", status_code=404)
        if not client_id.strip():
            raise AuthError("Missing client_id", code="invalid_client", status_code=400)
        validate_redirect_uri(redirect_uri)
        if code_challenge_method != "S256":
            raise AuthError("Only PKCE S256 is permitted", code="invalid_pkce_method", status_code=400)
        if not code_challenge.strip():
            raise AuthError("Missing PKCE code_challenge", code="invalid_pkce", status_code=400)
        validated_resource = validate_resource_indicator(
            resource, self._oauth_config.normalized_resource, status_code=400
        )
        resolved_scopes = tuple(dict.fromkeys(str(s).strip() for s in scopes if str(s).strip())) or self._oauth_config.scopes_supported
        unsupported = [s for s in resolved_scopes if s not in self._oauth_config.scopes_supported]
        if unsupported:
            raise AuthError(
                f"Unsupported OAuth scope(s): {', '.join(unsupported)}",
                code="invalid_scope",
                status_code=400,
            )

        self._grants.keep_client(client_id.strip())
        now = self._clock() if now_ts is None else float(now_ts)
        code = secrets.token_urlsafe(24)
        entry = _PendingAuthCode(
            code=code,
            user_id=canonical_id,
            client_id=client_id.strip(),
            redirect_uri=redirect_uri,
            code_challenge=code_challenge.strip(),
            code_challenge_method="S256",
            resource=validated_resource,
            scopes=resolved_scopes,
            expires_at=now + ttl_s,
            app_name=app_name,
        )
        with self._auth_codes_lock:
            self._auth_codes = {k: v for k, v in self._auth_codes.items() if v.expires_at >= now}
            self._auth_codes[code] = entry
        return code

    def exchange_authorization_code(
        self,
        *,
        code: str,
        client_id: str,
        redirect_uri: str,
        code_verifier: str,
        resource: str,
        client_secret: str | None = None,
        now_ts: float | None = None,
    ) -> dict[str, Any]:
        """Exchange an OAuth 2.1 authorization code after strict PKCE S256 and RFC 8707 resource validation."""
        now = self._clock() if now_ts is None else float(now_ts)
        with self._auth_codes_lock:
            entry = self._auth_codes.get(code)
            if entry is None:
                raise AuthError("Invalid authorization code", code="invalid_grant", status_code=400)
            if entry.consumed:
                raise AuthError("Authorization code already redeemed", code="invalid_grant", status_code=400)
            if now > entry.expires_at:
                raise AuthError("Authorization code expired", code="invalid_grant", status_code=400)
            if entry.client_id != client_id or entry.redirect_uri != redirect_uri:
                raise AuthError("Client or redirect_uri mismatch", code="invalid_grant", status_code=400)
            self._verify_client_secret(entry.client_id, client_secret)
            # Validate PKCE S256 and resource before marking consumed.
            verify_pkce_s256(code_verifier, entry.code_challenge, method=entry.code_challenge_method)
            validated_resource = validate_resource_indicator(resource, entry.resource, status_code=400)
            entry.consumed = True
            return self._issue_token_pair(
                user_id=entry.user_id, client_id=entry.client_id, resource=validated_resource, scopes=entry.scopes, now=now,
                app_name=entry.app_name, return_host=urlparse(entry.redirect_uri).hostname or "",
            )

    def issue_access_token(
        self,
        user_id: str,
        *,
        provider: str = "oauth_mcp",
        resource: str | None = None,
        scopes: Sequence[str] | None = None,
        ttl_s: int | None = None,
        now_ts: int | None = None,
        client_id: str = "",
        connection: str = "",
    ) -> str:
        """Issue an HS256 JWT bound to issuer and RFC 8707 resource audience."""
        canonical_id = self._resolve_canonical_user_id(user_id)
        if self.store.get_user(canonical_id) is None:
            raise AuthError("Unknown user", code="user_not_found", status_code=404)
        now = int(self._clock()) if now_ts is None else int(now_ts)
        lifetime = self.token_ttl_s if ttl_s is None else int(ttl_s)
        bound_resource = normalize_resource_uri(resource or self._oauth_config.normalized_resource)
        scope_list = tuple(scopes) if scopes is not None else _DEFAULT_READ_SCOPES

        header = {"alg": "HS256", "typ": "JWT"}
        payload = {
            "iss": self._oauth_config.normalized_issuer,
            "sub": canonical_id,
            "aud": bound_resource,
            "resource": bound_resource,
            "scope": " ".join(scope_list),
            "provider": provider,
            "iat": now,
            "exp": now + lifetime,
            "jti": secrets.token_hex(12),
            **({"client_id": client_id} if client_id else {}),
            **({"connection": connection} if connection else {}),
        }
        signing_input = (
            f"{_b64url_encode(json.dumps(header, separators=(',', ':')).encode('utf-8'))}."
            f"{_b64url_encode(json.dumps(payload, separators=(',', ':')).encode('utf-8'))}"
        )
        signature = hmac.new(self._secret, signing_input.encode("ascii"), hashlib.sha256).digest()
        return f"{signing_input}.{_b64url_encode(signature)}"

    def verify_access_token(
        self,
        token: str,
        *,
        expected_resource: str | None = None,
        required_scopes: Iterable[str] = (),
        now_ts: int | None = None,
    ) -> TokenClaims:
        """Verify HS256 JWT signature, expiry, issuer, RFC 8707 resource audience, and required scopes."""
        if not isinstance(token, str) or token.count(".") != 2:
            raise AuthError("Malformed Bearer token", code="invalid_token", status_code=401)
        header_b64, payload_b64, sig_b64 = token.split(".")
        signing_input = f"{header_b64}.{payload_b64}".encode("ascii")
        try:
            header = json.loads(_b64url_decode(header_b64))
            payload = json.loads(_b64url_decode(payload_b64))
            provided_sig = _b64url_decode(sig_b64)
        except Exception as exc:
            raise AuthError("Corrupt Bearer token encoding", code="invalid_token", status_code=401) from exc

        if not isinstance(header, dict) or header.get("alg") != "HS256":
            raise AuthError("Unsupported token algorithm", code="invalid_token", status_code=401)
        expected_sig = hmac.new(self._secret, signing_input, hashlib.sha256).digest()
        if not hmac.compare_digest(expected_sig, provided_sig):
            raise AuthError("Invalid Bearer token signature", code="invalid_token", status_code=401)
        if not isinstance(payload, dict):
            raise AuthError("Invalid token claims", code="invalid_token", status_code=401)

        now = int(self._clock()) if now_ts is None else int(now_ts)
        exp = payload.get("exp")
        iat = payload.get("iat")
        sub = payload.get("sub")
        iss = payload.get("iss")
        if not isinstance(exp, int) or not isinstance(iat, int) or not isinstance(sub, str) or not sub:
            raise AuthError("Missing mandatory JWT claims", code="invalid_token", status_code=401)
        if now >= exp:
            raise AuthError("Bearer token has expired", code="expired_token", status_code=401)
        if iss != self._oauth_config.normalized_issuer:
            raise AuthError("Unexpected token issuer", code="invalid_token", status_code=401)

        token_resource = payload.get("resource") or payload.get("aud")
        target_resource = expected_resource or self._oauth_config.normalized_resource
        validated_resource = validate_resource_indicator(
            token_resource if isinstance(token_resource, str) else None,
            target_resource,
            status_code=401,
        )

        scopes = tuple(part for part in str(payload.get("scope") or "").split() if part)
        missing_scopes = [scope for scope in required_scopes if scope not in scopes]
        if missing_scopes:
            raise AuthError(
                f"Missing required scope(s): {', '.join(missing_scopes)}",
                code="insufficient_scope",
                status_code=403,
            )

        canonical_user_id = self._resolve_canonical_user_id(sub)
        if self.store.get_user(canonical_user_id) is None:
            raise AuthError("The account was deleted", code="invalid_token", status_code=401)
        if sub.startswith("anon_") and sub != canonical_user_id:
            raise AuthError("Guest session has ended", code="invalid_token", status_code=401)
        client_id, connection = str(payload.get("client_id") or ""), str(payload.get("connection") or "")
        if client_id and not (
            self._grants.is_connected(connection) if connection
            else self._grants.is_connected_since_before_naming(self._every_user_id(canonical_user_id), client_id)
        ):
            raise AuthError("The app was disconnected", code="invalid_token", status_code=401)
        return TokenClaims(
            user_id=canonical_user_id,
            issuer=iss,
            resource=validated_resource,
            scopes=scopes,
            provider=str(payload.get("provider") or "oauth_mcp"),
            issued_at=iat,
            expires_at=exp,
            jti=str(payload.get("jti") or ""),
            client_id=client_id,
            connection=connection,
        )


def refuse_app_token(claims: TokenClaims) -> None:
    """An app was allowed to use trips, not to change who can sign in. Call before any account operation."""
    if claims.client_id:
        raise AuthError("Sign in on the website to change the account", code="account_session_required", status_code=403)


def extract_bearer_token(request: Request) -> str | None:
    """Extract the Bearer credential from an HTTP Authorization header, or None if absent/wrong scheme."""
    raw = request.headers.get("authorization")
    if not raw:
        return None
    scheme, _, token = raw.strip().partition(" ")
    if scheme.lower() != "bearer" or not token.strip():
        return None
    return token.strip()
