"""Zero-friction official cloud short-link hosting, Starlette route/app factories,
user-facing auth/copy-bridge API endpoints, and isolated /admin/health ops endpoint."""
from __future__ import annotations

import base64
import hashlib
import hmac
import html as _html
import json
import os
import re
import secrets
import threading
import time
from collections.abc import Callable, Mapping
from contextlib import AsyncExitStack, asynccontextmanager
from dataclasses import dataclass, field
from datetime import datetime, timezone
from functools import wraps
from pathlib import Path
from typing import Any, Literal
from urllib.parse import urlencode, urlparse, urlunparse, parse_qsl

import yaml
from starlette.applications import Starlette
from starlette.concurrency import run_in_threadpool
from starlette.middleware import Middleware
from starlette.requests import Request
from starlette.responses import FileResponse, HTMLResponse, JSONResponse, PlainTextResponse, RedirectResponse, Response
from starlette.routing import BaseRoute, Mount, Route
from starlette.types import ASGIApp

from tripwright.genui.compiler import CanvasGuardError, CompiledPage, compile_pagedoc
from tripwright.genui.directives import parse_markdown_directives
from tripwright.guidance import GuidanceRouter, TopicTracker
from tripwright.platform import pages
from tripwright.platform.db_monitor import DatabaseMonitor
from tripwright.platform.locale import LanguageMiddleware, negotiate, switch_links
from tripwright.platform.magic_delivery import MagicDeliveryPort, StagingInboxDelivery
from tripwright.platform.model_router import BudgetExceededError, ModelRouter
from tripwright.platform.valkey_limiter import InMemoryRateLimiter, RateLimiterPort
from tripwright.ports.storage import ALL_TABLES, StoragePort
from tripwright.platform.auth import (
    AuthError,
    OAuthConfig,
    TokenClaims,
    UnifiedAuthService,
    _validate_redirect_uri,
    build_oauth_metadata_routes,
    extract_bearer_token,
    unauthorized_response,
    validate_resource_indicator,
    verify_telegram_init_data,
)
from tripwright.platform.copy_bridge import BridgePrivacyBlockedError, CopyBridge
from tripwright.site.islands import with_language
from tripwright.site.privacy import PUBLIC_BLOCKS, Policy, PrivacyError, scan_text

Visibility = Literal["public", "unlisted", "passcode"]
SUPPORTED_VISIBILITIES: frozenset[str] = frozenset({"public", "unlisted", "passcode"})

SLUG_MAX_LENGTH = 40
_SLUG_RE = re.compile(r"^[a-z0-9](?:[a-z0-9-]{0,38}[a-z0-9])?$")
_SLUG_ALPHABET = "abcdefghjkmnpqrstuvwxyz23456789"
_UNLISTED_MIN_LENGTH = 10

_INLINE_SCRIPT_RE = re.compile(r"<script\b([^>]*)>(.*?)</script>", re.IGNORECASE | re.DOTALL)
_SCRIPT_SRC_ATTR_RE = re.compile(r"\bsrc\s*=", re.IGNORECASE)
_SCRIPT_JSON_TYPE_RE = re.compile(r"""\btype\s*=\s*["']?\s*application/(?:json|ld\+json)\b""", re.IGNORECASE)
_PASSCODE_MAX_FAILURES = 10
_PASSCODE_WINDOW_S = 60.0


def _is_high_entropy_unlisted_slug(slug: str) -> bool:
    if len(slug) < _UNLISTED_MIN_LENGTH:
        return False
    # Evaluate the trailing random token segment (or whole slug if no hyphen) so dictionary words,
    # years, or repeated characters like "vienna2026trip" or "aaaaaabcde1" are rejected.
    token = slug.rsplit("-", 1)[-1]
    if len(token) < _UNLISTED_MIN_LENGTH:
        return False
    alphas = sum(1 for ch in token if "a" <= ch <= "z")
    digits = sum(1 for ch in token if "0" <= ch <= "9")
    if alphas < 2 or digits < 2 or len(set(token)) < 7:
        return False
    if re.search(r"(.)\1{2,}", token):
        return False
    if re.search(r"[a-z]{5,}", token) or re.search(r"[0-9]{4,}", token):
        return False
    return True


def build_hosted_page_csp(html_content: str = "") -> str:
    """Build strict CSP allowing only exact SHA-256 hashes of inline executable scripts (no unsafe-inline/unsafe-eval)."""
    hashes: list[str] = []
    seen: set[str] = set()
    for match in _INLINE_SCRIPT_RE.finditer(html_content or ""):
        attrs, body = match.group(1), match.group(2)
        if _SCRIPT_SRC_ATTR_RE.search(attrs) or _SCRIPT_JSON_TYPE_RE.search(attrs):
            continue
        digest = base64.b64encode(hashlib.sha256(body.encode("utf-8")).digest()).decode("ascii")
        token = f"'sha256-{digest}'"
        if token not in seen:
            seen.add(token)
            hashes.append(token)
    script_src = " ".join(["'self'", *hashes]) if hashes else "'self'"
    return (
        "default-src 'self'; "
        f"script-src {script_src}; "
        "style-src 'self' 'unsafe-inline'; "
        "img-src 'self' data: https:; "
        "object-src 'none'; "
        "base-uri 'none'; "
        "frame-ancestors 'none'"
    )


HOSTED_PAGE_CSP = build_hosted_page_csp()


def _utc_now(now_ts: float | None = None) -> str:
    ts = time.time() if now_ts is None else now_ts
    return datetime.fromtimestamp(ts, tz=timezone.utc).isoformat(timespec="seconds")


def _default_hosting_policy() -> Policy:
    return Policy(blocks=PUBLIC_BLOCKS)


class HostingError(ValueError):
    """Structured hosting failure mapped directly to HTTP status codes."""

    def __init__(self, message: str, *, code: str, status_code: int):
        super().__init__(message)
        self.code = code
        self.status_code = status_code


class HostingPrivacyBlockedError(PrivacyError):
    """Raised when publishing hosted HTML fails TripWright's privacy scan; sensitive values are omitted."""

    def __init__(self, findings: list[tuple[int, str]]):
        self.findings = list(findings)
        categories = ", ".join(dict.fromkeys(cat for _, cat in self.findings))
        super().__init__(
            f"Hosted page publication blocked: {len(self.findings)} privacy finding(s) ({categories}); values omitted"
        )


def hash_passcode(passcode: str) -> str:
    """Hash a short-link passcode with salted scrypt (or PBKDF2-SHA256 fallback); plaintext is never stored."""
    if not isinstance(passcode, str) or not passcode:
        raise ValueError("Passcode must be a non-empty string")
    salt = secrets.token_bytes(16)
    secret_bytes = passcode.encode("utf-8")
    if hasattr(hashlib, "scrypt"):
        n, r, p = 16384, 8, 1
        digest = hashlib.scrypt(secret_bytes, salt=salt, n=n, r=r, p=p, dklen=32)
        return (
            f"scrypt${n}${r}${p}$"
            f"{base64.b64encode(salt).decode('ascii')}$"
            f"{base64.b64encode(digest).decode('ascii')}"
        )
    iterations = 200_000
    digest = hashlib.pbkdf2_hmac("sha256", secret_bytes, salt, iterations, dklen=32)
    return (
        f"pbkdf2_sha256${iterations}$"
        f"{base64.b64encode(salt).decode('ascii')}$"
        f"{base64.b64encode(digest).decode('ascii')}"
    )


def verify_passcode(passcode: str, encoded_hash: str) -> bool:
    """Constant-time passcode verification against an encoded scrypt or PBKDF2-SHA256 hash."""
    if not isinstance(passcode, str) or not passcode or not encoded_hash:
        return False
    parts = encoded_hash.split("$")
    secret_bytes = passcode.encode("utf-8")
    try:
        if parts[0] == "scrypt" and len(parts) == 6:
            n, r, p = int(parts[1]), int(parts[2]), int(parts[3])
            salt = base64.b64decode(parts[4].encode("ascii"))
            expected = base64.b64decode(parts[5].encode("ascii"))
            actual = hashlib.scrypt(secret_bytes, salt=salt, n=n, r=r, p=p, dklen=len(expected))
            return hmac.compare_digest(actual, expected)
        if parts[0] == "pbkdf2_sha256" and len(parts) == 4:
            iterations = int(parts[1])
            salt = base64.b64decode(parts[2].encode("ascii"))
            expected = base64.b64decode(parts[3].encode("ascii"))
            actual = hashlib.pbkdf2_hmac("sha256", secret_bytes, salt, iterations, dklen=len(expected))
            return hmac.compare_digest(actual, expected)
    except Exception:
        return False
    return False


def validate_slug(slug: str) -> str:
    """Validate short-link slug: only [a-z0-9-], length 1..40, no leading/trailing or consecutive hyphens."""
    if not isinstance(slug, str) or len(slug) > SLUG_MAX_LENGTH or "--" in slug or not _SLUG_RE.match(slug):
        raise HostingError(
            "Slug must match [a-z0-9-], be 1..40 chars, and not start/end with '-'",
            code="invalid_slug",
            status_code=400,
        )
    return slug


def normalize_slug_prefix(prefix: str) -> str:
    """Convert an arbitrary semantic hint (e.g. 'Vienna Climb!') into a clean [a-z0-9-] prefix."""
    cleaned = re.sub(r"[^a-z0-9]+", "-", (prefix or "").lower()).strip("-")
    cleaned = re.sub(r"-{2,}", "-", cleaned)
    return cleaned


def generate_slug(prefix: str = "", *, visibility: Visibility = "public", random_len: int | None = None) -> str:
    """Generate a memorable slug (<prefix>-<code>) with high entropy automatically enforced for unlisted links."""
    suffix_len = random_len if random_len is not None else (10 if visibility == "unlisted" else 4)
    if suffix_len < 4:
        raise ValueError("random_len must be at least 4")
    if visibility == "unlisted" and suffix_len < _UNLISTED_MIN_LENGTH:
        suffix_len = _UNLISTED_MIN_LENGTH
    suffix = ""
    for _ in range(64):
        cand = "".join(secrets.choice(_SLUG_ALPHABET) for _ in range(suffix_len))
        if visibility != "unlisted" or _is_high_entropy_unlisted_slug(cand):
            suffix = cand
            break
    if not suffix:
        suffix = "".join(secrets.choice(_SLUG_ALPHABET) for _ in range(suffix_len))
    norm_prefix = normalize_slug_prefix(prefix)
    if not norm_prefix:
        return suffix[:SLUG_MAX_LENGTH]
    max_prefix_len = SLUG_MAX_LENGTH - suffix_len - 1
    if max_prefix_len <= 0:
        return suffix[:SLUG_MAX_LENGTH]
    trimmed_prefix = norm_prefix[:max_prefix_len].rstrip("-")
    return f"{trimmed_prefix}-{suffix}" if trimmed_prefix else suffix


@dataclass(frozen=True)
class HostedPage:
    slug: str
    trip_id: str
    owner_user_id: str
    title: str
    html_content: str
    visibility: Visibility
    passcode_hash: str | None
    created_at: float
    expires_at: float | None = None
    revoked_at: float | None = None

    def is_expired(self, now_ts: float) -> bool:
        return self.expires_at is not None and now_ts >= self.expires_at

    def is_active(self, now_ts: float) -> bool:
        return self.revoked_at is None and not self.is_expired(now_ts)

    def metadata(self) -> dict[str, Any]:
        return {
            "slug": self.slug,
            "path": f"/t/{self.slug}",
            "trip_id": self.trip_id,
            "owner_user_id": self.owner_user_id,
            "title": self.title,
            "visibility": self.visibility,
            "has_passcode": self.passcode_hash is not None,
            "created_at": _utc_now(self.created_at),
            "expires_at": _utc_now(self.expires_at) if self.expires_at is not None else None,
            "revoked_at": _utc_now(self.revoked_at) if self.revoked_at is not None else None,
        }


class ShortLinkRegistry:
    """In-memory thread-safe registry for short-link hosted trip pages with privacy, passcode, expiry, and revocation."""

    def __init__(
        self,
        *,
        policy: Policy | None = None,
        clock: Callable[[], float] | None = None,
    ) -> None:
        self.policy = policy or _default_hosting_policy()
        self._clock = clock or time.time
        self._lock = threading.RLock()
        self._pages: dict[str, HostedPage] = {}
        self._passcode_failures: dict[str, list[float]] = {}

    def register(
        self,
        *,
        trip_id: str,
        owner_user_id: str,
        html_content: str,
        title: str = "",
        slug: str | None = None,
        prefix: str = "",
        visibility: Visibility = "public",
        passcode: str | None = None,
        expires_at: float | datetime | None = None,
        ttl_s: float | None = None,
    ) -> HostedPage:
        """Publish a privacy-scanned HTML page under a memorable short slug."""
        if visibility not in SUPPORTED_VISIBILITIES:
            raise HostingError(f"Unsupported visibility: {visibility}", code="invalid_visibility", status_code=400)
        if not isinstance(html_content, str) or not html_content.strip():
            raise HostingError("html_content must not be empty", code="empty_html", status_code=400)

        findings = scan_text(html_content, self.policy)
        if _SENSITIVE.search(html_content):
            findings.append((1, "credential"))
        if findings:
            raise HostingPrivacyBlockedError(findings)

        passcode_hash: str | None = None
        if visibility == "passcode":
            if not passcode:
                raise HostingError("Passcode is required when visibility is 'passcode'", code="passcode_required", status_code=400)
            passcode_hash = hash_passcode(passcode)

        now = self._clock()
        resolved_expires: float | None = None
        if isinstance(expires_at, datetime):
            resolved_expires = expires_at.timestamp()
        elif expires_at is not None:
            resolved_expires = float(expires_at)
        elif ttl_s is not None:
            if ttl_s <= 0:
                raise HostingError("ttl_s must be positive", code="invalid_ttl", status_code=400)
            resolved_expires = now + float(ttl_s)

        with self._lock:
            if slug is not None:
                chosen_slug = validate_slug(slug)
                if visibility == "unlisted" and not _is_high_entropy_unlisted_slug(chosen_slug):
                    raise HostingError(
                        f"Unlisted slug must be at least {_UNLISTED_MIN_LENGTH} characters with mixed letters/digits to resist enumeration",
                        code="weak_unlisted_slug",
                        status_code=400,
                    )
                if chosen_slug in self._pages:
                    raise HostingError("Short-link slug is already in use", code="slug_conflict", status_code=409)
            else:
                chosen_slug = ""
                for _ in range(32):
                    candidate = generate_slug(prefix or trip_id, visibility=visibility)
                    if candidate not in self._pages:
                        chosen_slug = candidate
                        break
                if not chosen_slug:
                    raise RuntimeError("Unable to allocate unique short-link slug")

            page = HostedPage(
                slug=chosen_slug,
                trip_id=trip_id,
                owner_user_id=owner_user_id,
                title=title or trip_id,
                html_content=html_content,
                visibility=visibility,
                passcode_hash=passcode_hash,
                created_at=now,
                expires_at=resolved_expires,
                revoked_at=None,
            )
            self._pages[chosen_slug] = page
            return page

    def get(self, slug: str) -> HostedPage | None:
        with self._lock:
            return self._pages.get(slug)

    def revoke(self, slug: str, *, owner_user_id: str | None = None) -> HostedPage:
        """Immediately revoke a short link so subsequent requests receive HTTP 410."""
        with self._lock:
            page = self._pages.get(slug)
            if page is None:
                raise HostingError("Short link not found", code="not_found", status_code=404)
            if owner_user_id is not None and page.owner_user_id != owner_user_id:
                raise HostingError("Not authorized to revoke this short link", code="forbidden", status_code=403)
            revoked = HostedPage(
                slug=page.slug,
                trip_id=page.trip_id,
                owner_user_id=page.owner_user_id,
                title=page.title,
                html_content=page.html_content,
                visibility=page.visibility,
                passcode_hash=page.passcode_hash,
                created_at=page.created_at,
                expires_at=page.expires_at,
                revoked_at=self._clock(),
            )
            self._pages[slug] = revoked
            return revoked

    def resolve(self, slug: str, *, passcode: str | None = None, now_ts: float | None = None) -> HostedPage:
        """Resolve an active short link enforcing slug syntax, revocation, expiry, and salted passcode check."""
        try:
            valid_slug = validate_slug(slug)
        except HostingError as exc:
            raise HostingError("Short link not found", code="not_found", status_code=404) from exc

        with self._lock:
            page = self._pages.get(valid_slug)
        if page is None:
            raise HostingError("Short link not found", code="not_found", status_code=404)
        now = self._clock() if now_ts is None else float(now_ts)
        if page.revoked_at is not None:
            raise HostingError("This trip link has been revoked", code="revoked", status_code=410)
        if page.is_expired(now):
            raise HostingError("This trip link has expired", code="expired", status_code=410)
        if page.visibility == "passcode":
            if not passcode:
                raise HostingError("Passcode is required", code="passcode_required", status_code=403)
            with self._lock:
                recent = [t for t in self._passcode_failures.get(valid_slug, []) if now - t < _PASSCODE_WINDOW_S]
                self._passcode_failures[valid_slug] = recent
                if len(recent) >= _PASSCODE_MAX_FAILURES:
                    raise HostingError(
                        "Too many failed passcode attempts; please wait before retrying",
                        code="passcode_rate_limited",
                        status_code=429,
                    )
            if not page.passcode_hash or not verify_passcode(passcode, page.passcode_hash):
                with self._lock:
                    self._passcode_failures.setdefault(valid_slug, []).append(now)
                raise HostingError("Invalid passcode", code="passcode_invalid", status_code=403)
            with self._lock:
                self._passcode_failures.pop(valid_slug, None)
        return page

    def list_by_owner(self, owner_user_id: str) -> list[HostedPage]:
        with self._lock:
            return [page for page in self._pages.values() if page.owner_user_id == owner_user_id]

    def reassign_owner(self, from_user_id: str, to_user_id: str) -> int:
        """Transfer ownership of hosted short links during Merge-on-Auth."""
        with self._lock:
            moved = 0
            for slug, page in list(self._pages.items()):
                if page.owner_user_id == from_user_id:
                    self._pages[slug] = HostedPage(
                        slug=page.slug,
                        trip_id=page.trip_id,
                        owner_user_id=to_user_id,
                        title=page.title,
                        html_content=page.html_content,
                        visibility=page.visibility,
                        passcode_hash=page.passcode_hash,
                        created_at=page.created_at,
                        expires_at=page.expires_at,
                        revoked_at=page.revoked_at,
                    )
                    moved += 1
            return moved

    def stats(self) -> dict[str, int]:
        now = self._clock()
        with self._lock:
            total = len(self._pages)
            active = sum(1 for page in self._pages.values() if page.is_active(now))
        return {"hosted_pages_total": total, "hosted_pages_active": active}


# --- Cloud Hosting Config & Starlette Route / App Factories ------------------------------


TripSummaryProvider = Callable[[str, str], dict[str, Any] | None]
OpsHealthProvider = Callable[[], dict[str, Any]]


WeChatCodeVerifier = Callable[[str], str]


@dataclass(frozen=True)
class CloudHostingConfig:
    """Configuration for official cloud routes mounted alongside self-hosted Starlette routes."""

    oauth: OAuthConfig = field(default_factory=OAuthConfig)
    telegram_bot_token: str | None = field(default=None, repr=False)
    telegram_max_age_s: int = 300
    admin_token: str | None = field(default=None, repr=False)
    wechat_code_verifier: WeChatCodeVerifier | None = None

    def resolve_admin_token(self) -> str | None:
        if self.admin_token is not None:
            return self.admin_token or None
        return os.environ.get("TRIPWRIGHT_ADMIN_TOKEN") or None

    def resolve_telegram_bot_token(self) -> str | None:
        if self.telegram_bot_token is not None:
            return self.telegram_bot_token or None
        return os.environ.get("TRIPWRIGHT_TELEGRAM_BOT_TOKEN") or None


_SENSITIVE = re.compile(r"twm_|(?:postgres(?:ql)?|rediss?)://|\b\d{6,}:[\w-]{25,}", re.I)


def _public_text(value: str) -> bool:
    return not _SENSITIVE.search(value) and not scan_text(value, _default_hosting_policy())


async def _preview_body(request: Request) -> dict:
    data = bytearray()
    async for chunk in request.stream():
        if len(data) + len(chunk) > 65536:
            raise AuthError("Payload too large", code="payload_too_large", status_code=413)
        data.extend(chunk)
    try:
        body = json.loads(data)
        if isinstance(body, dict):
            return body
    except (ValueError, RecursionError):
        pass
    raise AuthError("Invalid request", code="invalid_json", status_code=400)


def _safe_metrics(metrics: dict) -> dict:
    # Operators can supply extra metrics. Do not copy connection settings or diagnostics.
    return {key: value for key, value in metrics.items()
            if isinstance(key, str) and re.fullmatch(r"[a-z][a-z0-9_]{0,63}", key)
            and not re.search(r"secret|url|token|key|password|dsn|credential", key)
            and (isinstance(value, (bool, float, int)) or
                 (key in {"backend", "db_backend", "server_version", "status"}
                  and re.fullmatch(r"[a-zA-Z0-9._-]{1,32}", str(value)) and _public_text(str(value))))}


async def _read_json_object(request: Request) -> dict[str, Any]:
    try:
        body = await request.json()
    except Exception as exc:
        raise AuthError("Request body must be valid JSON", code="invalid_json", status_code=400) from exc
    if not isinstance(body, dict):
        raise AuthError("Request JSON body must be an object", code="invalid_json", status_code=400)
    return body


def _authenticate_request(
    request: Request,
    auth: UnifiedAuthService,
    *,
    required_scopes: tuple[str, ...] = (),
    oauth_login: Any | None = None,
) -> tuple[TokenClaims | None, Response | None]:
    if oauth_login is not None:
        claims, err = oauth_login.authenticate_request(request, required_scopes=required_scopes)
        if err is not None:
            return None, err
        if claims is not None:
            return claims, None
    token = extract_bearer_token(request)
    metadata_url = auth.oauth_config.resource_metadata_url
    scope_str = " ".join(auth.oauth_config.scopes_supported)
    if not token:
        return None, unauthorized_response(
            metadata_url,
            detail="Missing Bearer access token",
            code="missing_token",
            scope=scope_str,
            error="invalid_token",
        )
    try:
        claims = auth.verify_access_token(
            token,
            expected_resource=auth.oauth_config.normalized_resource,
            required_scopes=required_scopes,
        )
        return claims, None
    except AuthError as exc:
        if exc.status_code == 401:
            return None, unauthorized_response(
                metadata_url,
                detail=str(exc),
                code=exc.code,
                scope=scope_str,
                error=exc.code,
            )
        return None, JSONResponse({"error": exc.code, "detail": str(exc)}, status_code=exc.status_code)


def _hosted_page_headers(visibility: Visibility, html_content: str = "") -> dict[str, str]:
    cache_control = "private, no-store" if visibility in ("unlisted", "passcode") else "no-cache"
    return {
        "Content-Security-Policy": build_hosted_page_csp(html_content),
        "X-Content-Type-Options": "nosniff",
        "Referrer-Policy": "no-referrer",
        "X-Robots-Tag": "noindex, nofollow",
        "Cache-Control": cache_control,
    }


def public_page(content: str) -> HTMLResponse:
    return HTMLResponse(content, headers=_hosted_page_headers("public", content))


def private_page(content: str, status_code: int = 200) -> HTMLResponse:
    # same-origin, not no-referrer: a form post from a no-referrer page carries "Origin: null" and would be refused.
    return HTMLResponse(content, status_code, headers={**_hosted_page_headers("passcode", content), "Referrer-Policy": "same-origin"})


def _ensure_merge_hooks(auth: UnifiedAuthService, registry: ShortLinkRegistry, bridge: CopyBridge) -> None:
    existing = getattr(auth, "_merge_hooks", [])
    if registry.reassign_owner not in existing:
        auth.register_merge_hook(registry.reassign_owner)
    if bridge.reassign_owner not in existing:
        auth.register_merge_hook(bridge.reassign_owner)


def build_cloud_routes(
    config: CloudHostingConfig | None = None,
    *,
    auth: UnifiedAuthService | None = None,
    registry: ShortLinkRegistry | None = None,
    bridge: CopyBridge | None = None,
    trip_summary_provider: TripSummaryProvider | None = None,
    ops_health_provider: OpsHealthProvider | None = None,
    magic_delivery: MagicDeliveryPort | None = None,
    expose_token_in_staging: bool = False,
    rate_limiter: RateLimiterPort | None = None,
    storage_port: StoragePort | None = None,
    db_monitor: DatabaseMonitor | None = None,
    guidance_router: GuidanceRouter | None = None,
    model_router: ModelRouter | None = None,
    daily_cap_usd: float = 2.0,
    web_shell_dist: Path | None = None,
    canvas_catalog: dict[str, CompiledPage] | None = None,
    passcode_form: bool = False,
    require_anonymous_proof: bool = True,
    landing_html: Mapping[str, str] | None = None,
    trip_meta: dict[str, Any] | None = None,
    oauth_login: Any | None = None,
    trip_workspace: Any | None = None,
    require_login: bool = False,
) -> list[Route]:
    """Build the cloud web and API routes. The app factory adds the managed MCP transport."""
    cfg = config or CloudHostingConfig()
    auth_service = auth or UnifiedAuthService(oauth_config=cfg.oauth)
    link_registry = registry or ShortLinkRegistry()
    copy_bridge = bridge or CopyBridge()
    _ensure_merge_hooks(auth_service, link_registry, copy_bridge)

    catalog = canvas_catalog if canvas_catalog is not None else {}
    monitor = db_monitor or (DatabaseMonitor(storage_port) if storage_port is not None else None)
    limiter = rate_limiter or InMemoryRateLimiter()
    mcp_url = auth_service.oauth_config.normalized_resource

    def limited(endpoint, limit=60):
        @wraps(endpoint)
        async def handler(request):
            ip = request.client.host if request.client else "unknown"
            blocked = await quota(endpoint.__name__, ip, limit)
            if blocked is not None:
                return readable(request, blocked)
            return await endpoint(request)
        return handler

    async def quota(route, identity, limit):
        try:
            result = await run_in_threadpool(limiter.check_and_consume, f"{route}:{identity}",
                                             limit=limit, window_seconds=60)
        except Exception:
            return JSONResponse({"error": "quota_unavailable"}, 503)
        if not result.allowed:
            return JSONResponse({"error": "rate_limited"}, 429,
                                headers={"Retry-After": str(result.reset_after_seconds)})

    def readable(request: Request, response: Response) -> Response:
        """The same refusal as a page when a person's browser asked for one; programs keep the JSON."""
        if "text/html" not in request.headers.get("accept", ""):
            return response
        return private_page(pages.render_error(frame(request, path="/"), response.status_code), response.status_code)

    def frame(request: Request, *, user_name: str | None = None, path: str | None = None) -> pages.Frame:
        return pages.Frame(lang=negotiate(request), switch=switch_links(request, path=path), user_name=user_name,
                           can_sign_in=oauth_login is not None)

    def signed_in_name(request: Request) -> str | None:
        """Who is reading a page that anyone may read."""
        if oauth_login is None:
            return None
        claims, _ = oauth_login.authenticate_request(request)
        user = auth_service.store.get_user(claims.user_id) if claims else None
        return user.display_name if user else None

    def _login_redirect(request: Request) -> Response:
        next_target = request.url.path + (f"?{request.url.query}" if request.url.query else "")
        return RedirectResponse(f"/auth/login?{urlencode({'next': next_target})}", status_code=303,
                                headers={"Cache-Control": "private, no-store", "X-Robots-Tag": "noindex, nofollow"})

    def _require_workspace_user(request: Request, *, required_scopes: tuple[str, ...] = (), html_redirect: bool = False):
        if oauth_login is not None and request.method in ("POST", "PUT", "PATCH", "DELETE"):
            csrf_err = oauth_login.check_same_origin(request)
            if csrf_err is not None:
                return None, csrf_err
        claims, err = _authenticate_request(request, auth_service, required_scopes=required_scopes, oauth_login=oauth_login)
        if err is not None:
            if html_redirect and err.status_code == 401:
                return None, _login_redirect(request)
            err.headers["Cache-Control"] = "private, no-store"
            err.headers["X-Robots-Tag"] = "noindex, nofollow"
            err.headers["Referrer-Policy"] = "no-referrer"
            return None, err
        assert claims is not None
        if require_login and claims.provider == "anonymous":
            if html_redirect:
                return None, _login_redirect(request)
            return None, JSONResponse(
                {"error": "login_required", "detail": "Signed-in account required"},
                status_code=401,
                headers={"Cache-Control": "private, no-store", "X-Robots-Tag": "noindex, nofollow"},
            )
        return claims, None

    async def root(request):
        if require_login and trip_workspace is not None:
            claims, err = _require_workspace_user(request, required_scopes=("trip:read",))
            user = auth_service.store.get_user(claims.user_id) if claims else None
            if user is not None:
                trips = await run_in_threadpool(trip_workspace.list_trips, claims.user_id)
                return private_page(pages.render_dashboard(frame(request, user_name=user.display_name), trips))
            if err is not None and err.status_code != 401:
                return readable(request, err)
        if landing_html is not None:
            return public_page(landing_html[negotiate(request)])
        demos = [("/t/" + page.slug, page.title) for page in published()]
        demos += [("/t/" + page.slug, page.title) for page in catalog.values() if _needs_passcode(page, link_registry)]
        return public_page(pages.render_home(frame(request), mcp_url=mcp_url, demos=demos))

    async def example(request):
        return public_page(pages.render_example(frame(request, user_name=signed_in_name(request))))

    async def connect(request):
        return public_page(pages.render_connect(frame(request, user_name=signed_in_name(request)), mcp_url=mcp_url))

    async def shell(request):
        if require_login and oauth_login is not None:
            claims, err = _require_workspace_user(request, required_scopes=("trip:read",), html_redirect=True)
            if err is not None:
                return err
            requested_trip = request.query_params.get("trip")
            if trip_workspace is not None and requested_trip:
                if trip_workspace.index.get(claims.user_id, requested_trip) is not None:
                    await run_in_threadpool(trip_workspace.index.set_active, claims.user_id, requested_trip)
        base = web_shell_dist.resolve()
        path = (base / request.path_params.get("path", "")).resolve()
        if not path.is_relative_to(base):
            return PlainTextResponse("Not found", 404)
        if not path.is_file():
            path = (base / "index.html").resolve()
        if not path.is_relative_to(base):
            return PlainTextResponse("Not found", 404)
        headers = {"X-Content-Type-Options": "nosniff"}
        if require_login:
            headers.update({"Cache-Control": "private, no-store", "X-Robots-Tag": "noindex, nofollow"})
        return FileResponse(path, headers=headers)

    async def magic_start(request):
        if magic_delivery is None:
            return JSONResponse({"error": "delivery_unavailable"}, 503)
        try:
            body = await _preview_body(request)
        except AuthError:
            return JSONResponse({"error": "invalid_json"}, 400)
        email = str(body.get("email") or "").strip().lower()
        if len(email) > 254 or not re.fullmatch(r"[a-z0-9._%+-]+@[a-z0-9.-]+\.[a-z]{2,}", email):
            return JSONResponse({"error": "invalid_email"}, 400)
        ttl = 600
        token = auth_service.issue_magic_token(email, ttl_s=ttl)
        url = auth_service.oauth_config.normalized_issuer + "/app/#magic_token=" + token
        try:
            receipt = await run_in_threadpool(magic_delivery.deliver, email, url, token, expires_in_seconds=ttl)
            if not receipt["delivered"]:
                raise RuntimeError
            channel = receipt["channel"]
            if not re.fullmatch(r"[a-z][a-z0-9_]{0,31}", channel) or not _public_text(channel):
                raise ValueError
        except Exception:
            try:
                auth_service.consume_magic_token(token)
            except AuthError:
                pass  # The proof already expired or was consumed.
            return JSONResponse({"error": "delivery_failed"}, 502)
        result = dict(ok=True, delivered=True, channel=channel, expires_in_seconds=ttl)
        if expose_token_in_staging and isinstance(magic_delivery, StagingInboxDelivery):
            result["staging_delivery_hint"] = {"magic_url": url, "magic_token": token}
        return JSONResponse(result, headers={"Cache-Control": "no-store"})

    async def magic_verify(request):
        try:
            body = await _preview_body(request)
            address = auth_service.consume_magic_token(body.get("magic_token") or body.get("token"))
            user = auth_service.authenticate_identity("web_magic", address)
            access = auth_service.issue_access_token(user.user_id, provider="web_magic",
                                                     scopes=auth_service.oauth_config.scopes_supported)
        except AuthError as exc:
            return JSONResponse({"error": exc.code}, exc.status_code)
        return JSONResponse(dict(user=user.to_dict(), access_token=access, token_type="Bearer",
                                 expires_in=auth_service.token_ttl_s), headers={"Cache-Control": "no-store"})

    def published():
        return [page for page in catalog.values() if _public_page(page, link_registry)]

    async def canvases(request):
        if trip_workspace is not None:
            from tripwright.platform.oauth_login import private_headers
            from tripwright.platform.trip_workspace import WorkspaceError

            claims, err = _require_workspace_user(request, required_scopes=("trip:read",))
            if err is not None:
                return err
            try:
                data = await run_in_threadpool(
                    trip_workspace.list_canvases_api, claims.user_id, request.query_params.get("trip") or None
                )
            except WorkspaceError as exc:
                return JSONResponse({"error": exc.code, "detail": str(exc)}, status_code=exc.status_code,
                                    headers=private_headers())
            return JSONResponse({**data, "signed_in": True}, headers=private_headers())
        result = {"canvases": [_canvas(page) for page in published()]}
        if trip_meta is not None:
            result["trip_meta"] = trip_meta
        return JSONResponse(result)

    async def canvas_detail(request):
        if trip_workspace is not None:
            from tripwright.platform.oauth_login import private_headers
            from tripwright.platform.trip_workspace import WorkspaceError

            claims, err = _require_workspace_user(request, required_scopes=("trip:read",))
            if err is not None:
                return err
            try:
                data = await run_in_threadpool(
                    trip_workspace.get_canvas_api,
                    claims.user_id,
                    request.path_params["slug"],
                    request.query_params.get("trip") or None,
                )
            except WorkspaceError as exc:
                return JSONResponse({"error": exc.code, "detail": str(exc)}, status_code=exc.status_code,
                                    headers=private_headers())
            if data is None:
                return JSONResponse({"error": "not_found"}, status_code=404, headers=private_headers())
            return JSONResponse(data, headers=private_headers())
        page = catalog.get(request.path_params["slug"])
        if not page or not _public_page(page, link_registry):
            return JSONResponse({"error": "not_found"}, 404)
        return JSONResponse(_canvas(page, detail=True))

    async def compile_preview(request):
        try:
            body = await _preview_body(request)
        except AuthError as exc:
            if exc.status_code == 413:
                return JSONResponse({"error": exc.code}, 413)
            return _refused()
        # Never accept a client-supplied price ledger or hydrate from unpublished drafts.
        pages = published()
        ledger = pages[0].render_ir["state"]["_ledger"] if pages else {}
        return await run_in_threadpool(_compile, body, ledger)

    async def inspect_guidance(request):
        return JSONResponse(_guidance(guidance_router, request.query_params.get("topic", "")[:512]))

    async def chat_preview(request):
        try:
            body = await _preview_body(request)
        except AuthError:
            return JSONResponse({"error": "invalid_json"}, 400)
        message = body.get("message")
        if (not isinstance(message, str) or not message.strip() or len(message) > 1024
                or _SENSITIVE.search(message)):
            return JSONResponse({"error": "invalid_message"}, 422)
        guidance = _guidance(guidance_router, message)
        pages = published()
        if guidance.get("topic_key") == "outdoor_climbing":
            pages.sort(key=lambda page: page.kind != "topic")
        elif "证据" in message:
            pages.sort(key=lambda page: page.kind != "graph")
        path = "/t/" + pages[0].slug if pages else None
        summary = (pages[0].render_ir.get("summary") or pages[0].title)["zh"] if pages else "暂无公开行程。"
        context = dict(summary=summary, cards=guidance["cards"], hosted_path=path)
        live = (body.get("use_live_llm") is True and model_router is not None
                and any(p.configured() for p in model_router.providers.values()))
        if live:
            claims, error = _authenticate_request(request, auth_service, required_scopes=("trip:write",))
            if error is not None:
                return error
            if expose_token_in_staging and claims.provider == "web_magic":
                return JSONResponse({"error": "verified_identity_required"}, 403)
            blocked = await quota("live", claims.user_id, 5)
            if blocked is not None:
                return blocked
        # Reserve a conservative upper bound for a bounded fast-tier request before dispatch.
        day = datetime.now(timezone.utc).date().isoformat()
        reserved = 0.02 if live else 0
        try:
            allowed, _ = await run_in_threadpool(limiter.record_daily_spend, day, reserved,
                                                 daily_cap_usd=daily_cap_usd)
        except Exception:
            return JSONResponse({"error": "quota_unavailable"}, 503)
        if not allowed:
            return JSONResponse({"error": "daily_cap"}, 429)
        if not live:
            return JSONResponse(dict(mode="deterministic", reply=summary + (" " + path if path else ""),
                                     cost_usd=0, **context))
        actual = reserved
        try:
            answer = await model_router.complete(
                tier="fast", messages=[{"role": "user", "content": message}], user_id=claims.user_id,
                system_prefix="Use this fictional trip summary: " + summary[:512], max_output_tokens=384)
            actual = answer.cost_usd
        except BudgetExceededError:
            actual = 0
            return JSONResponse({"error": "daily_cap"}, 429)
        except Exception:
            return JSONResponse({"error": "model_unavailable"}, 503)
        finally:
            # Release unused reservations on backends supporting settlement.
            refund = getattr(limiter, "refund_daily_spend", None)
            if refund and actual < reserved:
                try:
                    await run_in_threadpool(refund, day, reserved - actual)
                except Exception:
                    pass  # Keep the full reservation if settlement is unavailable.
        reply = answer.text
        for provider in model_router.providers.values():
            key = getattr(provider, "api_key", None)
            if key:
                reply = reply.replace(key, "[redacted]")
        if not _public_text(reply):
            reply = "[redacted]"
        return JSONResponse(dict(mode="live", reply=reply, tier="fast", cost_usd=answer.cost_usd,
                                 provider=answer.provider if answer.provider in model_router.providers else "other",
                                 cache_creation_input_tokens=answer.cache_creation_input_tokens,
                                 cache_read_input_tokens=answer.cache_read_input_tokens, **context),
                            headers={"Cache-Control": "no-store"})

    async def serve_short_link(request: Request) -> Response:
        slug = request.path_params["slug"]
        if trip_workspace is not None and require_login:
            from tripwright.platform.trip_workspace import WorkspaceError

            wants_json = "application/json" in request.headers.get("accept", "") and "text/html" not in request.headers.get("accept", "")
            claims, err = _require_workspace_user(request, required_scopes=("trip:read",), html_redirect=not wants_json)
            if err is not None:
                return err
            try:
                rendered_html = await run_in_threadpool(
                    trip_workspace.render_canvas_html,
                    claims.user_id,
                    slug,
                    request.query_params.get("trip") or None,
                )
            except WorkspaceError as exc:
                return readable(request, JSONResponse({"error": exc.code, "detail": str(exc)}, status_code=exc.status_code,
                                                      headers={"Cache-Control": "private, no-store", "X-Robots-Tag": "noindex, nofollow"}))
            if rendered_html is None:
                return readable(request, JSONResponse({"error": "not_found"}, status_code=404,
                                                      headers={"Cache-Control": "private, no-store", "X-Robots-Tag": "noindex, nofollow"}))
            return private_page(with_language(rendered_html, negotiate(request)))
        passcode = request.headers.get("x-tripwright-passcode") or request.query_params.get("passcode")
        if request.method == "POST":
            form = dict(parse_qsl((await request.body()).decode("utf-8", "replace")))
            passcode = form.get("passcode")
        try:
            page = await run_in_threadpool(link_registry.resolve, slug, passcode=passcode)
        except HostingError as exc:
            if passcode_form and exc.code == "passcode_required" and request.method == "GET":
                return private_page(pages.render_share_passcode(frame(request)))
            return readable(request, JSONResponse(
                {"error": exc.code, "detail": str(exc)},
                status_code=exc.status_code,
                headers={"Cache-Control": "no-store", "X-Robots-Tag": "noindex, nofollow"},
            ))
        content = with_language(page.html_content, negotiate(request))
        return HTMLResponse(content, status_code=200, headers=_hosted_page_headers(page.visibility, content))

    async def auth_telegram(request: Request) -> Response:
        bot_token = cfg.resolve_telegram_bot_token()
        if not bot_token:
            return JSONResponse({"error": "telegram_auth_not_configured"}, status_code=503)
        try:
            body = await _read_json_object(request)
            init_data = str(body.get("init_data") or "")
            anon_user_id = str(body["anon_user_id"]) if body.get("anon_user_id") else None
            anon_session_token = str(body["anon_session_token"]) if body.get("anon_session_token") else None
            user, verified = auth_service.authenticate_telegram(
                init_data,
                bot_token,
                max_age_s=cfg.telegram_max_age_s,
                anon_user_id=anon_user_id,
                anon_session_token=anon_session_token,
                require_proof=require_anonymous_proof,
            )
            access_token = auth_service.issue_access_token(
                user.user_id,
                provider="telegram",
                scopes=auth_service.oauth_config.scopes_supported,
            )
        except AuthError as exc:
            return JSONResponse({"error": exc.code, "detail": str(exc)}, status_code=exc.status_code)
        return JSONResponse(
            {
                "user": user.to_dict(),
                "access_token": access_token,
                "token_type": "Bearer",
                "expires_in": auth_service.token_ttl_s,
                "merge_result": verified.get("merge_result"),
            },
            status_code=200,
            headers={"Cache-Control": "no-store"},
        )

    async def auth_issue_link_code(request: Request) -> Response:
        claims, error_response = _authenticate_request(request, auth_service, required_scopes=("trip:write",))
        if error_response is not None:
            return error_response
        assert claims is not None
        try:
            record = auth_service.issue_link_code(claims.user_id, issuer_scopes=claims.scopes)
        except AuthError as exc:
            return JSONResponse({"error": exc.code, "detail": str(exc)}, status_code=exc.status_code)
        return JSONResponse(
            {
                "code": record.code,
                "user_id": record.user_id,
                "expires_at": int(record.expires_at),
                "ttl_s": int(record.expires_at - record.created_at),
            },
            status_code=201,
            headers={"Cache-Control": "no-store"},
        )

    async def auth_claim_link_code(request: Request) -> Response:
        try:
            body = await _read_json_object(request)
            code = str(body.get("code") or "")
            requested_provider = str(body.get("provider") or "").strip()
            bearer = extract_bearer_token(request)

            provider = ""
            external_id = ""
            caller_scopes: tuple[str, ...] | None = None

            if bearer:
                secondary_claims = auth_service.verify_access_token(
                    bearer,
                    expected_resource=auth_service.oauth_config.normalized_resource,
                    required_scopes=("trip:write",),
                )
                caller_scopes = secondary_claims.scopes
                identities = auth_service.list_identities(secondary_claims.user_id)
                if requested_provider:
                    matched = [ident for ident in identities if ident.provider == requested_provider]
                    if not matched:
                        raise AuthError(
                            "Authenticated caller does not hold the requested provider identity",
                            code="identity_proof_required",
                            status_code=401,
                        )
                    provider, external_id = matched[0].provider, matched[0].external_id
                else:
                    if not identities:
                        raise AuthError("No identity attached to caller token", code="invalid_identity", status_code=400)
                    provider, external_id = identities[0].provider, identities[0].external_id
            elif requested_provider == "telegram":
                bot_token = cfg.resolve_telegram_bot_token()
                if not bot_token:
                    return JSONResponse({"error": "telegram_auth_not_configured"}, status_code=503)
                if not body.get("init_data"):
                    raise AuthError(
                        "Telegram link claim requires signed init_data",
                        code="invalid_init_data",
                        status_code=401,
                    )
                verified = verify_telegram_init_data(
                    str(body["init_data"]),
                    bot_token,
                    max_age_s=cfg.telegram_max_age_s,
                    now_ts=int(auth_service.now()),
                )
                external_id = str(verified.get("telegram_user_id") or "")
                if not external_id:
                    raise AuthError("Telegram init_data missing user.id", code="invalid_init_data", status_code=401)
                provider = "telegram"
            elif requested_provider == "wechat":
                js_code = str(body.get("js_code") or "").strip()
                if not js_code:
                    raise AuthError(
                        "WeChat link claim requires verified js_code or an authenticated Bearer token",
                        code="identity_proof_required",
                        status_code=401,
                    )
                if cfg.wechat_code_verifier is None:
                    return JSONResponse({"error": "wechat_auth_not_configured"}, status_code=503)
                verified_openid = str(cfg.wechat_code_verifier(js_code) or "").strip()
                if not verified_openid:
                    raise AuthError("Invalid WeChat js_code", code="invalid_wechat_code", status_code=401)
                provider = "wechat"
                external_id = verified_openid
            elif requested_provider == "web_magic":
                magic_token = str(body.get("magic_token") or "").strip()
                if not magic_token:
                    raise AuthError(
                        "web_magic link claim requires a verified magic_token or Bearer token",
                        code="identity_proof_required",
                        status_code=401,
                    )
                provider = "web_magic"
                external_id = auth_service.consume_magic_token(magic_token)
            else:
                raise AuthError(
                    "Link claim requires cryptographic ownership proof (Bearer token, signed Telegram init_data, verified WeChat js_code, or magic_token)",
                    code="identity_proof_required",
                    status_code=401,
                )

            normalized_code = re.sub(r"[\s-]+", "", code or "").upper()
            link_preview = auth_service.store.get_link_code(normalized_code) if normalized_code else None
            issuer_scope_cap = (
                link_preview.issuer_scopes
                if link_preview is not None
                else auth_service.oauth_config.scopes_supported
            )
            granted_scopes = (
                auth_service.intersect_scopes(issuer_scope_cap, caller_scopes)
                if caller_scopes is not None
                else auth_service.intersect_scopes(issuer_scope_cap)
            )
            user, merge_result = auth_service.claim_link_code(code, provider=provider, external_id=external_id)
            access_token = auth_service.issue_access_token(
                user.user_id,
                provider=provider,
                scopes=granted_scopes,
            )
        except AuthError as exc:
            return JSONResponse({"error": exc.code, "detail": str(exc)}, status_code=exc.status_code)

        return JSONResponse(
            {
                "user": user.to_dict(),
                "access_token": access_token,
                "token_type": "Bearer",
                "expires_in": auth_service.token_ttl_s,
                "identities": [ident.to_dict() for ident in auth_service.list_identities(user.user_id)],
                "merge_result": merge_result.to_dict() if merge_result else None,
            },
            status_code=200,
            headers={"Cache-Control": "no-store"},
        )

    async def auth_anonymous(request: Request) -> Response:
        try:
            raw = await request.body()
            body = json.loads(raw.decode("utf-8")) if raw else {}
            if not isinstance(body, dict):
                body = {}
        except Exception:
            body = {}
        display_name = str(body.get("display_name") or "Guest").strip()[:64] or "Guest"
        session = auth_service.create_anonymous_session(display_name=display_name)
        return JSONResponse(
            {
                "user": session["user"],
                "access_token": session["access_token"],
                "anon_session_token": session["anon_session_token"],
                "token_type": "Bearer",
                "expires_in": auth_service.token_ttl_s,
            },
            status_code=200,
            headers={"Cache-Control": "no-store"},
        )

    async def auth_merge_anonymous(request: Request) -> Response:
        claims, error_response = _authenticate_request(request, auth_service, required_scopes=("trip:write",))
        if error_response is not None:
            return error_response
        assert claims is not None
        try:
            body = await _read_json_object(request)
            anon_user_id = str(body.get("anon_user_id") or "").strip()
            if not anon_user_id:
                raise AuthError("anon_user_id is required", code="invalid_request", status_code=400)
            anon_session_token = str(body["anon_session_token"]) if body.get("anon_session_token") else None
            result = auth_service.merge_anonymous(
                anon_user_id,
                claims.user_id,
                anon_session_token=anon_session_token,
                require_proof=require_anonymous_proof,
            )
        except AuthError as exc:
            return JSONResponse({"error": exc.code, "detail": str(exc)}, status_code=exc.status_code)
        return JSONResponse(result.to_dict(), status_code=200, headers={"Cache-Control": "no-store"})

    async def oauth_register(request: Request) -> Response:
        try:
            body = await _read_json_object(request)
            redirect_uris = body.get("redirect_uris")
            if not isinstance(redirect_uris, list):
                raise AuthError("redirect_uris must be a JSON array", code="invalid_client_metadata", status_code=400)
            client = auth_service.register_client(
                client_name=str(body.get("client_name") or "MCP Client"),
                redirect_uris=[str(u) for u in redirect_uris],
                grant_types=tuple(body["grant_types"]) if isinstance(body.get("grant_types"), list) else ("authorization_code", "refresh_token"),
                response_types=tuple(body["response_types"]) if isinstance(body.get("response_types"), list) else ("code",),
                token_endpoint_auth_method=str(body.get("token_endpoint_auth_method") or "none"),
            )
        except AuthError as exc:
            return JSONResponse(
                {"error": exc.code, "error_description": str(exc)},
                status_code=exc.status_code,
                headers={"Cache-Control": "no-store"},
            )
        return JSONResponse(client.to_dict(), status_code=201, headers={"Cache-Control": "no-store"})

    def _render_oauth_consent_html(
        *,
        client_name: str,
        client_id: str,
        redirect_uri: str,
        code_challenge: str,
        code_challenge_method: str,
        resource: str,
        state: str,
        scopes: tuple[str, ...],
        error_msg: str = "",
    ) -> str:
        e = _html.escape
        scope_items = "".join(f"<li><code>{e(sc)}</code></li>" for sc in scopes)
        err_html = f'<p role="alert" style="color:#b42318;background:#fef3f2;padding:10px 12px;border-radius:8px;border:1px solid #fecdca">{e(error_msg)}</p>' if error_msg else ""
        return (
            "<!doctype html><html lang='en'><head><meta charset='utf-8'>"
            "<meta name='viewport' content='width=device-width,initial-scale=1'>"
            "<title>Sign in &amp; Authorize · TripWright Cloud</title>"
            "<style>body{font-family:system-ui,-apple-system,sans-serif;background:#f8f9fa;color:#111827;margin:0;padding:24px}"
            ".card{max-width:460px;margin:40px auto;background:#fff;border:1px solid #e5e7eb;border-radius:14px;padding:28px;box-shadow:0 4px 20px rgba(0,0,0,.04)}"
            "h1{font-size:20px;margin:0 0 8px}p{font-size:14px;color:#4b5563;line-height:1.5}"
            "ul{padding-left:18px;font-size:14px;margin:10px 0 18px}label{display:block;font-size:13px;font-weight:600;margin:12px 0 6px}"
            "input[type=text],input[type=password]{width:100%;box-sizing:border-box;padding:10px 12px;border:1px solid #d1d5db;border-radius:8px;font-size:14px}"
            ".actions{display:flex;gap:10px;margin-top:20px}button{flex:1;padding:10px 14px;border-radius:8px;font-size:14px;font-weight:600;cursor:pointer;border:1px solid #d1d5db;background:#fff}"
            "button.primary{background:#0f766e;color:#fff;border-color:#0f766e}</style></head><body><main class='card'>"
            f"<h1>Authorize {e(client_name)}</h1>"
            f"<p>Client <code>{e(client_id)}</code> is requesting access to <code>{e(resource)}</code> with these scopes:</p>"
            f"<ul>{scope_items}</ul>{err_html}"
            "<form method='post' action='/oauth/authorize'>"
            f"<input type='hidden' name='response_type' value='code'>"
            f"<input type='hidden' name='client_id' value='{e(client_id)}'>"
            f"<input type='hidden' name='redirect_uri' value='{e(redirect_uri)}'>"
            f"<input type='hidden' name='code_challenge' value='{e(code_challenge)}'>"
            f"<input type='hidden' name='code_challenge_method' value='{e(code_challenge_method)}'>"
            f"<input type='hidden' name='resource' value='{e(resource)}'>"
            f"<input type='hidden' name='state' value='{e(state)}'>"
            f"<input type='hidden' name='scope' value='{e(' '.join(scopes))}'>"
            "<label for='magic_token'>One-time sign-in token (web_magic)</label>"
            "<input id='magic_token' name='magic_token' type='password' autocomplete='one-time-code'>"
            "<label for='session_token'>Or existing TripWright session Bearer token</label>"
            "<input id='session_token' name='session_token' type='password' autocomplete='off' placeholder='Optional if using magic token'>"
            "<div class='actions'>"
            "<button type='submit' name='action' value='approve' class='primary'>Sign in &amp; Approve</button>"
            "<button type='submit' name='action' value='deny'>Deny</button>"
            "</div></form></main></body></html>"
        )

    def _validate_oauth_client_and_redirect(client_id: str, redirect_uri: str) -> tuple[str, Response | None]:
        if not client_id:
            return "", JSONResponse(
                {"error": "invalid_client", "error_description": "Missing client_id"},
                status_code=400,
                headers={"Cache-Control": "no-store"},
            )
        reg_client = auth_service.get_registered_client(client_id)
        if reg_client is not None:
            if redirect_uri not in reg_client.redirect_uris:
                return "", JSONResponse(
                    {"error": "invalid_redirect_uri", "error_description": "redirect_uri is not registered for this client"},
                    status_code=400,
                    headers={"Cache-Control": "no-store"},
                )
            return reg_client.client_name, None
        # Allow MCP Client ID Metadata Documents (https:// URL client_id) only with validated same-host or loopback redirect.
        parsed_cid = urlparse(client_id)
        if parsed_cid.scheme.lower() != "https" or not parsed_cid.hostname or not parsed_cid.path or parsed_cid.path == "/":
            return "", JSONResponse(
                {"error": "invalid_client", "error_description": "Client is not registered and client_id is not a valid HTTPS metadata document URL"},
                status_code=400,
                headers={"Cache-Control": "no-store"},
            )
        try:
            _validate_redirect_uri(redirect_uri)
        except AuthError as exc:
            return "", JSONResponse(
                {"error": exc.code, "error_description": str(exc)},
                status_code=exc.status_code,
                headers={"Cache-Control": "no-store"},
            )
        parsed_redir = urlparse(redirect_uri)
        redir_host = (parsed_redir.hostname or "").lower()
        is_loopback = parsed_redir.scheme.lower() == "http" and redir_host in ("127.0.0.1", "localhost", "::1")
        is_same_host = parsed_redir.scheme.lower() == "https" and redir_host == parsed_cid.hostname.lower()
        if not (is_loopback or is_same_host):
            return "", JSONResponse(
                {"error": "invalid_redirect_uri", "error_description": "redirect_uri host must match HTTPS client_id metadata host or loopback"},
                status_code=400,
                headers={"Cache-Control": "no-store"},
            )
        return parsed_cid.hostname, None

    async def oauth_authorize(request: Request) -> Response:
        if request.method == "POST":
            content_type = request.headers.get("content-type", "")
            if "application/json" in content_type:
                try:
                    params = await _read_json_object(request)
                except AuthError as exc:
                    return JSONResponse({"error": exc.code, "error_description": str(exc)}, status_code=exc.status_code)
            else:
                form = await request.form()
                params = {key: str(val) for key, val in form.items()}
        else:
            params = dict(request.query_params)

        response_type = str(params.get("response_type") or "")
        client_id = str(params.get("client_id") or "").strip()
        redirect_uri = str(params.get("redirect_uri") or "").strip()
        code_challenge = str(params.get("code_challenge") or "").strip()
        code_challenge_method = str(params.get("code_challenge_method") or "")
        resource = str(params.get("resource") or "").strip()
        state = str(params.get("state") or "")
        scope_str = str(params.get("scope") or "").strip()
        scopes = tuple(dict.fromkeys(s for s in scope_str.split() if s)) or auth_service.oauth_config.scopes_supported

        if response_type != "code":
            return JSONResponse(
                {"error": "unsupported_response_type", "error_description": "Only response_type=code is supported"},
                status_code=400,
                headers={"Cache-Control": "no-store"},
            )

        client_display_name, client_err = _validate_oauth_client_and_redirect(client_id, redirect_uri)
        if client_err is not None:
            return client_err

        unsupported_scopes = [s for s in scopes if s not in auth_service.oauth_config.scopes_supported]
        if unsupported_scopes:
            return JSONResponse(
                {
                    "error": "invalid_scope",
                    "error_description": f"Unsupported scope(s): {', '.join(unsupported_scopes)}",
                },
                status_code=400,
                headers={"Cache-Control": "no-store"},
            )

        if code_challenge_method != "S256" or not code_challenge:
            return JSONResponse(
                {"error": "invalid_pkce_method" if code_challenge_method != "S256" else "invalid_pkce", "error_description": "PKCE S256 code_challenge is required"},
                status_code=400,
                headers={"Cache-Control": "no-store"},
            )
        try:
            validated_resource = validate_resource_indicator(
                resource, auth_service.oauth_config.normalized_resource, status_code=400
            )
        except AuthError as exc:
            return JSONResponse(
                {"error": exc.code, "error_description": str(exc)},
                status_code=exc.status_code,
                headers={"Cache-Control": "no-store"},
            )

        accept = request.headers.get("accept", "")
        wants_json = "application/json" in accept and "text/html" not in accept
        bearer = extract_bearer_token(request)
        user_id: str | None = None

        if request.method == "POST" and str(params.get("action") or "").strip().lower() == "deny":
            parsed_redir = urlparse(redirect_uri)
            q_items = list(parse_qsl(parsed_redir.query, keep_blank_values=True))
            q_items.append(("error", "access_denied"))
            q_items.append(("iss", auth_service.oauth_config.normalized_issuer))
            if state:
                q_items.append(("state", state))
            deny_loc = urlunparse(parsed_redir._replace(query=urlencode(q_items)))
            if wants_json:
                return JSONResponse(
                    {"error": "access_denied", "iss": auth_service.oauth_config.normalized_issuer, "state": state, "redirect_uri": deny_loc},
                    status_code=403,
                    headers={"Cache-Control": "no-store"},
                )
            return RedirectResponse(deny_loc, status_code=302, headers={"Cache-Control": "no-store"})

        if bearer:
            claims, err_resp = _authenticate_request(request, auth_service)
            if err_resp is not None:
                return err_resp
            assert claims is not None
            try:
                scopes = auth_service.derive_scopes(claims.scopes, scopes)
            except AuthError as exc:
                return JSONResponse(
                    {"error": exc.code, "error_description": str(exc)},
                    status_code=exc.status_code,
                    headers={"Cache-Control": "no-store"},
                )
            user_id = claims.user_id
        elif request.method == "GET":
            if wants_json:
                return unauthorized_response(
                    auth_service.oauth_config.resource_metadata_url,
                    detail="Missing Bearer access token; open this URL in a browser to sign in and approve",
                    code="missing_token",
                    scope=" ".join(auth_service.oauth_config.scopes_supported),
                    error="invalid_token",
                )
            html_doc = _render_oauth_consent_html(
                client_name=client_display_name,
                client_id=client_id,
                redirect_uri=redirect_uri,
                code_challenge=code_challenge,
                code_challenge_method=code_challenge_method,
                resource=validated_resource,
                state=state,
                scopes=scopes,
            )
            return HTMLResponse(
                html_doc,
                status_code=200,
                headers={
                    **_hosted_page_headers("passcode", html_doc),
                    "X-Frame-Options": "DENY",
                },
            )
        else:
            session_token = str(params.get("session_token") or "").strip()
            magic_token = str(params.get("magic_token") or "").strip()
            try:
                if session_token:
                    claims = auth_service.verify_access_token(
                        session_token,
                        expected_resource=auth_service.oauth_config.normalized_resource,
                    )
                    scopes = auth_service.derive_scopes(claims.scopes, scopes)
                    user_id = claims.user_id
                elif magic_token:
                    ext = auth_service.consume_magic_token(magic_token)
                    user = auth_service.authenticate_identity("web_magic", ext)
                    user_id = user.user_id
                else:
                    raise AuthError(
                        "Sign-in required: provide a valid magic_token, session_token, or Bearer token",
                        code="login_required",
                        status_code=401,
                    )
            except AuthError as exc:
                if not wants_json and "text/html" in accept:
                    err_doc = _render_oauth_consent_html(
                        client_name=client_display_name,
                        client_id=client_id,
                        redirect_uri=redirect_uri,
                        code_challenge=code_challenge,
                        code_challenge_method=code_challenge_method,
                        resource=validated_resource,
                        state=state,
                        scopes=scopes,
                        error_msg=str(exc),
                    )
                    return HTMLResponse(
                        err_doc,
                        status_code=exc.status_code,
                        headers={**_hosted_page_headers("passcode", err_doc), "X-Frame-Options": "DENY"},
                    )
                return JSONResponse(
                    {"error": exc.code, "error_description": str(exc)},
                    status_code=exc.status_code,
                    headers={"Cache-Control": "no-store"},
                )

        assert user_id is not None
        try:
            code = auth_service.create_authorization_code(
                user_id=user_id,
                client_id=client_id,
                redirect_uri=redirect_uri,
                code_challenge=code_challenge,
                code_challenge_method=code_challenge_method,
                resource=validated_resource,
                scopes=scopes,
            )
        except AuthError as exc:
            return JSONResponse(
                {"error": exc.code, "error_description": str(exc)},
                status_code=exc.status_code,
                headers={"Cache-Control": "no-store"},
            )

        parsed_redir = urlparse(redirect_uri)
        q_items = list(parse_qsl(parsed_redir.query, keep_blank_values=True))
        q_items.append(("code", code))
        q_items.append(("iss", auth_service.oauth_config.normalized_issuer))
        if state:
            q_items.append(("state", state))
        location = urlunparse(parsed_redir._replace(query=urlencode(q_items)))

        if wants_json:
            return JSONResponse(
                {
                    "code": code,
                    "iss": auth_service.oauth_config.normalized_issuer,
                    "state": state,
                    "redirect_uri": location,
                },
                status_code=200,
                headers={"Cache-Control": "no-store"},
            )
        return RedirectResponse(location, status_code=302, headers={"Cache-Control": "no-store"})

    async def oauth_token(request: Request) -> Response:
        content_type = request.headers.get("content-type", "")
        if "application/json" in content_type:
            try:
                params = await _read_json_object(request)
            except AuthError as exc:
                return JSONResponse({"error": exc.code, "error_description": str(exc)}, status_code=exc.status_code)
        else:
            form = await request.form()
            params = {key: str(val) for key, val in form.items()}

        grant_type = str(params.get("grant_type") or "")
        client_secret = str(params.get("client_secret") or "") or None
        try:
            if grant_type == "authorization_code":
                token_payload = auth_service.exchange_authorization_code(
                    code=str(params.get("code") or ""),
                    client_id=str(params.get("client_id") or ""),
                    redirect_uri=str(params.get("redirect_uri") or ""),
                    code_verifier=str(params.get("code_verifier") or ""),
                    resource=str(params.get("resource") or ""),
                    client_secret=client_secret,
                )
            elif grant_type == "refresh_token":
                token_payload = auth_service.exchange_refresh_token(
                    refresh_token=str(params.get("refresh_token") or ""),
                    client_id=str(params.get("client_id") or ""),
                    client_secret=client_secret,
                    resource=str(params.get("resource") or "") or None,
                )
            else:
                return JSONResponse(
                    {
                        "error": "unsupported_grant_type",
                        "error_description": "Supported grant types are authorization_code and refresh_token",
                    },
                    status_code=400,
                    headers={"Cache-Control": "no-store"},
                )
        except AuthError as exc:
            return JSONResponse(
                {"error": exc.code, "error_description": str(exc)},
                status_code=exc.status_code,
                headers={"Cache-Control": "no-store"},
            )
        return JSONResponse(token_payload, status_code=200, headers={"Cache-Control": "no-store"})

    async def bridge_export(request: Request) -> Response:
        claims, error_response = _authenticate_request(request, auth_service, required_scopes=("trip:read",), oauth_login=oauth_login)
        if error_response is not None:
            return error_response
        assert claims is not None
        trip_id = request.path_params["trip_id"]
        if trip_summary_provider is None:
            return JSONResponse({"error": "trip_provider_not_configured"}, status_code=503)
        summary = await run_in_threadpool(trip_summary_provider, claims.user_id, trip_id)
        if summary is None:
            return JSONResponse({"error": "trip_not_found"}, status_code=404)
        question = request.query_params.get("question", "")
        lang = request.query_params.get("lang", "zh")
        if request.method == "POST":
            try:
                raw = await request.body()
                if raw:
                    post_body = json.loads(raw.decode("utf-8"))
                    if isinstance(post_body, dict):
                        if not question and isinstance(post_body.get("question"), str):
                            question = post_body["question"]
                        if isinstance(post_body.get("lang"), str) and post_body["lang"]:
                            lang = post_body["lang"]
            except Exception:
                pass
        try:
            bundle = copy_bridge.export_prompt_bundle(summary, user_question=question, lang=lang)
        except BridgePrivacyBlockedError as exc:
            return JSONResponse(
                {
                    "error": "privacy_blocked",
                    "detail": str(exc),
                    "privacy_findings": [{"line": line, "category": cat} for line, cat in exc.findings],
                },
                status_code=422,
                headers={"Cache-Control": "no-store"},
            )
        return JSONResponse(bundle.to_dict(), status_code=200, headers={"Cache-Control": "no-store"})

    async def bridge_import(request: Request) -> Response:
        claims, error_response = _authenticate_request(request, auth_service, required_scopes=("trip:write",), oauth_login=oauth_login)
        if error_response is not None:
            return error_response
        assert claims is not None
        trip_id = request.path_params["trip_id"]
        if trip_summary_provider is not None:
            summary = await run_in_threadpool(trip_summary_provider, claims.user_id, trip_id)
            if summary is None:
                return JSONResponse({"error": "trip_not_found"}, status_code=404)
        try:
            body = await _read_json_object(request)
        except AuthError as exc:
            return JSONResponse({"error": exc.code, "detail": str(exc)}, status_code=exc.status_code)
        raw_text = body.get("raw_text")
        if raw_text is None:
            raw_text = body.get("reply_text")
        if raw_text is None:
            raw_text = body.get("text", "")
        parsed, record = await run_in_threadpool(copy_bridge.record_import, claims.user_id, trip_id, str(raw_text))
        if parsed.status == "blocked_privacy":
            return JSONResponse(
                {"error": "privacy_blocked", **parsed.to_dict()},
                status_code=422,
                headers={"Cache-Control": "no-store"},
            )
        assert record is not None
        return JSONResponse(
            {"import_id": record.import_id, "created_at": record.created_at, **parsed.to_dict()},
            status_code=201,
            headers={"Cache-Control": "no-store"},
        )

    async def bridge_pending(request: Request) -> Response:
        claims, error_response = _authenticate_request(request, auth_service, required_scopes=("trip:read",), oauth_login=oauth_login)
        if error_response is not None:
            return error_response
        assert claims is not None
        trip_id = request.path_params["trip_id"]
        records = await run_in_threadpool(copy_bridge.list_pending, claims.user_id, trip_id)
        items = [rec.to_dict() for rec in records]
        return JSONResponse({"trip_id": trip_id, "pending": items}, status_code=200, headers={"Cache-Control": "no-store"})

    async def bridge_history(request: Request) -> Response:
        claims, error_response = _authenticate_request(request, auth_service, required_scopes=("trip:read",), oauth_login=oauth_login)
        if error_response is not None:
            return error_response
        assert claims is not None
        trip_id = request.path_params["trip_id"]
        status = request.query_params.get("status")
        if status not in (None, "approved", "rejected"):
            return JSONResponse({"error": "invalid_status", "detail": "Expected approved or rejected"}, status_code=400)
        records = await run_in_threadpool(copy_bridge.list_history, claims.user_id, trip_id, status=status)
        return JSONResponse(
            {"trip_id": trip_id, "history": [rec.to_dict() for rec in records]},
            headers={"Cache-Control": "no-store"},
        )

    async def bridge_review(request: Request) -> Response:
        claims, error_response = _authenticate_request(request, auth_service, required_scopes=("trip:write",), oauth_login=oauth_login)
        if error_response is not None:
            return error_response
        assert claims is not None
        trip_id = request.path_params["trip_id"]
        import_id = request.path_params["import_id"]
        try:
            body = await _read_json_object(request)
        except AuthError as exc:
            return JSONResponse({"error": exc.code, "detail": str(exc)}, status_code=exc.status_code)
        decision = str(body.get("decision") or "").strip().lower()
        if decision not in ("approve", "reject"):
            return JSONResponse({"error": "invalid_decision", "detail": "decision must be 'approve' or 'reject'"}, status_code=400)
        reviewed = await run_in_threadpool(copy_bridge.review_pending, claims.user_id, trip_id, import_id, decision)
        if reviewed is None:
            return JSONResponse({"error": "import_not_found"}, status_code=404)
        return JSONResponse(reviewed, status_code=200, headers={"Cache-Control": "no-store"})

    async def admin_health(request: Request) -> Response:
        expected_token = cfg.resolve_admin_token()
        if not expected_token:
            return PlainTextResponse("Not found", status_code=404)
        provided_token = extract_bearer_token(request)
        if not provided_token or not hmac.compare_digest(
            provided_token.encode("utf-8"), expected_token.encode("utf-8")
        ):
            return JSONResponse(
                {"error": "unauthorized"},
                status_code=401,
                headers={"Cache-Control": "no-store"},
            )
        payload: dict[str, Any] = {
            "status": "ok",
            "service": "tripwright-cloud",
            "checked_at": _utc_now(),
            "metrics": {
                **link_registry.stats(),
                "users_total": auth_service.store.count_users(),
                "pending_bridge_imports": await run_in_threadpool(copy_bridge.count_pending),
            },
        }
        blocked = await quota("health", request.client.host if request.client else "unknown", 60)
        if blocked is not None:
            return blocked
        try:
            if monitor is not None:
                payload["database"] = await run_in_threadpool(_db_snapshot, monitor)
            payload["rate_limiter"] = _safe_metrics(await run_in_threadpool(limiter.health))
            payload["guidance"] = _guidance(guidance_router)
            if not payload["rate_limiter"]["ok"]:
                payload["status"] = "degraded"
        except Exception:
            payload["status"] = "degraded"
        if ops_health_provider is not None:
            payload["ops"] = _safe_metrics(await run_in_threadpool(ops_health_provider))
        return JSONResponse(payload, status_code=200, headers={"Cache-Control": "no-store"})

    routes: list[Route] = [
        *build_oauth_metadata_routes(auth_service.oauth_config),
        Route("/oauth/register", oauth_register, methods=["POST"]),
        Route("/oauth/authorize", oauth_authorize, methods=["GET", "POST"]),
        Route("/oauth/token", oauth_token, methods=["POST"]),
        Route("/", limited(root)),
        Route("/example", limited(example)),
        Route("/connect", limited(connect)),
        Route("/favicon.ico", lambda _r: Response(status_code=204)),
        Route("/t/{slug:str}", serve_short_link, methods=["GET", "POST"] if passcode_form else ["GET"]),
        Route("/api/v1/auth/magic/start", limited(magic_start, 5), methods=["POST"]),
        Route("/api/v1/auth/magic/verify", limited(magic_verify, 10), methods=["POST"]),
        Route("/api/v1/canvases", limited(canvases)),
        Route("/api/v1/canvases/compile", limited(compile_preview, 15), methods=["POST"]),
        Route("/api/v1/canvases/{slug:str}", limited(canvas_detail)),
        Route("/api/v1/guidance/inspect", limited(inspect_guidance)),
        Route("/api/v1/chat/preview", limited(chat_preview, 10), methods=["POST"]),
        Route("/api/v1/copy-bridge/{trip_id:str}/export", limited(bridge_export), methods=["GET", "POST"]),
        Route("/api/v1/copy-bridge/{trip_id:str}/import", limited(bridge_import), methods=["POST"]),
        Route("/api/v1/copy-bridge/{trip_id:str}/pending", limited(bridge_pending)),
        Route("/api/v1/copy-bridge/{trip_id:str}/history", limited(bridge_history)),
        Route("/api/v1/copy-bridge/{trip_id:str}/pending/{import_id:str}/review", limited(bridge_review), methods=["POST"]),
        Route("/api/v1/auth/telegram", auth_telegram, methods=["POST"]),
        Route("/api/v1/auth/link-code", auth_issue_link_code, methods=["POST"]),
        Route("/api/v1/auth/link-claim", auth_claim_link_code, methods=["POST"]),
        Route("/api/v1/auth/anonymous", limited(auth_anonymous, 20), methods=["POST"]),
        Route("/api/v1/auth/merge", auth_merge_anonymous, methods=["POST"]),
        Route("/api/v1/trips/{trip_id:str}/bridge/export", bridge_export, methods=["GET"]),
        Route("/api/v1/trips/{trip_id:str}/bridge/import", bridge_import, methods=["POST"]),
        Route("/api/v1/trips/{trip_id:str}/bridge/pending", bridge_pending, methods=["GET"]),
        Route("/api/v1/trips/{trip_id:str}/bridge/pending/{import_id:str}/review", bridge_review, methods=["POST"]),
        Route("/admin/health", admin_health, methods=["GET"]),
    ]
    if web_shell_dist and (web_shell_dist / "index.html").is_file():
        routes += [Route("/app", limited(shell)), Route("/app/{path:path}", limited(shell))]
    if oauth_login is not None:
        from tripwright.platform.oauth_login import build_browser_auth_routes

        routes += build_browser_auth_routes(oauth_login)
    if trip_workspace is not None:
        from tripwright.platform.oauth_login import private_headers
        from tripwright.platform.trip_workspace import WorkspaceError

        async def api_list_trips(request: Request) -> Response:
            claims, err = _require_workspace_user(request, required_scopes=("trip:read",))
            if err is not None:
                return err
            trips = await run_in_threadpool(trip_workspace.list_trips, claims.user_id)
            return JSONResponse({"trips": trips}, headers=private_headers())

        async def api_create_trip(request: Request) -> Response:
            claims, err = _require_workspace_user(request, required_scopes=("trip:write",))
            if err is not None:
                return err
            try:
                body = await _read_json_object(request)
                areas_raw = body.get("areas")
                areas = (
                    [str(a).strip() for a in areas_raw if str(a).strip()]
                    if isinstance(areas_raw, list)
                    else [s.strip() for s in str(areas_raw or "").split(",") if s.strip()]
                )
                detail = await run_in_threadpool(
                    trip_workspace.create_trip,
                    claims.user_id,
                    title=str(body.get("title") or ""),
                    trip_id=str(body["trip_id"]) if body.get("trip_id") else None,
                    start=str(body.get("start") or "2027-02-08"),
                    end=str(body.get("end") or "2027-02-10"),
                    areas=areas or None,
                    traveler_name=str(body.get("traveler_name") or ""),
                    initial_note=str(body.get("initial_note") or ""),
                    lang=negotiate(request),
                )
            except (AuthError, WorkspaceError) as exc:
                return JSONResponse({"error": exc.code, "detail": str(exc)}, status_code=exc.status_code,
                                    headers=private_headers())
            return JSONResponse(detail, status_code=201, headers=private_headers())

        async def api_get_trip(request: Request) -> Response:
            claims, err = _require_workspace_user(request, required_scopes=("trip:read",))
            if err is not None:
                return err
            try:
                detail = await run_in_threadpool(trip_workspace.get_trip_detail, claims.user_id, request.path_params["trip_id"])
            except WorkspaceError as exc:
                return JSONResponse({"error": exc.code, "detail": str(exc)}, status_code=exc.status_code,
                                    headers=private_headers())
            return JSONResponse(detail, headers=private_headers())

        async def api_ai_edit_trip(request: Request) -> Response:
            claims, err = _require_workspace_user(request, required_scopes=("trip:write",))
            if err is not None:
                return err
            try:
                body = await _read_json_object(request)
                detail = await run_in_threadpool(
                    trip_workspace.ai_edit_trip,
                    claims.user_id,
                    request.path_params["trip_id"],
                    instruction=str(body.get("instruction") or ""),
                    day_date=str(body["day_date"]) if body.get("day_date") else None,
                    new_title=str(body["new_title"]) if body.get("new_title") else None,
                    add_block_text=str(body["add_block_text"]) if body.get("add_block_text") else None,
                    block_start=str(body["block_start"]) if body.get("block_start") else None,
                    add_requirement=str(body["add_requirement"]) if body.get("add_requirement") else None,
                    topic_title=str(body["topic_title"]) if body.get("topic_title") else None,
                    topic_body=str(body["topic_body"]) if body.get("topic_body") else None,
                )
            except (AuthError, WorkspaceError) as exc:
                return JSONResponse({"error": exc.code, "detail": str(exc)}, status_code=exc.status_code,
                                    headers=private_headers())
            return JSONResponse(detail, status_code=200, headers=private_headers())

        def web_page(action):
            """A page of a signed-in traveler: find who asks, hand over, and answer a missing trip with a page."""
            scope = "trip:read" if action is web_trip_detail else "trip:write"

            @wraps(action)
            async def handler(request: Request) -> Response:
                claims, err = _require_workspace_user(request, required_scopes=(scope,), html_redirect=True)
                if err is not None:
                    return err if err.status_code < 400 else readable(request, err)
                user = auth_service.store.get_user(claims.user_id)
                if user is None:
                    return _login_redirect(request)
                try:
                    return await action(request, user)
                except WorkspaceError as exc:
                    return private_page(pages.render_error(frame(request, user_name=user.display_name, path="/"), exc.status_code),
                                        exc.status_code)
            return handler

        async def web_create_trip(request: Request, user) -> Response:
            fields = dict(parse_qsl((await request.body()).decode("utf-8", "replace")))
            lang = negotiate(request)
            try:
                detail = await run_in_threadpool(
                    trip_workspace.create_trip,
                    user.user_id,
                    title=fields.get("title", ""),
                    start=fields.get("start", ""),
                    end=fields.get("end", ""),
                    areas=[area.strip() for area in re.split("[,，、]", fields.get("areas", "")) if area.strip()],
                    traveler_name=user.display_name,
                    requirements=[line.strip() for line in fields.get("requirements", "").splitlines() if line.strip()],
                    lang=lang,
                )
            except WorkspaceError as exc:
                trips = await run_in_threadpool(trip_workspace.list_trips, user.user_id)
                view = frame(request, user_name=user.display_name, path="/")
                return private_page(pages.render_dashboard(view, trips, error=exc.code, values=fields), exc.status_code)
            return RedirectResponse(f"/trips/{detail['trip_id']}", status_code=303, headers=private_headers())

        async def web_trip_detail(request: Request, user) -> Response:
            tid = request.path_params["trip_id"]
            detail = await run_in_threadpool(trip_workspace.get_trip_detail, user.user_id, tid)
            await run_in_threadpool(trip_workspace.index.set_active, user.user_id, tid)
            return private_page(pages.render_trip(frame(request, user_name=user.display_name), detail))

        async def web_edit_trip(request: Request, user) -> Response:
            fields = dict(parse_qsl((await request.body()).decode("utf-8", "replace")))
            tid = request.path_params["trip_id"]
            names = ("instruction", "day_date", "new_title", "add_block_text", "block_start", "add_requirement",
                     "topic_title", "topic_body", "remove_block")
            try:
                await run_in_threadpool(trip_workspace.ai_edit_trip, user.user_id, tid,
                                        **{name: fields.get(name) or None for name in names}, lang=negotiate(request))
            except WorkspaceError as exc:
                if exc.status_code == 404:
                    raise
                detail = await run_in_threadpool(trip_workspace.get_trip_detail, user.user_id, tid)
                view = frame(request, user_name=user.display_name, path=f"/trips/{tid}")
                return private_page(pages.render_trip(view, detail, error=exc.code, values=fields), exc.status_code)
            return RedirectResponse(f"/trips/{tid}", status_code=303, headers=private_headers())

        routes += [
            Route("/api/v1/trips", limited(api_list_trips), methods=["GET"]),
            Route("/api/v1/trips", limited(api_create_trip, 30), methods=["POST"]),
            Route("/api/v1/trips/{trip_id:str}", limited(api_get_trip), methods=["GET"]),
            Route("/api/v1/trips/{trip_id:str}/ai-edit", limited(api_ai_edit_trip, 30), methods=["POST"]),
            Route("/trips/new", limited(web_page(web_create_trip), 30), methods=["POST"]),
            Route("/trips/{trip_id:str}", limited(web_page(web_trip_detail)), methods=["GET"]),
            Route("/trips/{trip_id:str}/ai-edit", limited(web_page(web_edit_trip), 30), methods=["POST"]),
        ]
    return routes


def create_cloud_app(
    config: CloudHostingConfig | None = None,
    *,
    auth: UnifiedAuthService | None = None,
    registry: ShortLinkRegistry | None = None,
    bridge: CopyBridge | None = None,
    trip_summary_provider: TripSummaryProvider | None = None,
    ops_health_provider: OpsHealthProvider | None = None,
    magic_delivery: MagicDeliveryPort | None = None,
    expose_token_in_staging: bool = False,
    rate_limiter: RateLimiterPort | None = None,
    storage_port: StoragePort | None = None,
    db_monitor: DatabaseMonitor | None = None,
    guidance_router: GuidanceRouter | None = None,
    model_router: ModelRouter | None = None,
    daily_cap_usd: float = 2.0,
    web_shell_dist: Path | None = None,
    canvas_catalog: dict[str, CompiledPage] | None = None,
    passcode_form: bool = False,
    require_anonymous_proof: bool = True,
    legacy_remote_app: ASGIApp | None = None,
    landing_html: Mapping[str, str] | None = None,
    trip_meta: dict[str, Any] | None = None,
    site_passcode_file: Path | None = None,
    site_passcode: str | None = None,
    site_gate_secret: str | None = None,
    oauth_login: Any | None = None,
    trip_workspace: Any | None = None,
    require_login: bool = False,
) -> ASGIApp:
    """Create a standalone Starlette app serving official cloud routes (optionally delegating fallback to legacy remote)."""
    cfg = config or CloudHostingConfig()
    auth_service = auth or UnifiedAuthService(oauth_config=cfg.oauth)
    link_registry = registry or ShortLinkRegistry()
    copy_bridge = bridge or CopyBridge()
    catalog = canvas_catalog if canvas_catalog is not None else {}
    limiter = rate_limiter or InMemoryRateLimiter()
    routes: list[BaseRoute] = list(
        build_cloud_routes(
            cfg,
            auth=auth_service,
            registry=link_registry,
            bridge=copy_bridge,
            trip_summary_provider=trip_summary_provider,
            ops_health_provider=ops_health_provider,
            magic_delivery=magic_delivery, expose_token_in_staging=expose_token_in_staging,
            storage_port=storage_port, db_monitor=db_monitor, guidance_router=guidance_router,
            model_router=model_router, rate_limiter=limiter, daily_cap_usd=daily_cap_usd,
            web_shell_dist=web_shell_dist, canvas_catalog=catalog, passcode_form=passcode_form,
            require_anonymous_proof=require_anonymous_proof, landing_html=landing_html, trip_meta=trip_meta,
            oauth_login=oauth_login, trip_workspace=trip_workspace, require_login=require_login,
        )
    )
    if trip_workspace is not None and oauth_login is not None:
        mcp = trip_workspace.create_unified_mcp_app(oauth_login)
        routes.append(Route("/mcp", mcp))
    else:
        mcp = _canvas_mcp(catalog, link_registry)

        class ProtectedMCP:
            async def __call__(self, scope, receive, send):
                _, error = _authenticate_request(Request(scope), auth_service, required_scopes=("trip:read",))
                if error is not None:
                    return await error(scope, receive, send)
                await mcp(scope, receive, send)

        routes.append(Route("/mcp", ProtectedMCP()))
    if legacy_remote_app is not None:
        routes.append(Mount("/", app=legacy_remote_app))

    @asynccontextmanager
    async def lifespan(_app):
        async with AsyncExitStack() as stack:
            legacy = getattr(getattr(legacy_remote_app, "router", None), "lifespan_context", None)
            if callable(legacy):
                await stack.enter_async_context(legacy(legacy_remote_app))
            await stack.enter_async_context(mcp.router.lifespan_context(mcp))
            yield

    async def not_found(request, _exc):
        if "text/html" not in request.headers.get("accept", ""):
            return PlainTextResponse("Not Found", 404)
        view = pages.Frame(negotiate(request), switch_links(request, path="/"), can_sign_in=oauth_login is not None)
        return private_page(pages.render_error(view, 404), 404)

    async def broken(request, _exc):
        if "text/html" not in request.headers.get("accept", ""):
            return PlainTextResponse("Internal Server Error", 500)
        view = pages.Frame(negotiate(request), can_sign_in=oauth_login is not None)
        return private_page(pages.render_error(view, 500), 500)

    app = Starlette(routes=routes, lifespan=lifespan, exception_handlers={404: not_found, 500: broken},
                    middleware=[Middleware(LanguageMiddleware)])
    app.state.storage_port = storage_port
    app.state.rate_limiter = limiter
    app.state.canvas_catalog = catalog
    app.state.magic_delivery = magic_delivery
    app.state.cloud_config = cfg
    app.state.cloud_auth = auth_service
    app.state.short_links = link_registry
    app.state.copy_bridge = copy_bridge
    if site_passcode_file is not None or site_passcode is not None:
        from tripwright.platform.site_gate import SitePasscodeGateMiddleware

        return SitePasscodeGateMiddleware(app, passcode_file=site_passcode_file,
                                          passcode=site_passcode, signing_secret=site_gate_secret)
    return app


def _public_page(page: CompiledPage, registry: ShortLinkRegistry) -> bool:
    link = registry.get(page.slug)
    if not page.public_share or not link or link.visibility != "public":
        return False
    if not _public_text(json.dumps(page.render_ir, ensure_ascii=False)):
        return False
    try:
        registry.resolve(page.slug)
    except HostingError:
        return False
    return True


def _needs_passcode(page: CompiledPage, registry: ShortLinkRegistry) -> bool:
    link = registry.get(page.slug)
    return link is not None and link.visibility == "passcode"


def _canvas(page: CompiledPage, *, detail=False) -> dict:
    ir = page.render_ir
    result = dict(slug=page.slug, title=page.title, kind=page.kind, summary=ir.get("summary"),
                  pin_nav=page.pin_nav, hosted_path="/t/" + page.slug,
                  contains_assumption=page.contains_assumption)
    if detail:
        # Keep the canonical state/elements for islands and expose ordered blocks for thin clients.
        blocks = [ir["elements"][key] for key in ir["elements"]["root"]["children"]]
        result["render_ir"] = dict(ir, **ir["state"], blocks=blocks)
    return result


def _guidance(router: GuidanceRouter | None, topic: str = "") -> dict:
    if not router:
        return dict(enabled=False, card_count=0, cluster_count=0, clusters=[], cards=[])
    pack = router.pack
    clusters = pack.topic_tracker.clusters
    result = dict(enabled=True, pack_id=pack.meta.pack_id, card_count=len(pack.cards),
                  cluster_count=len(clusters), clusters=[dict(topic_key=c.topic_key, title=c.title_zh,
                                                              slug=c.default_slug) for c in clusters], cards=[])
    if topic:
        # Simulate repeat interest in isolation: do not advance real cooldowns or adoption telemetry.
        tracker = TopicTracker(pack.topic_tracker)
        text = next((c.keywords_zh[0] for c in clusters if topic == c.topic_key and c.keywords_zh), topic)
        tracker.observe("preview", "demo", text, 1, option_count=3)
        cue = tracker.observe("preview", "demo", text, 2, option_count=3)
        if cue:
            dispatch = GuidanceRouter(pack).evaluate("turn.page_cue", "trip", cue.as_signals(), "zh", 2)
            result.update(topic_key=cue.topic_key, cards=[dict(id=c.id, text=c.text) for c in dispatch.cards])
    return result


def _refused(path="doc", hint="Check the PageDoc fields and directive fences."):
    return JSONResponse({"refusals": [{"field_path": path, "fix_hint": hint}]}, status_code=422)


def _compile(body: dict, ledger: dict) -> Response:
    doc = body.get("doc")
    try:
        raw = json.dumps(doc, ensure_ascii=False, allow_nan=False)
        if not _public_text(raw):
            return _refused("doc", "Remove credentials and private information.")
        if body.get("format") == "directives" and isinstance(doc, str):
            if "&" in doc and "*" in doc and re.search(r"(?:^|[\s,:\[{])&[\w-]+", doc):
                return _refused("doc", "Use literal values instead of YAML anchors or aliases.")
            parsed = parse_markdown_directives(doc)
            if parsed.skipped_blocks:
                return _refused("doc.blocks")
            doc = parsed.doc
        elif body.get("format") != "pagedoc" or not isinstance(doc, dict):
            return _refused("format", "Use pagedoc with an object or directives with Markdown.")
        page = compile_pagedoc(doc, ledger)
        if not page.public_share or not page.render_ir["elements"]["root"]["children"]:
            return _refused("doc.blocks", "Provide a public preview with at least one block.")
        if not _public_text(json.dumps(page.render_ir, ensure_ascii=False)):
            return _refused("doc", "Remove private information.")
        return JSONResponse({**_canvas(page, detail=True), "preview": _canvas(page)},
                            headers={"Cache-Control": "no-store"})
    except CanvasGuardError as exc:
        # Never echo raw input or a diagnostic containing user values.
        if exc.refusals:
            return JSONResponse({"refusals": [
                dict(code=r.code, field_path=r.field_path,
                     fix_hint=r.fix_hint or "Use a verified fare or mark an explicit assumption.")
                for r in exc.refusals]}, status_code=422)
        return _refused("doc", "Remove private information.")
    except (ValueError, KeyError, TypeError, AttributeError, ArithmeticError, RecursionError, yaml.YAMLError):
        return _refused()


def _db_snapshot(monitor) -> dict:
    started = time.monotonic()
    report = monitor.snapshot() if hasattr(monitor, "snapshot") else monitor.collect_metrics()
    return dict(backend=report["backend"] if report["backend"] in {"sqlite", "postgres"} else "unknown",
                table_rows={k: int(v) for k, v in report["table_rows"].items() if k in ALL_TABLES},
                latency_ms=round((time.monotonic() - started) * 1000, 3))


def _canvas_mcp(catalog, registry):
    from mcp.server.mcpserver import MCPServer
    from mcp.server.transport_security import TransportSecuritySettings

    server = MCPServer("tripwright-cloud")

    @server.tool()
    def list_canvases() -> dict:
        """List currently published public TripWright canvases."""
        return {"canvases": [_canvas(p) for p in catalog.values() if _public_page(p, registry)]}

    @server.tool()
    def read_canvas(slug: str) -> dict:
        """Read a published canvas with its compiled ledger and controls."""
        page = catalog.get(slug)
        if not page or not _public_page(page, registry):
            return {"error": "not_found"}
        return _canvas(page, detail=True)

    return server.streamable_http_app(stateless_http=True, json_response=True,
                                     max_request_body_size=1024 * 1024,
                                     transport_security=TransportSecuritySettings(enable_dns_rebinding_protection=False))
