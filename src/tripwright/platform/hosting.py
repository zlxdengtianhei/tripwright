"""Zero-friction official cloud short-link hosting, Starlette route/app factories,
user-facing auth/copy-bridge API endpoints, and isolated /admin/health ops endpoint."""
from __future__ import annotations

import asyncio
import base64
import hashlib
import hmac
import json
import os
import re
import secrets
import threading
import time
from collections.abc import Callable, Coroutine, Mapping
from contextlib import AsyncExitStack, asynccontextmanager
from dataclasses import dataclass, field
from datetime import datetime, timezone
from functools import wraps
from pathlib import Path
from typing import Any, Literal
from urllib.parse import urlencode, parse_qsl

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
from tripwright.platform.pages import trips as trip_pages
from tripwright.platform.body_limit import BodyLimitMiddleware
from tripwright.platform.db_monitor import DatabaseMonitor
from tripwright.platform.erasure import Erasure
from tripwright.platform.guides.library import Guides
from tripwright.platform.guides.routes import build_guide_routes
from tripwright.platform.guides.worker import GuideWorker
from tripwright.platform.locale import LanguageMiddleware, negotiate, switch_links
from tripwright.platform.appearance import ThemeMiddleware, cycle_link, from_request as theme_mode, negotiate as negotiate_theme
from tripwright.platform.mini_apps import build_mini_app_routes
from tripwright.platform.model_router import BudgetExceededError, ModelRouter, SpendLedger
from tripwright.platform.oauth_server import build_oauth_server_routes
from tripwright.platform.planner.places import PlaceFinder
from tripwright.platform.planner.planner import TripPlanner
from tripwright.platform.planner.routes import PlanRequests, build_plan_routes
from tripwright.platform.planner.worker import PlanWorker
from tripwright.platform.quota import Quota, caller_address
from tripwright.platform.telegram import WEB_CLIENT, TelegramBot
from tripwright.platform.valkey_limiter import InMemoryRateLimiter, RateLimiterPort
from tripwright.platform.wechat import WeChatMiniProgram
from tripwright.ports.storage import ALL_TABLES, StoragePort
from tripwright.platform.auth import (
    AuthError,
    OAuthConfig,
    TokenClaims,
    UnifiedAuthService,
    build_oauth_metadata_routes,
    extract_bearer_token,
    refuse_app_token,
    unauthorized_response,
)
from tripwright.platform.copy_bridge import BridgePrivacyBlockedError, CopyBridge
from tripwright.platform.usage import WEB, UsageLog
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
PLAN_ERROR_CODES = frozenset({
    "no_plans_left", "already_planning", "browser_full", "network_full", "empty_plan", "budget_spent",
    "your_day_spent", "too_large", "took_too_long", "model_unavailable", "refused", "expired", "other",
    "guides_failed",
})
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


@dataclass(frozen=True)
class CloudHostingConfig:
    """Configuration for official cloud routes mounted alongside self-hosted Starlette routes."""

    oauth: OAuthConfig = field(default_factory=OAuthConfig)
    telegram: TelegramBot | None = None
    wechat: WeChatMiniProgram | None = None
    admin_token: str | None = field(default=None, repr=False)
    contact_email: str | None = None

    def __post_init__(self):
        if self.contact_email and not re.fullmatch(r"[\w.+-]+@[\w-]+(\.[\w-]+)+", self.contact_email, re.ASCII):
            raise ValueError("The contact address is not an email address")

    def resolve_admin_token(self) -> str | None:
        if self.admin_token is not None:
            return self.admin_token or None
        return os.environ.get("TRIPWRIGHT_ADMIN_TOKEN") or None


_SENSITIVE = re.compile(r"(?:postgres(?:ql)?|rediss?)://|\b\d{6,}:[\w-]{25,}", re.I)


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
    """A page about TripWright itself: the only kind search engines may list. A shared trip is public but not listed."""
    headers = _hosted_page_headers("public", content)
    del headers["X-Robots-Tag"]
    return HTMLResponse(content, headers=headers)


def private_page(content: str, status_code: int = 200) -> HTMLResponse:
    headers = _hosted_page_headers("passcode", content)
    # Telegram's web client shows the mini app, which is these same pages, in a frame. Nobody else may.
    headers["Content-Security-Policy"] = headers["Content-Security-Policy"].replace("frame-ancestors 'none'", f"frame-ancestors {WEB_CLIENT}")
    # same-origin, not no-referrer: a form post from a no-referrer page carries "Origin: null" and would be refused.
    return HTMLResponse(content, status_code, headers={**headers, "Referrer-Policy": "same-origin"})


def _ensure_merge_hooks(auth: UnifiedAuthService, registry: ShortLinkRegistry, bridge: CopyBridge, trip_workspace: Any | None) -> None:
    existing = getattr(auth, "_merge_hooks", [])
    if registry.reassign_owner not in existing:
        auth.register_merge_hook(registry.reassign_owner)
    if trip_workspace is not None:
        auth.register_merge_hook(lambda source, target: trip_workspace.join_accounts(source, target, bridge))
    elif bridge.reassign_owner not in existing:
        auth.register_merge_hook(bridge.reassign_owner)


def build_cloud_routes(
    config: CloudHostingConfig | None = None,
    *,
    auth: UnifiedAuthService | None = None,
    registry: ShortLinkRegistry | None = None,
    bridge: CopyBridge | None = None,
    trip_summary_provider: TripSummaryProvider | None = None,
    ops_health_provider: OpsHealthProvider | None = None,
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
    usage: UsageLog | None = None,
    erasure: Erasure | None = None,
    guides: Guides | None = None,
    planner: TripPlanner | None = None,
) -> list[Route]:
    """Build the cloud web and API routes. The app factory adds the managed MCP transport."""
    cfg = config or CloudHostingConfig()
    auth_service = auth or UnifiedAuthService(oauth_config=cfg.oauth)
    link_registry = registry or ShortLinkRegistry()
    copy_bridge = bridge or CopyBridge()
    _ensure_merge_hooks(auth_service, link_registry, copy_bridge, trip_workspace)
    if usage is not None:
        auth_service.register_merge_hook(usage.reassign)

    catalog = canvas_catalog if canvas_catalog is not None else {}
    monitor = db_monitor or (DatabaseMonitor(storage_port) if storage_port is not None else None)
    limiter = rate_limiter or InMemoryRateLimiter()
    quota = Quota(limiter)
    mcp_url = auth_service.oauth_config.normalized_resource
    apps_for_all = auth_service.oauth_config.app_accounts is None
    plans: PlanRequests | None = None
    # a model answers sentences on the page of a trip
    asks_model = (trip_workspace is not None and model_router is not None
                  and any(p.configured() for p in model_router.providers.values()))

    def limited(endpoint, limit=60):
        @wraps(endpoint)
        async def handler(request):
            blocked = await quota(endpoint.__name__, caller_address(request), limit)
            if blocked is not None:
                return readable(request, blocked)
            return await endpoint(request)
        return handler

    def readable(request: Request, response: Response) -> Response:
        """The same refusal as a page when a person's browser asked for one; programs keep the JSON."""
        if "text/html" not in request.headers.get("accept", ""):
            return response
        return private_page(pages.render_error(frame(request, path="/"), response.status_code), response.status_code)

    def frame(request: Request, *, user_name: str | None = None, path: str | None = None) -> pages.Frame:
        mode = theme_mode(request)
        return pages.Frame(lang=negotiate(request), switch=switch_links(request, path=path), user_name=user_name,
                           can_sign_in=oauth_login is not None, apps=may_connect(request) if user_name is not None else apps_for_all,
                           theme=negotiate_theme(request), theme_mode=mode, theme_switch=cycle_link(request, mode, path=path))

    def may_connect(request: Request) -> bool:
        claims = oauth_login.authenticate_request(request)[0] if oauth_login is not None else None
        return apps_for_all or claims is not None and auth_service.may_connect_apps(claims.user_id)

    def signed_in_name(request: Request) -> str | None:
        """Who is reading a page that anyone may read. None: nobody signed in; empty: someone without a name."""
        if oauth_login is None:
            return None
        claims, _ = oauth_login.authenticate_request(request)
        user = auth_service.store.get_user(claims.user_id) if claims else None
        return auth_service.shown_name(user) if user else None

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
        if usage is not None:
            usage.note(WEB, claims.user_id)
        return claims, None

    def dashboard(request: Request, user, trips, **kept) -> str:
        view = frame(request, user_name=auth_service.shown_name(user), path="/")
        others = []
        if not trips and oauth_login is not None and {one.provider for one in auth_service.list_identities(user.user_id)} == {"email"}:
            others = [label for _, label in oauth_login.outside_providers()]
        can_plan, plans_left, unlimited, total = False, None, False, 5
        planning_ids, updating_ids = set(), set()
        if plans is not None and planner is not None:
            left = planner.allowance.left(user.user_id)
            unlimited = bool(left.get("unlimited"))
            plans_left = left.get("total_left") if left.get("total_left") is not None else left.get("plans_left")
            total = int(left.get("total") or planner.allowance.limits.total)
            can_plan = unlimited or int(plans_left or 0) > 0
        for trip in trips:
            tid = str(trip.get("trip_id") or "")
            if planner is not None:
                try:
                    if planner.status(user.user_id, tid).get("state") in ("waiting", "working"):
                        planning_ids.add(tid)
                except WorkspaceError:
                    pass
            if changes is not None:
                try:
                    if changes.waiting(user.user_id, tid):
                        updating_ids.add(tid)
                except WorkspaceError:
                    pass
        deleted = trip_workspace.list_deleted_trips(user.user_id) if trip_workspace is not None else []
        return pages.render_dashboard(view, trips, just_deleted=request.query_params.get("deleted", ""), other_sign_ins=others,
                                      can_plan=can_plan, plans_left=plans_left, unlimited=unlimited, total=total,
                                      deleted_trips=deleted, planning_ids=planning_ids, updating_ids=updating_ids,
                                      just_restored=request.query_params.get("restored", ""),
                                      just_purged=request.query_params.get("purged", ""), guides_on=guides is not None, **kept)

    async def account(request):
        """For the person at the website: an AI app's token does not open it. It offers what this account cannot be opened
        with yet; inside Telegram that is the website account, because Google refuses to sign people in there."""
        session = oauth_login.browser_session(request)
        user = auth_service.store.get_user(session.user_id) if session else None
        if user is None:
            return _login_redirect(request)
        identities = auth_service.list_identities(user.user_id)
        ways, addresses = [one.provider for one in identities], [one.external_id for one in identities if one.provider == "email"]
        more, mini_apps, enter_code, add_email = [], [], False, False
        if session.provider == "telegram":
            enter_code = set(ways) == {"telegram"}
        else:
            more = [provider for provider in oauth_login.outside_providers() if provider[0] not in ways]
            add_email = oauth_login.by_email is not None and not addresses
            mini_apps = [name for name, app in (("telegram", cfg.telegram), ("wechat", cfg.wechat)) if app is not None and name not in ways]
        view = frame(request, user_name=auth_service.shown_name(user), path="/account")
        apps = pages.render_connected_apps(view, auth_service.connected_apps(user.user_id),
                                           just_ended=request.query_params.get("disconnected") == "1")
        allowance = planner.allowance.left(user.user_id) if planner is not None else None
        return private_page(pages.render_account(view, ways=ways, addresses=addresses, connected_apps=apps, more_sign_ins=more,
                                                 add_email=add_email, mini_apps=mini_apps, enter_code=enter_code,
                                                 can_delete=erasure is not None, allowance=allowance))

    async def root(request):
        if require_login and trip_workspace is not None:
            claims, err = _require_workspace_user(request, required_scopes=("trip:read",))
            user = auth_service.store.get_user(claims.user_id) if claims else None
            if user is not None:
                trips = await run_in_threadpool(trip_workspace.list_trips, claims.user_id)
                return private_page(dashboard(request, user, trips))
            if err is not None and err.status_code != 401:
                return readable(request, err)
        if landing_html is not None:
            return private_page(landing_html[negotiate(request)])
        if usage is not None:
            usage.note_visit(request.query_params.get("ref"))
        demos = [("/t/" + page.slug, page.title) for page in published()]
        demos += [("/t/" + page.slug, page.title) for page in catalog.values() if _needs_passcode(page, link_registry)]
        return public_page(pages.render_home(frame(request), one_sentence=asks_model, demos=demos))

    def about(request: Request, render: Callable[..., str], **values) -> HTMLResponse:
        """A page about the site. Once it carries a person's name it is theirs: not stored, not listed."""
        name = signed_in_name(request)
        return (public_page if name is None else private_page)(render(frame(request, user_name=name), **values))

    async def _example(request: Request, view: str) -> HTMLResponse:
        if usage is not None and request.query_params.get("ref"):  # a post may link straight here
            usage.note_visit(request.query_params["ref"])
        return about(request, pages.render_example, view=view)

    async def example(request: Request) -> HTMLResponse:
        return await _example(request, "day")

    async def example_table(request: Request) -> HTMLResponse:
        return await _example(request, "table")

    async def example_route(request: Request) -> HTMLResponse:
        return await _example(request, "route")

    async def connect(request):
        if oauth_login is not None and signed_in_name(request) is None:  # the address is for people with an account
            return _login_redirect(request)
        if not may_connect(request):
            return private_page(pages.render_not_invited(frame(request, user_name=signed_in_name(request))), 403)
        return about(request, pages.render_connect, mcp_url=mcp_url)

    async def privacy(request):
        return about(request, pages.render_privacy, contact_email=cfg.contact_email, asks=model_router.vendor if asks_model else None,
                     guides=guides is not None, plans=planner is not None,
                     mail_server=oauth_login.by_email.mailer.host if oauth_login and oauth_login.by_email else None)

    async def flights_go(request: Request) -> Response:
        """Stateless flight comparison jump: same single Python guard and hardcoded destination hosts."""
        if oauth_login is not None:
            refused = oauth_login.check_same_origin(request)
            if refused is not None:
                return refused
        else:
            from tripwright.platform.oauth_login import private_headers
            fetch_site = (request.headers.get("sec-fetch-site") or "").strip().lower()
            if fetch_site == "cross-site":
                return JSONResponse({"error": "csrf_origin_mismatch", "detail": "Cross-site browser POST is rejected"},
                                    status_code=403, headers=private_headers())
            req_origin = (request.headers.get("origin") or "").strip()
            if req_origin and not (req_origin == "null" and fetch_site == "same-origin"):
                if req_origin.rstrip("/") != f"{request.url.scheme}://{request.url.netloc}".rstrip("/"):
                    return JSONResponse({"error": "csrf_origin_mismatch", "detail": "Cross-origin browser POST is rejected"},
                                        status_code=403, headers=private_headers())
        fields = dict(parse_qsl((await request.body()).decode("utf-8", "replace")))
        target = trip_pages.flight_compare_url(
            fields.get("provider", ""),
            fields.get("origin", ""),
            fields.get("dest", ""),
            fields.get("depart", ""),
            fields.get("return", ""),
        )
        return RedirectResponse(target, status_code=303, headers={
            "Cache-Control": "no-store",
            "Referrer-Policy": "no-referrer",
            "X-Robots-Tag": "noindex, nofollow",
        })

    async def shell(request):
        """The web app itself holds nothing private: it asks for the trip, and goes to sign-in when refused. It has to
        open first, because Telegram puts who is asking after the ``#``, which never reaches the server."""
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
            headers.update({"Cache-Control": "private, no-store", "X-Robots-Tag": "noindex, nofollow",
                            "Content-Security-Policy": f"frame-ancestors {WEB_CLIENT}"})
        return FileResponse(path, headers=headers)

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
            refuse_app_token(claims)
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

    def _bridge_user(request: Request, scope: str) -> tuple[TokenClaims | None, Response | None]:
        """The browser session counts here, so a request that writes must come from this site."""
        if oauth_login is not None and request.method == "POST" and (refused := oauth_login.check_same_origin(request)) is not None:
            return None, refused
        return _authenticate_request(request, auth_service, required_scopes=(scope,), oauth_login=oauth_login)

    async def bridge_export(request: Request) -> Response:
        claims, error_response = _bridge_user(request, "trip:read")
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
        claims, error_response = _bridge_user(request, "trip:write")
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
        claims, error_response = _bridge_user(request, "trip:read")
        if error_response is not None:
            return error_response
        assert claims is not None
        trip_id = request.path_params["trip_id"]
        records = await run_in_threadpool(copy_bridge.list_pending, claims.user_id, trip_id)
        items = [rec.to_dict() for rec in records]
        return JSONResponse({"trip_id": trip_id, "pending": items}, status_code=200, headers={"Cache-Control": "no-store"})

    async def bridge_history(request: Request) -> Response:
        claims, error_response = _bridge_user(request, "trip:read")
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
        claims, error_response = _bridge_user(request, "trip:write")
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
        applied = None  # a read-only preview has no trip to change
        if decision == "approve" and trip_workspace is not None:
            from tripwright.platform.trip_workspace import WorkspaceError

            reply = await run_in_threadpool(copy_bridge.pending, claims.user_id, trip_id, import_id)
            if reply is None:
                return JSONResponse({"error": "import_not_found"}, status_code=404)
            try:
                applied = await run_in_threadpool(trip_workspace.adopt_reply, claims.user_id, reply, lang=negotiate(request))
            except WorkspaceError as exc:
                return JSONResponse({"error": exc.code, "detail": str(exc)}, exc.status_code, headers={"Cache-Control": "no-store"})
        reviewed = await run_in_threadpool(copy_bridge.review_pending, claims.user_id, trip_id, import_id, decision)
        if reviewed is None:
            return JSONResponse({"error": "import_not_found"}, status_code=404)
        return JSONResponse({**reviewed, "applied": applied}, status_code=200, headers={"Cache-Control": "no-store"})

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
        blocked = await quota("health", caller_address(request), 60)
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
        *build_oauth_server_routes(auth_service, oauth_login, limited=limited),
        Route("/", limited(root)),
        Route("/example", limited(example)),
        Route("/example/table", limited(example_table)),
        Route("/example/route", limited(example_route)),
        Route("/flights/go", flights_go, methods=["POST"]),
        Route("/connect", limited(connect)),
        Route("/privacy", limited(privacy)),
        Route("/favicon.ico", lambda _r: Response(status_code=204)),
        Route("/t/{slug:str}", serve_short_link, methods=["GET", "POST"] if passcode_form else ["GET"]),
        Route("/api/v1/canvases", limited(canvases)),
        Route("/api/v1/canvases/{slug:str}", limited(canvas_detail)),
        Route("/api/v1/guidance/inspect", limited(inspect_guidance)),
        Route("/api/v1/copy-bridge/{trip_id:str}/export", limited(bridge_export), methods=["GET", "POST"]),
        Route("/api/v1/copy-bridge/{trip_id:str}/import", limited(bridge_import), methods=["POST"]),
        Route("/api/v1/copy-bridge/{trip_id:str}/pending", limited(bridge_pending)),
        Route("/api/v1/copy-bridge/{trip_id:str}/history", limited(bridge_history)),
        Route("/api/v1/copy-bridge/{trip_id:str}/pending/{import_id:str}/review", limited(bridge_review), methods=["POST"]),
        *build_mini_app_routes(auth_service, oauth_login, telegram=cfg.telegram, wechat=cfg.wechat, limited=limited,
                               require_user=_require_workspace_user, frame=frame, show=private_page),
        Route("/admin/health", admin_health, methods=["GET"]),
    ]
    if not require_login:  # the demonstration: guests get a token without signing in
        routes += [
            Route("/api/v1/chat/preview", limited(chat_preview, 10), methods=["POST"]),
            Route("/api/v1/canvases/compile", limited(compile_preview, 15), methods=["POST"]),
            Route("/api/v1/auth/anonymous", limited(auth_anonymous, 20), methods=["POST"]),
            Route("/api/v1/auth/merge", limited(auth_merge_anonymous, 20), methods=["POST"]),
        ]
    if web_shell_dist and (web_shell_dist / "index.html").is_file():
        routes += [Route("/app", limited(shell)), Route("/app/{path:path}", limited(shell))]
    if oauth_login is not None:
        from tripwright.platform.oauth_login import build_browser_auth_routes

        routes += build_browser_auth_routes(oauth_login, limited=limited, show=private_page)
        routes.append(Route("/account", limited(account)))
        if oauth_login.by_email is not None:
            from tripwright.platform.email_login import build_email_routes

            routes += build_email_routes(oauth_login, oauth_login.by_email, limited=limited, frame=frame, show=private_page,
                                         is_unused=lambda user_id: trip_workspace is not None and not trip_workspace.list_trips(user_id))
            if erasure is not None:
                erasure.on_expire.append(oauth_login.by_email.codes.expire)
    if trip_workspace is not None:
        from tripwright.platform.oauth_login import private_headers
        from tripwright.platform.trip_changes import TripChanges
        from tripwright.platform.trip_workspace import WorkspaceError

        changes = TripChanges(trip_workspace, model_router, planner.allowance if planner else None) if asks_model else None
        plans = PlanRequests(planner, may_connect, secure=oauth_login.secure_cookies) if planner is not None and oauth_login is not None else None
        if erasure is not None and changes is not None:
            erasure.on_trip_gone.append(changes.drop)
            erasure.on_expire.append(changes.expire)

        async def api_list_trips(request: Request) -> Response:
            claims, err = _require_workspace_user(request, required_scopes=("trip:read",))
            if err is not None:
                return err
            trips = await run_in_threadpool(trip_workspace.list_trips, claims.user_id)
            return JSONResponse({"trips": trips}, headers=private_headers())

        def not_saved(request: Request, exc: AuthError | WorkspaceError) -> Response:
            """What an app shows when a change was refused: the page's own sentence, and the facts in it."""
            facts = getattr(exc, "facts", {})
            detail = pages.refusal(exc.code, facts, negotiate(request)) if exc.status_code == 422 else str(exc)
            return JSONResponse({"error": exc.code, "detail": detail, **facts}, status_code=exc.status_code, headers=private_headers())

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
                    requirements=[str(line) for line in body["requirements"]] if isinstance(body.get("requirements"), list) else None,
                    lang=negotiate(request),
                )
            except (AuthError, WorkspaceError) as exc:
                return not_saved(request, exc)
            if plans is None or body.get("plan") is not True:
                return JSONResponse(detail, status_code=201, headers=private_headers())
            planning, remember = await plans.start_new(request, claims.user_id, detail["trip_id"])
            response = JSONResponse({**detail, "planning": planning}, status_code=201, headers=private_headers())
            remember(response)
            return response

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
                    day_date=str(body["day_date"]) if body.get("day_date") else None,
                    add_block_text=str(body["add_block_text"]) if body.get("add_block_text") else None,
                    add_block_place=str(body["add_block_place"]) if body.get("add_block_place") else None,
                    block_start=str(body["block_start"]) if body.get("block_start") else None,
                    add_requirement=str(body["add_requirement"]) if body.get("add_requirement") else None,
                    remove_block=str(body["remove_block"]) if body.get("remove_block") else None,
                    lang=negotiate(request),
                )
            except (AuthError, WorkspaceError) as exc:
                return not_saved(request, exc)
            return JSONResponse(detail, status_code=200, headers=private_headers())

        async def api_change(request: Request) -> Response:
            """A sentence becomes a draft; a decision on a draft, or taking the last accepted one back, answers with the trip."""
            claims, err = _require_workspace_user(request, required_scopes=("trip:write",))
            if err is not None:
                return err
            tid, lang = request.path_params["trip_id"], negotiate(request)
            try:
                if changes is None:
                    raise WorkspaceError("This site has no model", code="model_unavailable", status_code=503)
                body = await _read_json_object(request)
                if "sentence" in body:
                    return JSONResponse({"draft": await changes.draft(claims.user_id, tid, str(body["sentence"]), lang=lang)},
                                        headers=private_headers())
                detail = await run_in_threadpool(decide_change, claims.user_id, tid, body, lang)
            except (AuthError, WorkspaceError) as exc:
                return JSONResponse({"error": exc.code, "detail": pages.change_error(lang, exc.code, changes.vendor if changes else "") or str(exc)},
                                    status_code=exc.status_code, headers=private_headers())
            return JSONResponse({"trip": detail, "undo": await run_in_threadpool(changes.undoable, claims.user_id, tid) is not None},
                                headers=private_headers())

        def decide_change(user_id: str, tid: str, fields: Mapping[str, Any], lang: str) -> dict[str, Any]:
            decision, draft_id = str(fields.get("decision") or ""), str(fields.get("draft") or "")
            if decision == "adopt":
                return changes.adopt(user_id, tid, draft_id)
            if decision == "discard":
                return changes.discard(user_id, tid, draft_id)
            if decision == "undo" and str(fields.get("version") or "").isdecimal():
                return changes.undo(user_id, tid, int(fields["version"]), lang=lang)
            if decision == "switch" and str(fields.get("version") or "").isdecimal():
                return changes.switch_version(user_id, tid, int(fields["version"]), lang=lang)
            raise WorkspaceError("decision must be adopt, discard, undo or switch", code="invalid_decision", status_code=400)

        def web_page(action, scope: str | None = None):
            """A page of a signed-in traveler: find who asks, hand over, and answer a missing trip with a page."""
            scope = scope or ("trip:read" if action is web_trip_detail else "trip:write")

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
                    return private_page(pages.render_error(frame(request, user_name=auth_service.shown_name(user), path="/"), exc.status_code),
                                        exc.status_code)
            return handler

        def auto_title(areas: list[str], start: str, end: str, lang: str) -> str:
            try:
                days = (datetime.fromisoformat(end).date() - datetime.fromisoformat(start).date()).days + 1
            except (TypeError, ValueError):
                days = 1
            days = max(1, days)
            places = ("、" if lang == "zh" else ", ").join(areas)
            if lang == "zh":
                return (f"{places} {days} 天" if places else f"{days} 天行程")[:90]
            return (f"{places} {days} days" if places else f"{days}-day trip")[:90]

        async def _read_form(request: Request) -> tuple[dict[str, str], list[tuple[str, str, bytes]]]:
            """The new-trip form: urlencoded, or multipart when a guide file travels with it (no extra package needed)."""
            content_type = request.headers.get("content-type", "")
            body = await request.body()
            if not content_type.lower().startswith("multipart/form-data"):
                return dict(parse_qsl(body.decode("utf-8", "replace"))), []
            from email.parser import BytesParser
            from email.policy import default as email_default
            message = BytesParser(policy=email_default).parsebytes(
                b"Content-Type: " + content_type.encode("latin-1") + b"\r\nMIME-Version: 1.0\r\n\r\n" + body)
            fields: dict[str, str] = {}
            files: list[tuple[str, str, bytes]] = []
            if message.is_multipart():
                for part in message.iter_parts():
                    name = part.get_param("name", header="content-disposition")
                    if not name:
                        continue
                    payload = part.get_payload(decode=True) or b""
                    filename = part.get_filename()
                    if filename:
                        files.append((name, filename, payload))
                    else:
                        fields[name] = payload.decode(part.get_content_charset() or "utf-8", "replace")
            return fields, files

        def _trip_requests(fields: dict[str, str], lang: str) -> list[str]:
            wants = [line.strip() for line in fields.get("requirements", "").splitlines() if line.strip()]
            travelers = fields.get("travelers", "1")
            if travelers in ("2", "family", "friends"):
                values = {"2": ("2 人", "2 people"), "family": ("亲子", "family"), "friends": ("朋友", "friends")}[travelers]
                wants.append(("同行：" if lang == "zh" else "Travelers: ") + values[0 if lang == "zh" else 1])
            pace = fields.get("pace", "")
            if pace in ("relaxed", "medium", "packed"):
                values = {"relaxed": ("轻松", "relaxed"), "medium": ("适中", "balanced"), "packed": ("紧凑", "packed")}[pace]
                wants.append(("节奏：" if lang == "zh" else "Pace: ") + values[0 if lang == "zh" else 1])
            return wants

        async def _add_create_guides(user_id: str, trip_id: str, fields: dict[str, str],
                                     files: list[tuple[str, str, bytes]]) -> tuple[list[str], int, int]:
            """Take the guides of a new trip, independent of each other. Returns errors, attempted and added."""
            if guides is None:
                return [], 0, 0
            errors: list[str] = []
            attempted = added = 0

            async def take(action, *args) -> None:
                nonlocal added
                try:
                    await run_in_threadpool(action, *args)
                    added += 1
                except WorkspaceError as exc:
                    errors.append(exc.code)

            if (text := fields.get("guide_text", "").strip()):
                attempted += 1
                await take(guides.add_text, user_id, trip_id, text)
            if (link := fields.get("guide_link", "").strip()):
                attempted += 1
                await take(guides.add_link, user_id, trip_id, link)
            for name, filename, data in files:
                if name != "guide_file" or not filename:
                    continue
                attempted += 1
                lowered = filename.lower()
                if not data or (lowered.endswith((".txt", ".md", ".markdown")) and not data.strip()):
                    errors.append("empty")
                    continue
                if lowered.endswith(".pdf") and not data.startswith(b"%PDF-"):
                    errors.append("unreadable")
                    continue
                try:
                    file = await run_in_threadpool(guides.announce, user_id, trip_id, filename, len(data))
                    await run_in_threadpool(lambda f=file, d=data: guides.store.original(f).write_bytes(d))
                    await run_in_threadpool(guides.complete, file)
                    added += 1
                except WorkspaceError as exc:
                    errors.append(exc.code)
            return errors, attempted, added

        async def web_create_trip(request: Request, user) -> Response:
            fields, files = await _read_form(request)
            lang = negotiate(request)
            areas = [area.strip() for area in re.split("[,，、]", fields.get("areas", "")) if area.strip()]
            title = fields.get("title", "").strip() or auto_title(areas, fields.get("start", ""), fields.get("end", ""), lang)
            try:
                detail = await run_in_threadpool(
                    trip_workspace.create_trip,
                    user.user_id,
                    title=title,
                    start=fields.get("start", ""),
                    end=fields.get("end", ""),
                    areas=areas,
                    traveler_name=user.display_name,
                    requirements=_trip_requests(fields, lang),
                    lang=lang,
                )
            except WorkspaceError as exc:
                trips = await run_in_threadpool(trip_workspace.list_trips, user.user_id)
                return private_page(dashboard(request, user, trips, error=exc.code, values=fields), exc.status_code)
            guide_errors, attempted_guides, added_guides = await _add_create_guides(
                user.user_id, detail["trip_id"], fields, files)
            all_guides_failed = attempted_guides > 0 and added_guides == 0
            planning, remember = None, None
            if plans is not None and fields.get("plan") == "true" and not all_guides_failed:
                planning, remember = await plans.start_new(
                    request, user.user_id, detail["trip_id"], require_guides=attempted_guides > 0)
            location = f"/trips/{detail['trip_id']}"
            params: dict[str, str] = {}
            if guide_errors:
                params["guide_errors"] = ",".join(guide_errors)
            code = planning.get("error") if planning else None
            if code in PLAN_ERROR_CODES:
                facts = planning.get("error_facts") or {}
                params["plan_error"] = str(code)
                n = facts.get("n")
                if isinstance(n, int):
                    params["plan_n"] = str(n)
                elif code in ("browser_full", "network_full"):
                    params["plan_error"] = "other"
            if params:
                location += f"?{urlencode(params)}"
                if code in PLAN_ERROR_CODES:
                    location += "#plan"
            response = RedirectResponse(location, status_code=303, headers=private_headers())
            if remember is not None:
                remember(response)
            return response

        async def web_trip_detail(request: Request, user) -> Response:
            tid = request.path_params["trip_id"]
            return await trip_page(request, user, tid, view="day")

        async def web_trip_table(request: Request, user) -> Response:
            tid = request.path_params["trip_id"]
            return await trip_page(request, user, tid, view="table")

        async def web_trip_route(request: Request, user) -> Response:
            tid = request.path_params["trip_id"]
            return await trip_page(request, user, tid, view="route")

        async def trip_page(request: Request, user, tid: str, *, error: str = "", facts: dict[str, Any] | None = None,
                            values: dict[str, str] | None = None, status: int = 200, plan_error: str = "",
                            view: str = "day") -> Response:
            detail = await run_in_threadpool(trip_workspace.get_trip_detail, user.user_id, tid)
            left = await run_in_threadpool(planner.allowance.left, user.user_id) if planner is not None else None
            lang = negotiate(request)
            asked = None
            if changes is not None:
                versions = await run_in_threadpool(changes.list_versions, user.user_id, tid, lang=lang)
                asked = pages.Asked(changes.vendor, draft=changes.waiting(user.user_id, tid),
                                    undo=await run_in_threadpool(changes.undoable, user.user_id, tid) is not None,
                                    changes_left=left.get("changes_left") if left is not None else None,
                                    unlimited=bool(left.get("unlimited")) if left is not None else False,
                                    total=int(left.get("total") or 5) if left is not None else 5,
                                    versions=tuple(versions))
            guides_count = None
            if guides is not None:
                overview = await run_in_threadpool(guides.overview, user.user_id, tid)
                guides_count = len(overview.get("pages") or [])
            planning = None
            allowance = None
            if plans is not None and planner is not None:
                planning = plans.shown(request, await run_in_threadpool(planner.status, user.user_id, tid))
                allowance = left
            if not plan_error and plans is not None:
                code = request.query_params.get("plan_error", "")
                if code in PLAN_ERROR_CODES:
                    facts: dict[str, Any] = {}
                    n = request.query_params.get("plan_n", "")
                    if n.isdecimal():
                        facts["n"] = int(n)
                    elif code in ("browser_full", "network_full"):
                        code = "other"
                    plan_error = plans.say(request, code, facts)
            view_path = f"/trips/{tid}" if view == "day" else f"/trips/{tid}/{view}"
            page_frame = frame(request, user_name=auth_service.shown_name(user), path=view_path)
            guide_codes = [code for code in request.query_params.get("guide_errors", "").split(",") if code]
            guide_notices = [pages.guide_error(lang, code) or code for code in guide_codes]
            return private_page(pages.render_trip(page_frame, detail, error=error, facts=facts, values=values, asked=asked,
                                                  guides_count=guides_count, planning=planning, allowance=allowance,
                                                  plan_error=plan_error, guide_notices=guide_notices, view=view), status)

        async def web_plan_start(request: Request, user) -> Response:
            tid = request.path_params["trip_id"]
            try:
                _, remember = await plans.start(request, user.user_id, tid)
            except WorkspaceError as exc:
                if exc.status_code == 404:
                    raise
                return await trip_page(request, user, tid, plan_error=plans.say(request, exc.code, getattr(exc, "facts", {}) or {}),
                                       status=exc.status_code)
            response = RedirectResponse(f"/trips/{tid}#plan", status_code=303, headers=private_headers())
            remember(response)
            return response

        async def web_plan_stop(request: Request, user) -> Response:
            tid = request.path_params["trip_id"]
            try:
                await run_in_threadpool(planner.stop, user.user_id, tid)
            except WorkspaceError as exc:
                if exc.status_code == 404:
                    raise
                return await trip_page(request, user, tid, plan_error=plans.say(request, exc.code, getattr(exc, "facts", {}) or {}),
                                       status=exc.status_code)
            return RedirectResponse(f"/trips/{tid}#plan", status_code=303, headers=private_headers())

        async def web_guides_page(request: Request, user) -> Response:
            tid = request.path_params["trip_id"]
            detail = await run_in_threadpool(trip_workspace.get_trip_detail, user.user_id, tid)
            overview = await run_in_threadpool(guides.overview, user.user_id, tid)
            view = frame(request, user_name=auth_service.shown_name(user), path=f"/trips/{tid}/guides")
            return private_page(pages.render_guides(view, tid, overview, trip_title=str(detail.get("title") or ""),
                                                    plans_on=plans is not None))

        async def api_versions(request: Request) -> Response:
            claims, err = _require_workspace_user(request, required_scopes=("trip:read",))
            if err is not None:
                return err
            if changes is None:
                return JSONResponse({"error": "no_model", "detail": "Versions need the site model"}, status_code=404, headers=private_headers())
            tid, lang = request.path_params["trip_id"], negotiate(request)
            try:
                versions = await run_in_threadpool(changes.list_versions, claims.user_id, tid, lang=lang)
            except WorkspaceError as exc:
                return JSONResponse({"error": exc.code, "detail": str(exc)}, status_code=exc.status_code, headers=private_headers())
            return JSONResponse({"versions": versions}, headers=private_headers())

        async def api_switch_version(request: Request) -> Response:
            claims, err = _require_workspace_user(request, required_scopes=("trip:write",))
            if err is not None:
                return err
            if changes is None:
                return JSONResponse({"error": "no_model", "detail": "Versions need the site model"}, status_code=404, headers=private_headers())
            tid, lang = request.path_params["trip_id"], negotiate(request)
            try:
                body = await _read_json_object(request)
                number = body.get("version")
                if isinstance(number, bool) or not str(number).isdecimal():
                    raise WorkspaceError("version must be a number", code="invalid_version", status_code=400)
                detail = await run_in_threadpool(changes.switch_version, claims.user_id, tid, int(number), lang=lang)
            except WorkspaceError as exc:
                return JSONResponse({"error": exc.code, "detail": str(exc)}, status_code=exc.status_code, headers=private_headers())
            return JSONResponse(detail, headers=private_headers())

        async def web_switch_version(request: Request, user) -> Response:
            fields = dict(parse_qsl((await request.body()).decode("utf-8", "replace")))
            tid, lang = request.path_params["trip_id"], negotiate(request)
            if changes is None:
                raise WorkspaceError("This site has no model", code="model_unavailable", status_code=404)
            number = str(fields.get("version") or "")
            if not number.isdecimal():
                raise WorkspaceError("version must be a number", code="invalid_version", status_code=400)
            await run_in_threadpool(changes.switch_version, user.user_id, tid, int(number), lang=lang)
            return RedirectResponse(f"/trips/{tid}#versions", status_code=303, headers=private_headers())

        async def web_change(request: Request, user) -> Response:
            fields = dict(parse_qsl((await request.body()).decode("utf-8", "replace")))
            tid, lang = request.path_params["trip_id"], negotiate(request)
            if changes is None:
                raise WorkspaceError("This site has no model", code="model_unavailable", status_code=404)
            waiting = changes.waiting(user.user_id, tid) if "decision" in fields else None
            try:
                if "decision" in fields:
                    await run_in_threadpool(decide_change, user.user_id, tid, fields, lang)
                else:
                    await changes.draft(user.user_id, tid, fields.get("sentence", ""), lang=lang)
            except WorkspaceError as exc:
                if exc.status_code == 404:
                    raise
                if waiting is not None:
                    fields["sentence"] = waiting["sentence"]
                return await trip_page(request, user, tid, error=exc.code, values=fields, status=exc.status_code)
            return RedirectResponse(f"/trips/{tid}#change", status_code=303, headers=private_headers())

        async def web_answer_carried(request: Request, user) -> Response:
            fields = dict(parse_qsl((await request.body()).decode("utf-8", "replace")))
            tid = request.path_params["trip_id"]
            await run_in_threadpool(trip_workspace.answer_carried, user.user_id, tid, fields.get("item", ""),
                                    keep=fields.get("keep") == "yes", lang=negotiate(request))
            return RedirectResponse(f"/trips/{tid}", status_code=303, headers=private_headers())

        async def web_edit_trip(request: Request, user) -> Response:
            fields = dict(parse_qsl((await request.body()).decode("utf-8", "replace")))
            tid = request.path_params["trip_id"]
            names = ("day_date", "add_block_text", "add_block_place", "block_start", "add_requirement", "remove_block")
            try:
                await run_in_threadpool(trip_workspace.ai_edit_trip, user.user_id, tid,
                                        **{name: fields.get(name) or None for name in names}, lang=negotiate(request))
            except WorkspaceError as exc:
                if exc.status_code == 404:
                    raise
                return await trip_page(request, user, tid, error=exc.code, facts=exc.facts, values=fields, status=exc.status_code)
            return RedirectResponse(f"/trips/{tid}", status_code=303, headers=private_headers())

        def own_page(action):
            """A page only the person at the website may use. A token does not count: an AI app may change trips, not delete."""

            @wraps(action)
            async def handler(request: Request) -> Response:
                if extract_bearer_token(request) is not None:
                    return JSONResponse({"error": "account_session_required", "detail": "Sign in on the website to delete"}, 403,
                                        headers=private_headers())
                refused = oauth_login.check_same_origin(request)
                if refused is not None:
                    return readable(request, refused)
                session = oauth_login.browser_session(request)
                user = auth_service.store.get_user(session.user_id) if session else None
                if user is None:
                    return _login_redirect(request)
                view = frame(request, user_name=auth_service.shown_name(user))
                fields = dict(parse_qsl((await request.body()).decode("utf-8", "replace"))) if request.method == "POST" else None
                try:
                    return await run_in_threadpool(action, view, user, fields, request)
                except WorkspaceError as exc:
                    return private_page(pages.render_error(view, exc.status_code), exc.status_code)
            return handler

        def web_delete_trip(view: pages.Frame, user, fields: dict[str, str] | None, request: Request) -> Response:
            tid = request.path_params["trip_id"]
            record = trip_workspace.require_trip(user.user_id, tid)
            meant = fields is None or fields.get("which") == record.created_at
            if fields is None or not meant:
                detail = trip_workspace.get_trip_detail(user.user_id, record.trip_id)
                return private_page(pages.render_delete_trip(view, detail, which=record.created_at, changed=not meant), 200 if meant else 409)
            if planner is not None:
                try:
                    planner.stop(user.user_id, tid)
                except WorkspaceError:
                    pass
            if changes is not None:
                changes.drop(record.ledger_key)
            trip_workspace.soft_delete_trip(user.user_id, tid)
            return RedirectResponse("/?deleted=1", status_code=303, headers=private_headers())

        def web_restore_trip(view: pages.Frame, user, _fields: dict[str, str] | None, request: Request) -> Response:
            trip_workspace.restore_trip(user.user_id, request.path_params["trip_id"])
            return RedirectResponse("/?restored=1", status_code=303, headers=private_headers())

        def web_purge_trip(view: pages.Frame, user, _fields: dict[str, str] | None, request: Request) -> Response:
            tid = request.path_params["trip_id"]
            record = trip_workspace.index.get(user.user_id, tid, include_deleted=True)
            if record is None or record.deleted_at is None:
                raise WorkspaceError("Trip not found", code="trip_not_found", status_code=404)
            if changes is not None:
                changes.drop(record.ledger_key)
            gone = erasure.trip(record)
            return RedirectResponse("/?purged=" + ("1" if gone else "later"), status_code=303, headers=private_headers())

        def web_delete_account(view: pages.Frame, user, fields: dict[str, str] | None, _request: Request) -> Response:
            problem = ""
            if fields is not None:
                problem = "changed" if fields.get("account") != user.user_id else "" if pages.is_confirmed(fields.get("words", "")) else "words"
            if fields is None or problem:
                return private_page(pages.render_delete_account(
                    view, account=user.user_id, trips=[trip["title"] for trip in trip_workspace.list_trips(user.user_id)],
                    deleted_trips=[trip["title"] for trip in trip_workspace.list_deleted_trips(user.user_id)],
                    ways=[identity.provider for identity in auth_service.list_identities(user.user_id)],
                    apps=[app.name for app in auth_service.connected_apps(user.user_id)], problem=problem,
                    counted=planner is not None), 409 if problem else 200)
            gone = erasure.account(user.user_id)
            done = RedirectResponse("/account/deleted" + ("" if gone else "?later=1"), status_code=303, headers=private_headers())
            oauth_login.forget_browser(done)
            return done

        async def account_deleted(request: Request) -> Response:
            return private_page(pages.render_account_deleted(frame(request), later=request.query_params.get("later") == "1"))

        if erasure is not None:
            routes += [
                Route("/trips/{trip_id:str}/delete", limited(own_page(web_delete_trip)), methods=["GET", "POST"]),
                Route("/trips/{trip_id:str}/restore", limited(own_page(web_restore_trip)), methods=["POST"]),
                Route("/trips/{trip_id:str}/purge", limited(own_page(web_purge_trip)), methods=["POST"]),
                Route("/account/delete", limited(own_page(web_delete_account), 20), methods=["GET", "POST"]),
                Route("/account/deleted", limited(account_deleted), methods=["GET"]),
            ]
        routes += [
            Route("/api/v1/trips", limited(api_list_trips), methods=["GET"]),
            Route("/api/v1/trips", limited(api_create_trip, 30), methods=["POST"]),
            Route("/api/v1/trips/{trip_id:str}", limited(api_get_trip), methods=["GET"]),
            Route("/api/v1/trips/{trip_id:str}/ai-edit", limited(api_ai_edit_trip, 30), methods=["POST"]),
            Route("/trips/new", limited(web_page(web_create_trip), 30), methods=["POST"]),
            Route("/trips/{trip_id:str}", limited(web_page(web_trip_detail, "trip:read")), methods=["GET"]),
            Route("/trips/{trip_id:str}/table", limited(web_page(web_trip_table, "trip:read")), methods=["GET"]),
            Route("/trips/{trip_id:str}/route", limited(web_page(web_trip_route, "trip:read")), methods=["GET"]),
            Route("/api/v1/trips/{trip_id:str}/changes", limited(api_change, 20), methods=["POST"]),
            Route("/api/v1/trips/{trip_id:str}/versions", limited(api_versions), methods=["GET"]),
            Route("/api/v1/trips/{trip_id:str}/switch", limited(api_switch_version, 30), methods=["POST"]),
            Route("/trips/{trip_id:str}/changes", limited(web_page(web_change), 20), methods=["POST"]),
            Route("/trips/{trip_id:str}/switch", limited(web_page(web_switch_version), 30), methods=["POST"]),
            Route("/trips/{trip_id:str}/ai-edit", limited(web_page(web_edit_trip), 30), methods=["POST"]),
            Route("/trips/{trip_id:str}/carried", limited(web_page(web_answer_carried)), methods=["POST"]),
        ]
        if guides is not None:
            routes += build_guide_routes(guides, limited=limited, require_user=_require_workspace_user)
            routes.append(Route("/trips/{trip_id:str}/guides", limited(web_page(web_guides_page, "trip:read")), methods=["GET"]))
        if plans is not None:
            routes += build_plan_routes(plans, limited=limited, require_user=_require_workspace_user)
            routes += [
                Route("/trips/{trip_id:str}/plan/start", limited(web_page(web_plan_start), 30), methods=["POST"]),
                Route("/trips/{trip_id:str}/plan/stop", limited(web_page(web_plan_stop), 30), methods=["POST"]),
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
    usage: UsageLog | None = None,
    spend: SpendLedger | None = None,
    guides: Guides | None = None,
    guide_models: ModelRouter | None = None,
    planner: TripPlanner | None = None,
    plan_models: ModelRouter | None = None,
    place_finder: PlaceFinder | None = None,
) -> ASGIApp:
    """Create a standalone Starlette app serving official cloud routes (optionally delegating fallback to legacy remote).

    ``guide_models`` reads uploaded guides. Without it nothing can be uploaded, and what was uploaded is still deleted with
    its trip. In the same way ``plan_models`` plans trips, together with ``place_finder``; without it the site has no such
    button, and a change made from one sentence has no limit but the daily one."""
    cfg = config or CloudHostingConfig()
    auth_service = auth or UnifiedAuthService(oauth_config=cfg.oauth)
    link_registry = registry or ShortLinkRegistry()
    copy_bridge = bridge or CopyBridge()
    catalog = canvas_catalog if canvas_catalog is not None else {}
    limiter = rate_limiter or InMemoryRateLimiter()
    erasure = Erasure(auth_service, trip_workspace, copy_bridge, usage=usage, spend=spend) \
        if trip_workspace is not None and oauth_login is not None else None
    routes: list[BaseRoute] = list(
        build_cloud_routes(
            cfg,
            auth=auth_service,
            registry=link_registry,
            bridge=copy_bridge,
            trip_summary_provider=trip_summary_provider,
            ops_health_provider=ops_health_provider,
            storage_port=storage_port, db_monitor=db_monitor, guidance_router=guidance_router,
            model_router=model_router, rate_limiter=limiter, daily_cap_usd=daily_cap_usd,
            web_shell_dist=web_shell_dist, canvas_catalog=catalog, passcode_form=passcode_form,
            require_anonymous_proof=require_anonymous_proof, landing_html=landing_html, trip_meta=trip_meta,
            oauth_login=oauth_login, trip_workspace=trip_workspace, require_login=require_login, usage=usage,
            erasure=erasure, guides=guides if guide_models is not None else None, planner=planner if plan_models is not None else None,
        )
    )
    if erasure is not None and guides is not None:
        erasure.on_trip_gone.append(guides.erase)
        erasure.on_expire.append(guides.store.expire)
    if erasure is not None and planner is not None:
        erasure.on_trip_gone.append(planner.erase)
        erasure.on_leaving.append(planner.allowance.leaving)
        erasure.on_expire += [planner.expire, planner.allowance.expire]
        if plan_models is not None:
            planner.guides.on_read.append(planner.look_up)
    if trip_workspace is not None and oauth_login is not None:
        from tripwright.platform.trip_mcp import create_trip_mcp_app

        endpoint = mcp = create_trip_mcp_app(trip_workspace.service, oauth_login, quota=Quota(limiter), usage=usage)
    else:
        mcp = _canvas_mcp(catalog, link_registry)

        class ProtectedMCP:
            async def __call__(self, scope, receive, send):
                _, error = _authenticate_request(Request(scope), auth_service, required_scopes=("trip:read",))
                if error is not None:
                    return await error(scope, receive, send)
                await mcp(scope, receive, send)

        endpoint = ProtectedMCP()
    # People paste the address with or without the last slash; some clients do not follow a redirect on POST.
    routes += [Route("/mcp", endpoint), Route("/mcp/", endpoint)]
    if legacy_remote_app is not None:
        routes.append(Mount("/", app=legacy_remote_app))

    def run_beside(stack: AsyncExitStack, work: Callable[[asyncio.Event], Coroutine[Any, Any, None]]) -> None:
        """Work that goes on until the server stops. It is told, and what it has under way still has the databases."""
        stopping = asyncio.Event()
        task = asyncio.create_task(work(stopping))

        async def end() -> None:
            stopping.set()
            await task

        stack.push_async_callback(end)

    @asynccontextmanager
    async def lifespan(_app):
        async with AsyncExitStack() as stack:
            if erasure is not None:
                await run_in_threadpool(erasure.expire)  # before anybody is answered: a deletion the last run did not complete
                run_beside(stack, erasure.every_hour)
            legacy = getattr(getattr(legacy_remote_app, "router", None), "lifespan_context", None)
            if callable(legacy):
                await stack.enter_async_context(legacy(legacy_remote_app))
            await stack.enter_async_context(mcp.router.lifespan_context(mcp))
            if guides is not None and guide_models is not None:
                run_beside(stack, GuideWorker(guides, guide_models).run)
            if trip_workspace is not None:  # opening hours and fares are checked after the answer, by this worker
                trip_workspace.service.jobs.start()
                stack.push_async_callback(run_in_threadpool, trip_workspace.service.jobs.stop)
            if planner is not None and plan_models is not None and place_finder is not None:
                run_beside(stack, PlanWorker(planner, plan_models, place_finder).run)
            yield

    async def not_found(request, _exc):
        if "text/html" not in request.headers.get("accept", ""):
            return PlainTextResponse("Not Found", 404)
        mode = theme_mode(request)
        view = pages.Frame(negotiate(request), switch_links(request, path="/"), can_sign_in=oauth_login is not None,
                           theme=negotiate_theme(request), theme_mode=mode, theme_switch=cycle_link(request, mode, path="/"))
        return private_page(pages.render_error(view, 404), 404)

    async def broken(request, _exc):
        if "text/html" not in request.headers.get("accept", ""):
            return PlainTextResponse("Internal Server Error", 500)
        mode = theme_mode(request)
        view = pages.Frame(negotiate(request), can_sign_in=oauth_login is not None,
                           theme=negotiate_theme(request), theme_mode=mode, theme_switch=cycle_link(request, mode, path="/"))
        return private_page(pages.render_error(view, 500), 500)

    larger = {("PATCH", "/api/v1/uploads/"): guides.limits.piece} if guides is not None and guide_models is not None else None
    app = Starlette(routes=routes, lifespan=lifespan,
                    middleware=[Middleware(BodyLimitMiddleware, larger=larger), Middleware(LanguageMiddleware), Middleware(ThemeMiddleware)],
                    exception_handlers={404: not_found, 500: broken})
    app.state.storage_port = storage_port
    app.state.rate_limiter = limiter
    app.state.canvas_catalog = catalog
    app.state.cloud_config = cfg
    app.state.cloud_auth = auth_service
    app.state.short_links = link_registry
    app.state.copy_bridge = copy_bridge
    app.state.trip_workspace = trip_workspace
    app.state.erasure = erasure
    app.state.guides = guides
    app.state.planner = planner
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
