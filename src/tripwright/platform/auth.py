"""Unified cross-channel identity, Telegram Mini App HMAC verification, Account Linking, Merge-on-Auth,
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
from dataclasses import asdict, dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Literal, Protocol
from urllib.parse import parse_qsl, urlparse

from starlette.requests import Request
from starlette.responses import JSONResponse
from starlette.routing import Route

Provider = Literal["oauth_mcp", "telegram", "wechat", "wechat_open", "web_magic", "anonymous", "github", "google", "dev_local"]
SUPPORTED_PROVIDERS: frozenset[str] = frozenset({
    "oauth_mcp", "telegram", "wechat", "wechat_open", "web_magic", "anonymous", "github", "google", "dev_local",
})

# Unambiguous uppercase alphabet for human-typed cross-channel linking codes (omits 0/O/1/I).
_LINK_ALPHABET = "ABCDEFGHJKLMNPQRSTUVWXYZ23456789"
_PKCE_VERIFIER_RE = re.compile(r"^[A-Za-z0-9._~-]{43,128}$")
_HEX_RE = re.compile(r"^[0-9a-fA-F]{64}$")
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
    issuer_scopes: tuple[str, ...] = _DEFAULT_SCOPES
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


@dataclass(frozen=True)
class OAuthConfig:
    """Configuration for MCP OAuth 2.1 (2026-07-28) protected resource & AS discovery."""

    issuer: str = "https://cloud.tripwright.app"
    resource_url: str = "https://cloud.tripwright.app/mcp"
    authorization_servers: tuple[str, ...] | None = None
    scopes_supported: tuple[str, ...] = _DEFAULT_SCOPES
    resource_name: str = "TripWright Cloud MCP"
    include_dcr_fallback: bool = True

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
    def save_identity(self, identity: UserIdentity) -> None: ...
    def reassign_identities(self, from_user_id: str, to_user_id: str) -> int: ...
    def save_link_code(self, record: LinkCodeRecord) -> None: ...
    def get_link_code(self, code: str) -> LinkCodeRecord | None: ...
    def consume_link_code(self, code: str, *, now_ts: float, provider: str, external_id: str) -> LinkCodeRecord: ...
    def get_merged_target(self, source_user_id: str) -> str | None: ...
    def record_merge(self, source_user_id: str, target_user_id: str, merged_at: str) -> bool: ...


class MemoryIdentityStore:
    """Thread-safe in-memory IdentityStore for tests and lightweight single-process runs."""

    def __init__(self) -> None:
        self._lock = threading.RLock()
        self._users: dict[str, User] = {}
        self._identities: dict[tuple[str, str], UserIdentity] = {}
        self._link_codes: dict[str, LinkCodeRecord] = {}
        self._merges: dict[str, str] = {}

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
                issuer_scopes=record.issuer_scopes,
                consumed_at=now_ts,
                consumed_by_provider=provider,
                consumed_by_external_id=external_id,
            )
            self._link_codes[code] = consumed
            return consumed

    def get_merged_target(self, source_user_id: str) -> str | None:
        with self._lock:
            return self._merges.get(source_user_id)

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
                    issuer_scopes TEXT,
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
                """
            )
            cols = {row["name"] for row in self._conn.execute("PRAGMA table_info(auth_link_codes)").fetchall()}
            if "issuer_scopes" not in cols:
                self._conn.execute("ALTER TABLE auth_link_codes ADD COLUMN issuer_scopes TEXT")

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
                INSERT INTO auth_link_codes (code, user_id, created_at, expires_at, issuer_scopes, consumed_at, consumed_by_provider, consumed_by_external_id)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    record.code,
                    record.user_id,
                    record.created_at,
                    record.expires_at,
                    " ".join(record.issuer_scopes),
                    record.consumed_at,
                    record.consumed_by_provider,
                    record.consumed_by_external_id,
                ),
            )

    def get_link_code(self, code: str) -> LinkCodeRecord | None:
        with self._lock:
            row = self._conn.execute(
                """
                SELECT code, user_id, created_at, expires_at, issuer_scopes, consumed_at, consumed_by_provider, consumed_by_external_id
                FROM auth_link_codes WHERE code = ?
                """,
                (code,),
            ).fetchone()
            if not row:
                return None
            raw_scopes = row["issuer_scopes"]
            parsed_scopes = tuple(s for s in str(raw_scopes).split() if s) if raw_scopes is not None else _DEFAULT_SCOPES
            return LinkCodeRecord(
                code=row["code"],
                user_id=row["user_id"],
                created_at=float(row["created_at"]),
                expires_at=float(row["expires_at"]),
                issuer_scopes=parsed_scopes,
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
                issuer_scopes=record.issuer_scopes,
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


# --- Telegram Mini App HMAC-SHA256 verification ------------------------------------------


def verify_telegram_init_data(
    init_data: str,
    bot_token: str,
    *,
    max_age_s: int = 300,
    now_ts: int | None = None,
) -> dict[str, Any]:
    """Verify Telegram WebApp initData HMAC-SHA256 signature and auth_date freshness.

    Follows the official Telegram Mini Apps WebAppData derivation:
    secret_key = HMAC_SHA256("WebAppData", bot_token), compared in constant time.
    """
    if not isinstance(init_data, str) or not init_data.strip():
        raise AuthError("Missing Telegram initData", code="invalid_init_data", status_code=401)
    if not isinstance(bot_token, str) or not bot_token.strip():
        raise AuthError("Telegram bot token is not configured", code="missing_bot_token", status_code=503)
    if max_age_s <= 0:
        raise ValueError("max_age_s must be positive")

    raw_pairs = parse_qsl(init_data, keep_blank_values=True, strict_parsing=False)
    if not raw_pairs:
        raise AuthError("Malformed Telegram initData", code="invalid_init_data", status_code=401)

    fields: dict[str, str] = {}
    for key, value in raw_pairs:
        if key in fields:
            raise AuthError("Duplicate field in Telegram initData", code="invalid_init_data", status_code=401)
        fields[key] = value

    received_hash = fields.pop("hash", "")
    if not _HEX_RE.match(received_hash):
        raise AuthError("Missing or malformed Telegram signature hash", code="invalid_signature", status_code=401)

    data_check_string = "\n".join(f"{key}={fields[key]}" for key in sorted(fields))
    secret_key = hmac.new(b"WebAppData", bot_token.encode("utf-8"), hashlib.sha256).digest()
    expected_hash = hmac.new(secret_key, data_check_string.encode("utf-8"), hashlib.sha256).hexdigest()
    if not hmac.compare_digest(expected_hash.lower(), received_hash.lower()):
        raise AuthError("Invalid Telegram initData signature", code="invalid_signature", status_code=401)

    raw_auth_date = fields.get("auth_date")
    if raw_auth_date is None or not raw_auth_date.isdigit():
        raise AuthError("Missing or invalid Telegram auth_date", code="invalid_init_data", status_code=401)
    auth_date = int(raw_auth_date)
    current_ts = int(time.time()) if now_ts is None else int(now_ts)
    age_s = current_ts - auth_date
    if age_s > max_age_s:
        raise AuthError("Telegram initData has expired", code="expired_init_data", status_code=401)
    if age_s < -60:
        raise AuthError("Telegram initData auth_date is too far in the future", code="expired_init_data", status_code=401)

    parsed_user: dict[str, Any] | None = None
    if "user" in fields and fields["user"]:
        try:
            candidate = json.loads(fields["user"])
        except json.JSONDecodeError as exc:
            raise AuthError("Malformed Telegram user payload", code="invalid_init_data", status_code=401) from exc
        if not isinstance(candidate, dict):
            raise AuthError("Telegram user payload must be a JSON object", code="invalid_init_data", status_code=401)
        parsed_user = candidate

    telegram_user_id = str(parsed_user["id"]) if parsed_user and parsed_user.get("id") is not None else None
    return {
        "auth_date": auth_date,
        "user": parsed_user,
        "telegram_user_id": telegram_user_id,
        "query_id": fields.get("query_id"),
        "fields": fields,
    }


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
    error: str = "invalid_token",
) -> JSONResponse:
    """Return a 401 response carrying the mandatory MCP WWW-Authenticate Bearer resource_metadata header."""
    header = build_www_authenticate_header(
        resource_metadata_url,
        scope=scope,
        error=error,
        error_description=detail,
    )
    return JSONResponse(
        {"error": code, "detail": detail},
        status_code=401,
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


def _validate_redirect_uri(redirect_uri: str) -> str:
    parsed = urlparse(redirect_uri)
    if parsed.fragment:
        raise AuthError("OAuth redirect_uri must not contain a fragment", code="invalid_redirect_uri", status_code=400)
    scheme = parsed.scheme.lower()
    host = (parsed.hostname or "").lower()
    if scheme == "https" and host:
        return redirect_uri
    if scheme == "http" and host in ("127.0.0.1", "localhost", "::1"):
        return redirect_uri
    raise AuthError("OAuth redirect_uri must use https or loopback http", code="invalid_redirect_uri", status_code=400)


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
    consumed: bool = False


@dataclass
class _RefreshTokenRecord:
    token: str
    user_id: str
    client_id: str
    resource: str
    scopes: tuple[str, ...]
    expires_at: float
    family_id: str = ""
    consumed: bool = False
    revoked: bool = False


@dataclass(frozen=True)
class RegisteredOAuthClient:
    client_id: str
    client_name: str
    redirect_uris: tuple[str, ...]
    grant_types: tuple[str, ...]
    response_types: tuple[str, ...]
    token_endpoint_auth_method: str
    created_at: int
    client_secret: str | None = None

    def to_dict(self) -> dict[str, Any]:
        payload: dict[str, Any] = {
            "client_id": self.client_id,
            "client_name": self.client_name,
            "redirect_uris": list(self.redirect_uris),
            "grant_types": list(self.grant_types),
            "response_types": list(self.response_types),
            "token_endpoint_auth_method": self.token_endpoint_auth_method,
            "client_id_issued_at": self.created_at,
        }
        if self.client_secret is not None:
            payload["client_secret"] = self.client_secret
        return payload


@dataclass
class _MagicTokenRecord:
    token: str
    external_id: str
    expires_at: float
    consumed: bool = False


class AuthPort(Protocol):
    """Port implemented by UnifiedAuthService for cross-channel identity and token verification."""

    @property
    def oauth_config(self) -> OAuthConfig: ...
    def authenticate_identity(self, provider: str, external_id: str, *, display_name: str = "") -> User: ...
    def authenticate_telegram(
        self, init_data: str, bot_token: str, *, max_age_s: int = 300, now_ts: int | None = None,
        anon_user_id: str | None = None, anon_session_token: str | None = None, require_proof: bool = False,
    ) -> tuple[User, dict[str, Any]]: ...
    def issue_link_code(self, user_id: str, *, now_ts: float | None = None, ttl_s: int | None = None) -> LinkCodeRecord: ...
    def claim_link_code(
        self, code: str, *, provider: str, external_id: str, now_ts: float | None = None, merge_existing: bool = True
    ) -> tuple[User, MergeResult | None]: ...
    def merge_anonymous(
        self, anon_user_id: str, target_user_id: str, *, anon_session_token: str | None = None, require_proof: bool = False
    ) -> MergeResult: ...
    def create_anonymous_session(self, *, display_name: str = "Guest") -> dict[str, Any]: ...
    def merge_anonymous_user(
        self, anon_user_id: str, target_user_id: str, *, anon_session_token: str | None = None, require_proof: bool = False
    ) -> MergeResult: ...
    def issue_access_token(
        self, user_id: str, *, provider: str = "oauth_mcp", resource: str | None = None, scopes: Sequence[str] | None = None,
        ttl_s: int | None = None, now_ts: int | None = None
    ) -> str: ...
    def verify_access_token(
        self, token: str, *, expected_resource: str | None = None, required_scopes: Iterable[str] = (), now_ts: int | None = None
    ) -> TokenClaims: ...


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
    ) -> None:
        self.store: IdentityStore = store if store is not None else MemoryIdentityStore()
        self._oauth_config = oauth_config or OAuthConfig()
        self._secret = (token_secret or secrets.token_urlsafe(32)).encode("utf-8")
        self.token_ttl_s = token_ttl_s
        self.link_code_ttl_s = link_code_ttl_s
        self._merge_hooks: list[Callable[[str, str], int]] = list(merge_hooks)
        self._clock = clock or time.time
        self._auth_codes_lock = threading.RLock()
        self._auth_codes: dict[str, _PendingAuthCode] = {}
        self._refresh_tokens: dict[str, _RefreshTokenRecord] = {}
        self._clients: dict[str, RegisteredOAuthClient] = {}
        self._magic_tokens: dict[str, _MagicTokenRecord] = {}
        self.refresh_token_ttl_s = 30 * 86400

    @property
    def oauth_config(self) -> OAuthConfig:
        return self._oauth_config

    def now(self) -> float:
        return float(self._clock())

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

    def get_user(self, user_id: str) -> User | None:
        canonical_id = self._resolve_canonical_user_id(user_id)
        return self.store.get_user(canonical_id)

    def list_identities(self, user_id: str) -> list[UserIdentity]:
        canonical_id = self._resolve_canonical_user_id(user_id)
        return self.store.list_identities(canonical_id)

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
                return user

        now = _utc_now(self._clock())
        prefix = "anon" if provider == "anonymous" else "usr"
        user_id = f"{prefix}_{secrets.token_hex(8)}"
        name = display_name.strip() or ("Guest" if provider == "anonymous" else f"{provider}:{ext[:12]}")
        user = User(user_id=user_id, display_name=name, created_at=now)
        self.store.save_user(user)
        self.store.save_identity(UserIdentity(provider=provider, external_id=ext, user_id=user_id, verified_at=now))
        return user

    def create_anonymous_user(self, external_id: str | None = None, *, display_name: str = "Guest") -> User:
        ext = external_id or secrets.token_hex(12)
        return self.authenticate_identity("anonymous", ext, display_name=display_name)

    def authenticate_telegram(
        self,
        init_data: str,
        bot_token: str,
        *,
        max_age_s: int = 300,
        now_ts: int | None = None,
        anon_user_id: str | None = None,
        anon_session_token: str | None = None,
        require_proof: bool = False,
    ) -> tuple[User, dict[str, Any]]:
        """Verify Telegram initData, resolve unified User, and optionally run Merge-on-Auth."""
        effective_now = int(self._clock()) if now_ts is None else int(now_ts)
        verified = verify_telegram_init_data(init_data, bot_token, max_age_s=max_age_s, now_ts=effective_now)
        tg_user = verified.get("user")
        tg_user_id = verified.get("telegram_user_id")
        if not tg_user_id or not isinstance(tg_user, dict):
            raise AuthError("Telegram initData missing user.id", code="invalid_init_data", status_code=401)
        display_parts = [str(tg_user.get("first_name") or "").strip(), str(tg_user.get("last_name") or "").strip()]
        display_name = " ".join(part for part in display_parts if part) or str(tg_user.get("username") or "").strip()
        user = self.authenticate_identity("telegram", tg_user_id, display_name=display_name)
        merge_result: MergeResult | None = None
        if anon_user_id and self._resolve_canonical_user_id(anon_user_id) != user.user_id:
            merge_result = self.merge_anonymous(
                anon_user_id, user.user_id, anon_session_token=anon_session_token, require_proof=require_proof,
            )
        return user, {**verified, "merge_result": merge_result.to_dict() if merge_result else None}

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

    def issue_link_code(
        self,
        user_id: str,
        *,
        issuer_scopes: Sequence[str] | None = None,
        now_ts: float | None = None,
        ttl_s: int | None = None,
    ) -> LinkCodeRecord:
        """Issue an 8-character single-use cross-channel account linking code carrying the issuer's scope ceiling."""
        canonical_id = self._resolve_canonical_user_id(user_id)
        if self.store.get_user(canonical_id) is None:
            raise AuthError("Unknown user", code="user_not_found", status_code=404)
        now = self._clock() if now_ts is None else float(now_ts)
        effective_ttl = self.link_code_ttl_s if ttl_s is None else int(ttl_s)
        if effective_ttl <= 0:
            raise ValueError("ttl_s must be positive")
        resolved_issuer_scopes = (
            self.intersect_scopes(issuer_scopes)
            if issuer_scopes is not None
            else self._oauth_config.scopes_supported
        )
        for _ in range(16):
            code = "".join(secrets.choice(_LINK_ALPHABET) for _ in range(8))
            if self.store.get_link_code(code) is None:
                record = LinkCodeRecord(
                    code=code,
                    user_id=canonical_id,
                    created_at=now,
                    expires_at=now + effective_ttl,
                    issuer_scopes=resolved_issuer_scopes,
                )
                self.store.save_link_code(record)
                return record
        raise RuntimeError("Failed to allocate unique link code")

    def claim_link_code(
        self,
        code: str,
        *,
        provider: str,
        external_id: str,
        now_ts: float | None = None,
        merge_existing: bool = True,
    ) -> tuple[User, MergeResult | None]:
        """Consume a one-time linking code and bind (provider, external_id) to the code issuer's user_id."""
        if provider not in SUPPORTED_PROVIDERS:
            raise AuthError(f"Unsupported identity provider: {provider}", code="unsupported_provider", status_code=400)
        ext = external_id.strip()
        if not ext:
            raise AuthError("external_id must not be empty", code="invalid_identity", status_code=400)
        normalized_code = re.sub(r"[\s-]+", "", code or "").upper()
        if not normalized_code:
            raise AuthError("Link code is required", code="invalid_link_code", status_code=400)

        now = self._clock() if now_ts is None else float(now_ts)
        preview = self.store.get_link_code(normalized_code)
        if preview is None:
            raise AuthError("Unknown link code", code="invalid_link_code", status_code=404)
        if preview.consumed_at is not None:
            raise AuthError("Link code has already been used", code="link_code_consumed", status_code=409)
        if now > preview.expires_at:
            raise AuthError("Link code has expired", code="expired_link_code", status_code=410)

        target_user_id = self._resolve_canonical_user_id(preview.user_id)
        existing_identity = self.store.get_identity(provider, ext)
        existing_user_id = (
            self._resolve_canonical_user_id(existing_identity.user_id) if existing_identity is not None else None
        )
        if existing_user_id is not None and existing_user_id != target_user_id and not merge_existing:
            raise AuthError(
                "Identity is already linked to a different user",
                code="identity_conflict",
                status_code=409,
            )

        self.store.consume_link_code(normalized_code, now_ts=now, provider=provider, external_id=ext)

        merge_result: MergeResult | None = None
        if existing_user_id is not None and existing_user_id != target_user_id:
            merge_result = self._merge_users(existing_user_id, target_user_id, allow_non_anonymous=True)
        else:
            self.store.save_identity(
                UserIdentity(
                    provider=provider,
                    external_id=ext,
                    user_id=target_user_id,
                    verified_at=_utc_now(now),
                )
            )
        target_user = self.store.get_user(target_user_id)
        assert target_user is not None
        return target_user, merge_result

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
            is_anonymous = source_user_id.startswith("anon_") or all(
                ident.provider == "anonymous" for ident in source_identities
            )
            if not is_anonymous:
                raise AuthError(
                    "merge_anonymous only accepts anonymous source accounts",
                    code="source_not_anonymous",
                    status_code=400,
                )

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
        migrated_resources = sum(int(hook(source_user_id, canonical_target) or 0) for hook in self._merge_hooks)
        return MergeResult(
            source_user_id=source_user_id,
            target_user_id=canonical_target,
            merged=True,
            already_merged=False,
            migrated_identities=migrated_identities,
            migrated_resources=migrated_resources,
        )

    def issue_magic_token(self, external_id: str, *, ttl_s: int = 600, now_ts: float | None = None) -> str:
        """Issue a single-use proof token proving ownership of a web_magic identifier (e.g. verified email)."""
        ext = external_id.strip()
        if not ext:
            raise AuthError("external_id must not be empty", code="invalid_identity", status_code=400)
        now = self._clock() if now_ts is None else float(now_ts)
        token = f"twm_{secrets.token_urlsafe(24)}"
        with self._auth_codes_lock:
            self._magic_tokens[token] = _MagicTokenRecord(token=token, external_id=ext, expires_at=now + ttl_s)
        return token

    def consume_magic_token(self, token: str, *, now_ts: float | None = None) -> str:
        """Verify and consume a single-use web_magic ownership proof token."""
        if not isinstance(token, str) or not token.strip():
            raise AuthError("Missing web_magic verification token", code="identity_proof_required", status_code=401)
        now = self._clock() if now_ts is None else float(now_ts)
        with self._auth_codes_lock:
            record = self._magic_tokens.get(token.strip())
            if record is None or record.consumed or now > record.expires_at:
                raise AuthError("Invalid or expired web_magic verification token", code="invalid_magic_token", status_code=401)
            record.consumed = True
            return record.external_id

    def register_client(
        self,
        *,
        client_name: str = "MCP Client",
        redirect_uris: Sequence[str] = (),
        grant_types: Sequence[str] = ("authorization_code", "refresh_token"),
        response_types: Sequence[str] = ("code",),
        token_endpoint_auth_method: str = "none",
    ) -> RegisteredOAuthClient:
        """RFC 7591 Dynamic Client Registration (public PKCE S256 clients)."""
        if not redirect_uris:
            raise AuthError("redirect_uris must contain at least one URI", code="invalid_client_metadata", status_code=400)
        validated_uris = tuple(_validate_redirect_uri(str(uri)) for uri in redirect_uris)
        allowed_grants = {"authorization_code", "refresh_token"}
        resolved_grants = tuple(grant_types) if grant_types else ("authorization_code", "refresh_token")
        if any(g not in allowed_grants for g in resolved_grants):
            raise AuthError("Unsupported grant_type in client registration", code="invalid_client_metadata", status_code=400)
        resolved_responses = tuple(response_types) if response_types else ("code",)
        if any(r != "code" for r in resolved_responses):
            raise AuthError("Only response_type 'code' is supported", code="invalid_client_metadata", status_code=400)
        if token_endpoint_auth_method not in ("none", "client_secret_post"):
            raise AuthError("Unsupported token_endpoint_auth_method", code="invalid_client_metadata", status_code=400)
        issued_secret = (
            f"tws_{secrets.token_urlsafe(32)}" if token_endpoint_auth_method == "client_secret_post" else None
        )
        client = RegisteredOAuthClient(
            client_id=f"twc_{secrets.token_hex(12)}",
            client_name=(client_name or "MCP Client").strip()[:120],
            redirect_uris=validated_uris,
            grant_types=resolved_grants,
            response_types=resolved_responses,
            token_endpoint_auth_method=token_endpoint_auth_method,
            created_at=int(self._clock()),
            client_secret=issued_secret,
        )
        with self._auth_codes_lock:
            self._clients[client.client_id] = client
        return client

    def get_registered_client(self, client_id: str) -> RegisteredOAuthClient | None:
        with self._auth_codes_lock:
            return self._clients.get(client_id)

    def _verify_client_secret(self, client_id: str, client_secret: str | None) -> None:
        reg = self.get_registered_client(client_id)
        if reg is not None and reg.token_endpoint_auth_method == "client_secret_post":
            if not client_secret or not reg.client_secret or not hmac.compare_digest(
                client_secret.encode("utf-8"), reg.client_secret.encode("utf-8")
            ):
                raise AuthError("Invalid or missing client_secret", code="invalid_client", status_code=401)

    def _issue_refresh_token(
        self,
        *,
        user_id: str,
        client_id: str,
        resource: str,
        scopes: tuple[str, ...],
        now_ts: float,
        family_id: str | None = None,
    ) -> str:
        raw = f"twr_{secrets.token_urlsafe(32)}"
        fid = family_id or secrets.token_hex(12)
        with self._auth_codes_lock:
            self._refresh_tokens[raw] = _RefreshTokenRecord(
                token=raw,
                user_id=user_id,
                client_id=client_id,
                resource=resource,
                scopes=scopes,
                expires_at=now_ts + self.refresh_token_ttl_s,
                family_id=fid,
            )
        return raw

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
        with self._auth_codes_lock:
            entry = self._refresh_tokens.get(refresh_token)
            if entry is None:
                raise AuthError("Invalid or expired refresh_token", code="invalid_grant", status_code=400)
            if entry.consumed:
                # OAuth 2.1 refresh token reuse detection: revoke the whole token family.
                for item in self._refresh_tokens.values():
                    if item.family_id and item.family_id == entry.family_id:
                        item.revoked = True
                raise AuthError("Refresh token replay detected; token family revoked", code="invalid_grant", status_code=400)
            if entry.revoked or now > entry.expires_at:
                raise AuthError("Invalid or expired refresh_token", code="invalid_grant", status_code=400)
            if entry.client_id and client_id != entry.client_id:
                raise AuthError("Client mismatch or missing client_id for refresh_token", code="invalid_grant", status_code=400)
            self._verify_client_secret(entry.client_id, client_secret)
            target_resource = entry.resource
            if resource:
                target_resource = validate_resource_indicator(resource, entry.resource, status_code=400)
            entry.consumed = True

        new_access = self.issue_access_token(
            entry.user_id,
            provider="oauth_mcp",
            resource=target_resource,
            scopes=entry.scopes,
            now_ts=int(now),
        )
        new_refresh = self._issue_refresh_token(
            user_id=entry.user_id,
            client_id=entry.client_id,
            resource=target_resource,
            scopes=entry.scopes,
            now_ts=now,
            family_id=entry.family_id,
        )
        return {
            "access_token": new_access,
            "refresh_token": new_refresh,
            "token_type": "Bearer",
            "expires_in": self.token_ttl_s,
            "scope": " ".join(entry.scopes),
            "resource": target_resource,
        }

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
    ) -> str:
        """Issue a single-use OAuth 2.1 authorization code bound to PKCE S256 and a specific resource URI."""
        canonical_id = self._resolve_canonical_user_id(user_id)
        if self.store.get_user(canonical_id) is None:
            raise AuthError("Unknown user", code="user_not_found", status_code=404)
        if not client_id.strip():
            raise AuthError("Missing client_id", code="invalid_client", status_code=400)
        _validate_redirect_uri(redirect_uri)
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
        )
        with self._auth_codes_lock:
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

        token = self.issue_access_token(
            entry.user_id,
            provider="oauth_mcp",
            resource=validated_resource,
            scopes=entry.scopes,
            now_ts=int(now),
        )
        refresh_token = self._issue_refresh_token(
            user_id=entry.user_id,
            client_id=entry.client_id,
            resource=validated_resource,
            scopes=entry.scopes,
            now_ts=now,
        )
        return {
            "access_token": token,
            "refresh_token": refresh_token,
            "token_type": "Bearer",
            "expires_in": self.token_ttl_s,
            "scope": " ".join(entry.scopes),
            "resource": validated_resource,
        }

    def issue_access_token(
        self,
        user_id: str,
        *,
        provider: str = "oauth_mcp",
        resource: str | None = None,
        scopes: Sequence[str] | None = None,
        ttl_s: int | None = None,
        now_ts: int | None = None,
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
        if sub.startswith("anon_") and sub != canonical_user_id:
            raise AuthError("Guest session has ended", code="invalid_token", status_code=401)
        return TokenClaims(
            user_id=canonical_user_id,
            issuer=iss,
            resource=validated_resource,
            scopes=scopes,
            provider=str(payload.get("provider") or "oauth_mcp"),
            issued_at=iat,
            expires_at=exp,
            jti=str(payload.get("jti") or ""),
        )


def extract_bearer_token(request: Request) -> str | None:
    """Extract the Bearer credential from an HTTP Authorization header, or None if absent/wrong scheme."""
    raw = request.headers.get("authorization")
    if not raw:
        return None
    scheme, _, token = raw.strip().partition(" ")
    if scheme.lower() != "bearer" or not token.strip():
        return None
    return token.strip()
