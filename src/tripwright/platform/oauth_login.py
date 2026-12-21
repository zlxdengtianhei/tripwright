"""Browser OAuth 2.0 / OIDC login state machine, signed session cookies, and local loopback test identity adapter.

Provides:
- Pluggable OAuthProvider protocol with GitHub / Google OIDC / WeChat Open stubs ready for real credentials.
- Strict loopback-only LocalTestIdentityProvider (dev_local) that runs through the exact same
  CSRF state + PKCE S256 + UnifiedAuthService + signed HttpOnly tw_session Cookie flow without
  registering any third-party app or making outbound network requests.
- Signed HttpOnly tw_session cookies with server-side JTI revocation on logout.
"""
from __future__ import annotations

import base64
import hashlib
import hmac
import html
import json
import re
import secrets
import threading
import time
from collections import OrderedDict
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any, Protocol
from urllib.parse import parse_qsl, unquote, urlencode, urlparse

from starlette.requests import Request
from starlette.responses import HTMLResponse, JSONResponse, RedirectResponse, Response
from starlette.routing import Route

from tripwright.platform.auth import (
    AuthError,
    TokenClaims,
    UnifiedAuthService,
    extract_bearer_token,
    unauthorized_response,
)

SESSION_COOKIE_NAME = "tw_session"
_STATE_TTL_S = 600
_MAX_PENDING_STATES = 2048
_SAFE_ACCOUNT_ID_RE = re.compile(r"^[a-z0-9][a-z0-9._-]{0,39}$")
_LOOPBACK_HOSTS = frozenset({"127.0.0.1", "::1", "localhost"})


def _b64url_encode(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode("ascii")


def _b64url_decode(segment: str) -> bytes:
    padding = "=" * (-len(segment) % 4)
    return base64.urlsafe_b64decode((segment + padding).encode("ascii"))


def safe_next_path(value: str | None) -> str:
    """Allow only same-origin relative paths and block open redirects across repeated decoding."""
    if not value or not isinstance(value, str):
        return "/"
    check = value
    for _ in range(5):
        if (
            not check.startswith("/")
            or check.startswith("//")
            or re.search(r"[\x00-\x1f\x7f\\]|[a-z][a-z0-9+.-]*:", check, re.I)
        ):
            return "/"
        decoded = unquote(check)
        if decoded == check:
            return value
        check = decoded
    return "/"


def is_loopback_origin(origin: str) -> bool:
    """Return True only when origin is an explicit http:// loopback origin."""
    parsed = urlparse(origin or "")
    host = (parsed.hostname or "").lower()
    return parsed.scheme == "http" and host in _LOOPBACK_HOSTS


def private_headers() -> dict[str, str]:
    return {
        "Cache-Control": "private, no-store",
        "X-Robots-Tag": "noindex, nofollow",
        "Referrer-Policy": "same-origin",
        "X-Content-Type-Options": "nosniff",
    }


def _pkce_challenge(verifier: str) -> str:
    return _b64url_encode(hashlib.sha256(verifier.encode("ascii")).digest())


@dataclass(frozen=True)
class VerifiedExternalAccount:
    provider: str
    external_id: str
    display_name: str
    email: str | None = None
    email_verified: bool = False


class OAuthProvider(Protocol):
    name: str
    display_name: str
    local_only: bool

    def configured(self) -> bool: ...
    def status_note(self) -> str: ...
    def build_authorize_url(
        self, *, state: str, code_challenge: str, nonce: str, redirect_uri: str, extra: dict[str, str] | None = None
    ) -> str: ...
    def exchange_and_verify(
        self, *, code: str, code_verifier: str, nonce: str, redirect_uri: str
    ) -> VerifiedExternalAccount: ...


class _UnconfiguredExternalProvider:
    """Stage-7 external OAuth adapter contract placeholder (no outbound calls until credentials are supplied)."""

    local_only = False

    def __init__(self, *, name: str, display_name: str, authorize_endpoint: str, note: str,
                 client_id: str | None = None, client_secret: str | None = None) -> None:
        self.name = name
        self.display_name = display_name
        self._authorize_endpoint = authorize_endpoint
        self._note = note
        self._client_id = (client_id or "").strip() or None
        self._client_secret = (client_secret or "").strip() or None

    def configured(self) -> bool:
        return bool(self._client_id and self._client_secret)

    def status_note(self) -> str:
        return "已配置" if self.configured() else self._note

    def build_authorize_url(
        self, *, state: str, code_challenge: str, nonce: str, redirect_uri: str, extra: dict[str, str] | None = None
    ) -> str:
        del extra
        if not self.configured():
            raise AuthError(f"{self.display_name} OAuth is not configured", code="provider_not_configured", status_code=503)
        params = {
            "client_id": self._client_id,
            "redirect_uri": redirect_uri,
            "response_type": "code",
            "state": state,
            "code_challenge": code_challenge,
            "code_challenge_method": "S256",
            "nonce": nonce,
        }
        return f"{self._authorize_endpoint}?{urlencode(params)}"

    def exchange_and_verify(
        self, *, code: str, code_verifier: str, nonce: str, redirect_uri: str
    ) -> VerifiedExternalAccount:
        del code, code_verifier, nonce, redirect_uri
        raise AuthError(
            f"{self.display_name} OAuth callback requires registered credentials and live token exchange",
            code="provider_not_configured",
            status_code=503,
        )


def default_external_providers() -> list[OAuthProvider]:
    return [
        _UnconfiguredExternalProvider(
            name="github",
            display_name="GitHub",
            authorize_endpoint="https://github.com/login/oauth/authorize",
            note="待用户在 GitHub 注册 OAuth App 并配置凭据后启用",
        ),
        _UnconfiguredExternalProvider(
            name="google",
            display_name="Google",
            authorize_endpoint="https://accounts.google.com/o/oauth2/v2/auth",
            note="待在 GCP tripwright-cloud-2026 配 OAuth Consent 与凭据后启用",
        ),
        _UnconfiguredExternalProvider(
            name="wechat_open",
            display_name="微信",
            authorize_endpoint="https://open.weixin.qq.com/connect/qrconnect",
            note="个人主体走小程序码绑网页，PC 网页扫码待企业主体+备案域后启用",
        ),
    ]


class LocalTestIdentityProvider:
    """Loopback-only local test OAuth provider exercising the full state + PKCE + session cookie pipeline."""

    name = "dev_local"
    display_name = "本机测试身份（仅 127.0.0.1 联调）"
    local_only = True

    def __init__(self, *, origin: str, clock: Callable[[], float] | None = None) -> None:
        if not is_loopback_origin(origin):
            raise ValueError("LocalTestIdentityProvider is strictly restricted to http:// loopback origins")
        self._origin = origin.rstrip("/")
        self._clock = clock or time.time
        self._lock = threading.RLock()
        self._codes: OrderedDict[str, dict[str, Any]] = OrderedDict()

    def configured(self) -> bool:
        return True

    def status_note(self) -> str:
        return "仅本机回环可用（无需第三方应用与公网域名）"

    def build_authorize_url(
        self, *, state: str, code_challenge: str, nonce: str, redirect_uri: str, extra: dict[str, str] | None = None
    ) -> str:
        account_id = str((extra or {}).get("account_id") or "alice").strip().lower()
        if not _SAFE_ACCOUNT_ID_RE.fullmatch(account_id):
            raise AuthError("account_id must match [a-z0-9._-]{1,40}", code="invalid_account_id", status_code=400)
        display_name = str((extra or {}).get("display_name") or f"Test {account_id.title()}").strip()[:64] or account_id
        code = "twl_" + secrets.token_urlsafe(24)
        with self._lock:
            now = self._clock()
            self._prune_locked(now)
            self._codes[code] = {
                "account_id": account_id,
                "display_name": display_name,
                "code_challenge": code_challenge,
                "nonce": nonce,
                "redirect_uri": redirect_uri,
                "expires_at": now + 180.0,
            }
            if len(self._codes) > _MAX_PENDING_STATES:
                self._codes.popitem(last=False)
        return f"{redirect_uri}?{urlencode({'code': code, 'state': state})}"

    def exchange_and_verify(
        self, *, code: str, code_verifier: str, nonce: str, redirect_uri: str
    ) -> VerifiedExternalAccount:
        with self._lock:
            now = self._clock()
            self._prune_locked(now)
            rec = self._codes.pop(code, None)
        if rec is None or now > rec["expires_at"]:
            raise AuthError("Invalid or expired local authorization code", code="invalid_grant", status_code=400)
        if rec["redirect_uri"] != redirect_uri or rec["nonce"] != nonce:
            raise AuthError("OAuth callback binding mismatch", code="invalid_grant", status_code=400)
        if not hmac.compare_digest(_pkce_challenge(code_verifier), rec["code_challenge"]):
            raise AuthError("PKCE verification failed", code="invalid_pkce", status_code=400)
        return VerifiedExternalAccount(
            provider=self.name,
            external_id=f"local:{rec['account_id']}",
            display_name=rec["display_name"],
            email=f"{rec['account_id']}@local.test",
            email_verified=True,
        )

    def _prune_locked(self, now: float) -> None:
        expired = [k for k, v in self._codes.items() if now > v["expires_at"]]
        for k in expired:
            self._codes.pop(k, None)


class SessionCookieCodec:
    """Sign and verify HttpOnly browser session cookies with server-side (optional persistent) revocation."""

    def __init__(
        self,
        signing_secret: str | bytes,
        *,
        ttl_s: int = 86400,
        clock: Callable[[], float] | None = None,
        revocation_store: Any | None = None,
    ) -> None:
        raw = signing_secret.encode("utf-8") if isinstance(signing_secret, str) else signing_secret
        if not raw:
            raise ValueError("signing_secret must not be empty")
        self._key = hmac.digest(raw, b"tripwright/browser-session/v1", "sha256")
        self.ttl_s = ttl_s
        self._clock = clock or time.time
        self._revocation_store = revocation_store
        self._lock = threading.RLock()
        self._revoked: OrderedDict[str, float] = OrderedDict()

    def issue(self, *, user_id: str, provider: str, scopes: tuple[str, ...]) -> tuple[str, str]:
        now = int(self._clock())
        jti = secrets.token_hex(16)
        payload = {
            "sub": user_id,
            "prv": provider,
            "scp": list(scopes),
            "iat": now,
            "exp": now + self.ttl_s,
            "jti": jti,
        }
        encoded = _b64url_encode(json.dumps(payload, separators=(",", ":"), sort_keys=True).encode("utf-8"))
        sig = hmac.digest(self._key, encoded.encode("ascii"), "sha256").hex()
        return f"{encoded}.{sig}", jti

    def revoke(self, jti: str, exp: float | None = None) -> None:
        if not jti:
            return
        with self._lock:
            now = self._clock()
            deadline = exp if exp is not None else now + self.ttl_s
            self._prune_revoked_locked(now)
            self._revoked[jti] = deadline
            self._revoked.move_to_end(jti)
            if len(self._revoked) > 10000:
                self._revoked.popitem(last=False)
            if self._revocation_store is not None:
                self._revocation_store.revoke_session(jti, deadline)

    def verify(self, cookie_value: str | None) -> TokenClaims | None:
        if not cookie_value or "." not in cookie_value:
            return None
        encoded, _, sig = cookie_value.partition(".")
        if not encoded or not re.fullmatch(r"[0-9a-f]{64}", sig):
            return None
        expected = hmac.digest(self._key, encoded.encode("ascii"), "sha256").hex()
        if not hmac.compare_digest(expected, sig):
            return None
        try:
            data = json.loads(_b64url_decode(encoded).decode("utf-8"))
        except Exception:
            return None
        if not isinstance(data, dict):
            return None
        now = self._clock()
        exp = data.get("exp")
        iat = data.get("iat")
        sub = data.get("sub")
        jti = data.get("jti")
        prv = data.get("prv")
        scp = data.get("scp")
        if (
            not isinstance(sub, str)
            or not sub
            or not isinstance(jti, str)
            or not jti
            or not isinstance(prv, str)
            or not isinstance(exp, int)
            or not isinstance(iat, int)
            or exp <= now
            or not isinstance(scp, list)
        ):
            return None
        with self._lock:
            self._prune_revoked_locked(now)
            if jti in self._revoked:
                return None
            if self._revocation_store is not None and self._revocation_store.is_session_revoked(jti, now):
                return None
        return TokenClaims(
            user_id=sub,
            issuer="browser-session",
            resource="browser-session",
            scopes=tuple(str(s) for s in scp),
            provider=prv,
            issued_at=iat,
            expires_at=exp,
            jti=jti,
        )

    def _prune_revoked_locked(self, now: float) -> None:
        expired = [k for k, exp in self._revoked.items() if exp <= now]
        for k in expired:
            self._revoked.pop(k, None)


class OAuthLoginService:
    """Coordinate browser OAuth flows, session cookies, and UnifiedAuthService identity resolution."""

    def __init__(
        self,
        auth: UnifiedAuthService,
        *,
        origin: str,
        signing_secret: str | bytes,
        enable_local_test_auth: bool = False,
        extra_providers: list[OAuthProvider] | None = None,
        clock: Callable[[], float] | None = None,
        revocation_store: Any | None = None,
    ) -> None:
        self.auth = auth
        self.origin = origin.rstrip("/")
        self.clock = clock or time.time
        self.cookies = SessionCookieCodec(signing_secret, clock=self.clock, revocation_store=revocation_store)
        self._lock = threading.RLock()
        self._states: OrderedDict[str, dict[str, Any]] = OrderedDict()
        self.providers: dict[str, OAuthProvider] = {}
        for provider in default_external_providers():
            self.providers[provider.name] = provider
        if enable_local_test_auth:
            local = LocalTestIdentityProvider(origin=self.origin, clock=self.clock)
            self.providers[local.name] = local
        for provider in extra_providers or []:
            self.providers[provider.name] = provider

    def redirect_uri_for(self, provider_name: str) -> str:
        return f"{self.origin}/auth/oauth/{provider_name}/callback"

    def start_flow(self, provider_name: str, *, next_path: str = "/", extra: dict[str, str] | None = None) -> str:
        provider = self.providers.get(provider_name)
        if provider is None:
            raise AuthError("Unknown login provider", code="unknown_provider", status_code=404)
        if not provider.configured():
            raise AuthError(f"{provider.display_name} is not configured", code="provider_not_configured", status_code=503)
        state = secrets.token_urlsafe(24)
        verifier = secrets.token_urlsafe(48)
        nonce = secrets.token_urlsafe(16)
        redirect_uri = self.redirect_uri_for(provider_name)
        authorize_url = provider.build_authorize_url(
            state=state,
            code_challenge=_pkce_challenge(verifier),
            nonce=nonce,
            redirect_uri=redirect_uri,
            extra=extra,
        )
        with self._lock:
            now = self.clock()
            self._prune_states_locked(now)
            self._states[state] = {
                "provider": provider_name,
                "code_verifier": verifier,
                "nonce": nonce,
                "redirect_uri": redirect_uri,
                "next": safe_next_path(next_path),
                "expires_at": now + _STATE_TTL_S,
            }
            if len(self._states) > _MAX_PENDING_STATES:
                self._states.popitem(last=False)
        return authorize_url

    def finish_callback(self, provider_name: str, *, code: str, state: str) -> tuple[Any, str, str]:
        if not code or not state:
            raise AuthError("Missing code or state", code="invalid_callback", status_code=400)
        with self._lock:
            now = self.clock()
            self._prune_states_locked(now)
            pending = self._states.pop(state, None)
        if pending is None or now > pending["expires_at"] or pending["provider"] != provider_name:
            raise AuthError("Invalid or expired OAuth state", code="invalid_state", status_code=400)
        provider = self.providers.get(provider_name)
        if provider is None or not provider.configured():
            raise AuthError("Provider unavailable", code="provider_not_configured", status_code=503)
        account = provider.exchange_and_verify(
            code=code,
            code_verifier=pending["code_verifier"],
            nonce=pending["nonce"],
            redirect_uri=pending["redirect_uri"],
        )
        user = self.auth.authenticate_identity(
            account.provider,
            account.external_id,
            display_name=account.display_name,
        )
        scopes = self.auth.oauth_config.scopes_supported
        cookie_val, _ = self.cookies.issue(user_id=user.user_id, provider=account.provider, scopes=scopes)
        return user, cookie_val, pending["next"]

    def authenticate_request(
        self,
        request: Request,
        *,
        required_scopes: tuple[str, ...] = (),
    ) -> tuple[TokenClaims | None, Response | None]:
        """Accept either a valid Bearer access token or a valid signed tw_session browser cookie."""
        bearer = extract_bearer_token(request)
        if bearer:
            try:
                claims = self.auth.verify_access_token(
                    bearer,
                    expected_resource=self.auth.oauth_config.normalized_resource,
                    required_scopes=required_scopes,
                )
                if claims.provider == "anonymous":
                    return None, unauthorized_response(
                        self.auth.oauth_config.resource_metadata_url,
                        detail="Signed-in account required; anonymous tokens are not accepted here",
                        code="login_required",
                        scope=" ".join(required_scopes or self.auth.oauth_config.scopes_supported),
                        error="invalid_token",
                    )
                return claims, None
            except AuthError as exc:
                if exc.status_code == 401:
                    return None, unauthorized_response(
                        self.auth.oauth_config.resource_metadata_url,
                        detail=str(exc),
                        code=exc.code,
                        scope=" ".join(required_scopes or self.auth.oauth_config.scopes_supported),
                        error=exc.code,
                    )
                return None, JSONResponse({"error": exc.code, "detail": str(exc)}, status_code=exc.status_code,
                                          headers=private_headers())

        cookie_val = request.cookies.get(SESSION_COOKIE_NAME)
        claims = self.cookies.verify(cookie_val)
        if claims is None:
            return None, None
        canonical_id = self.auth.store.get_merged_target(claims.user_id) or claims.user_id
        if self.auth.store.get_user(canonical_id) is None:
            return None, None
        if required_scopes and not set(required_scopes).issubset(set(claims.scopes)):
            return None, JSONResponse(
                {"error": "insufficient_scope", "detail": "Session lacks required scopes"},
                status_code=403,
                headers=private_headers(),
            )
        if canonical_id != claims.user_id:
            claims = TokenClaims(
                user_id=canonical_id,
                issuer=claims.issuer,
                resource=claims.resource,
                scopes=claims.scopes,
                provider=claims.provider,
                issued_at=claims.issued_at,
                expires_at=claims.expires_at,
                jti=claims.jti,
            )
        return claims, None

    def logout_request(self, request: Request) -> None:
        claims = self.cookies.verify(request.cookies.get(SESSION_COOKIE_NAME))
        if claims is not None:
            self.cookies.revoke(claims.jti, claims.expires_at)

    def check_same_origin(self, request: Request) -> Response | None:
        fetch_site = (request.headers.get("sec-fetch-site") or "").strip().lower()
        if fetch_site == "cross-site":
            return JSONResponse(
                {"error": "csrf_origin_mismatch", "detail": "Cross-site browser POST is rejected"},
                status_code=403,
                headers=private_headers(),
            )
        req_origin = (request.headers.get("origin") or "").strip()
        if req_origin:
            if req_origin == "null" and fetch_site == "same-origin":
                return None
            if req_origin.rstrip("/") != self.origin:
                return JSONResponse(
                    {"error": "csrf_origin_mismatch", "detail": "Cross-origin browser POST is rejected"},
                    status_code=403,
                    headers=private_headers(),
                )
        return None

    def _prune_states_locked(self, now: float) -> None:
        expired = [k for k, v in self._states.items() if now > v["expires_at"]]
        for k in expired:
            self._states.pop(k, None)


def _is_secure_request(request: Request) -> bool:
    return request.url.scheme == "https" or request.headers.get("x-forwarded-proto", "").lower() == "https"


def _render_login_html(service: OAuthLoginService, *, next_path: str, error_msg: str = "") -> str:
    e = html.escape
    safe_next = safe_next_path(next_path)
    err_html = f'<p role="alert" class="err">{e(error_msg)}</p>' if error_msg else ""
    local = service.providers.get("dev_local")
    local_block = ""
    if local and local.configured():
        local_block = f"""
        <section class="card local-card">
          <h2>本机联调测试身份（127.0.0.1 专用）</h2>
          <p class="muted">走完整 OAuth state + PKCE + 签名会话 Cookie 通路，不依赖公网域名与第三方应用。不同账号的数据按 <code>owner_id</code> 严格隔离。</p>
          <div class="quick-row">
            <form method="post" action="/auth/oauth/dev_local/start">
              <input type="hidden" name="next" value="{e(safe_next)}">
              <input type="hidden" name="account_id" value="alice">
              <input type="hidden" name="display_name" value="Alice (测试账号 A)">
              <button type="submit" class="btn primary" data-test-login="alice">以 Alice 登录（测试账号 A）</button>
            </form>
            <form method="post" action="/auth/oauth/dev_local/start">
              <input type="hidden" name="next" value="{e(safe_next)}">
              <input type="hidden" name="account_id" value="bob">
              <input type="hidden" name="display_name" value="Bob (测试账号 B)">
              <button type="submit" class="btn secondary" data-test-login="bob">以 Bob 登录（测试账号 B）</button>
            </form>
          </div>
          <form method="post" action="/auth/oauth/dev_local/start" class="custom-form">
            <input type="hidden" name="next" value="{e(safe_next)}">
            <label>或输入自定义测试账号 ID（字母/数字）
              <input name="account_id" pattern="[a-z0-9][a-z0-9._-]*" placeholder="demo-traveler" required>
            </label>
            <label>显示名
              <input name="display_name" placeholder="测试旅伴">
            </label>
            <button type="submit" class="btn">测试身份登录</button>
          </form>
        </section>"""

    ext_rows = []
    for key in ("github", "google", "wechat_open"):
        p = service.providers.get(key)
        if not p:
            continue
        if p.configured():
            ext_rows.append(
                f'<li><a class="btn" href="/auth/oauth/{e(p.name)}/start?{urlencode({"next": safe_next})}">'
                f'使用 {e(p.display_name)} 登录</a></li>'
            )
        else:
            ext_rows.append(
                f'<li class="disabled"><strong>{e(p.display_name)}</strong>'
                f'<span class="muted"> — {e(p.status_note())}</span></li>'
            )

    return f"""<!doctype html><html lang="zh-CN"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>登录 · TripWright 独立云工作台</title>
<style>
*{{box-sizing:border-box}}body{{margin:0;background:#f5f3ee;color:#1f3a52;font:16px/1.6 system-ui,-apple-system,sans-serif;overflow-wrap:anywhere}}
main{{max-width:640px;margin:6vh auto;padding:20px}}h1{{margin:0 0 8px;font-size:28px}}h2{{margin:0 0 8px;font-size:18px}}
.card{{background:#fff;border:1px solid #ddd7cc;border-radius:12px;padding:20px;margin:16px 0}}
.muted{{color:#5a6a78;font-size:14px}}.err{{background:#fef3f2;color:#b42318;border:1px solid #fecdca;padding:10px 12px;border-radius:8px}}
.quick-row{{display:flex;flex-wrap:wrap;gap:10px;margin:12px 0}}.custom-form{{display:grid;gap:10px;margin-top:14px;padding-top:14px;border-top:1px solid #eee7dc}}
label{{display:grid;gap:4px;font-size:14px;font-weight:600}}input{{padding:10px 12px;border:1px solid #cfc7ba;border-radius:8px;font:inherit}}
.btn{{display:inline-block;padding:10px 16px;border-radius:8px;border:1px solid #1f3a52;background:#fff;color:#1f3a52;font:inherit;font-weight:600;cursor:pointer;text-decoration:none}}
.btn.primary{{background:#1f3a52;color:#fff}}.btn.secondary{{background:#eaf1f4}}
ul{{list-style:none;padding:0;margin:10px 0;display:grid;gap:8px}}li.disabled{{padding:10px 12px;border-radius:8px;background:#f8f6f2;border:1px dashed #d5cdc0;font-size:14px}}
</style></head><body><main>
<h1>TripWright 登录</h1>
<p class="muted">登录后仅可查看和编辑本人创建的私有行程与交互画布（阶段 7 账户隔离底座）。</p>
{err_html}{local_block}
<section class="card"><h2>第三方 OAuth 登录（待绑定凭据）</h2><ul>{''.join(ext_rows)}</ul></section>
</main></body></html>"""


def build_browser_auth_routes(service: OAuthLoginService) -> list[Route]:
    async def login_page(request: Request) -> Response:
        next_path = safe_next_path(request.query_params.get("next"))
        err = request.query_params.get("error", "")[:120]
        return HTMLResponse(_render_login_html(service, next_path=next_path, error_msg=err), headers=private_headers())

    async def oauth_start(request: Request) -> Response:
        provider = request.path_params["provider"]
        params: dict[str, str] = dict(request.query_params)
        if request.method == "POST":
            ctype = request.headers.get("content-type", "")
            raw = await request.body()
            if "application/json" in ctype:
                try:
                    obj = json.loads(raw.decode("utf-8")) if raw else {}
                    if isinstance(obj, dict):
                        params.update({str(k): str(v) for k, v in obj.items() if v is not None})
                except ValueError:
                    return JSONResponse({"error": "invalid_json"}, status_code=400, headers=private_headers())
            else:
                params.update(dict(parse_qsl(raw.decode("utf-8", "replace"))))
        next_path = safe_next_path(params.get("next"))
        try:
            redirect_url = service.start_flow(provider, next_path=next_path, extra=params)
        except AuthError as exc:
            if "application/json" in request.headers.get("accept", ""):
                return JSONResponse({"error": exc.code, "detail": str(exc)}, status_code=exc.status_code,
                                    headers=private_headers())
            return HTMLResponse(
                _render_login_html(service, next_path=next_path, error_msg=str(exc)),
                status_code=exc.status_code,
                headers=private_headers(),
            )
        return RedirectResponse(redirect_url, status_code=303, headers=private_headers())

    async def oauth_callback(request: Request) -> Response:
        provider = request.path_params["provider"]
        code = request.query_params.get("code", "")
        state = request.query_params.get("state", "")
        try:
            user, cookie_val, next_path = service.finish_callback(provider, code=code, state=state)
        except AuthError as exc:
            if "application/json" in request.headers.get("accept", ""):
                return JSONResponse({"error": exc.code, "detail": str(exc)}, status_code=exc.status_code,
                                    headers=private_headers())
            return HTMLResponse(
                _render_login_html(service, next_path="/", error_msg=str(exc)),
                status_code=exc.status_code,
                headers=private_headers(),
            )
        secure = _is_secure_request(request)
        if "application/json" in request.headers.get("accept", "") and "text/html" not in request.headers.get("accept", ""):
            resp: Response = JSONResponse(
                {"user": user.to_dict(), "provider": provider, "next": next_path},
                status_code=200,
                headers=private_headers(),
            )
        else:
            resp = RedirectResponse(next_path, status_code=303, headers=private_headers())
        resp.set_cookie(
            SESSION_COOKIE_NAME,
            cookie_val,
            max_age=service.cookies.ttl_s,
            path="/",
            httponly=True,
            secure=secure,
            samesite="lax",
        )
        return resp

    async def logout(request: Request) -> Response:
        csrf_err = service.check_same_origin(request)
        if csrf_err is not None:
            return csrf_err
        service.logout_request(request)
        secure = _is_secure_request(request)
        if "application/json" in request.headers.get("accept", "") and "text/html" not in request.headers.get("accept", ""):
            resp: Response = JSONResponse({"ok": True}, status_code=200, headers=private_headers())
        else:
            resp = RedirectResponse("/auth/login", status_code=303, headers=private_headers())
        resp.delete_cookie(SESSION_COOKIE_NAME, path="/", httponly=True, secure=secure, samesite="lax")
        return resp

    async def auth_me(request: Request) -> Response:
        claims, err = service.authenticate_request(request)
        if err is not None:
            return err
        if claims is None:
            return JSONResponse({"error": "login_required"}, status_code=401, headers=private_headers())
        user = service.auth.store.get_user(claims.user_id)
        if user is None:
            return JSONResponse({"error": "login_required"}, status_code=401, headers=private_headers())
        return JSONResponse(
            {
                "user": user.to_dict(),
                "provider": claims.provider,
                "scopes": list(claims.scopes),
                "identities": [i.to_dict() for i in service.auth.list_identities(claims.user_id)],
            },
            status_code=200,
            headers=private_headers(),
        )

    async def issue_mcp_token(request: Request) -> Response:
        claims, err = service.authenticate_request(request, required_scopes=("trip:read",))
        if err is not None:
            return err
        if claims is None:
            return JSONResponse({"error": "login_required"}, status_code=401, headers=private_headers())
        token = service.auth.issue_access_token(
            claims.user_id,
            provider=claims.provider,
            scopes=claims.scopes,
        )
        return JSONResponse(
            {
                "access_token": token,
                "token_type": "Bearer",
                "expires_in": service.auth.token_ttl_s,
                "resource": service.auth.oauth_config.normalized_resource,
                "scopes": list(claims.scopes),
            },
            status_code=200,
            headers=private_headers(),
        )

    return [
        Route("/auth/login", login_page, methods=["GET"]),
        Route("/auth/oauth/{provider:str}/start", oauth_start, methods=["GET", "POST"]),
        Route("/auth/oauth/{provider:str}/callback", oauth_callback, methods=["GET"]),
        Route("/auth/logout", logout, methods=["POST"]),
        Route("/api/v1/auth/me", auth_me, methods=["GET"]),
        Route("/api/v1/auth/mcp-token", issue_mcp_token, methods=["POST"]),
    ]
