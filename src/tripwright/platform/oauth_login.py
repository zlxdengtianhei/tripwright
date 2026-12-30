"""Browser sign-in: hand the visitor to an identity provider, bring them back, and keep them signed in.

``OAuthLoginService`` owns the sign-in in progress and the session cookie. What each provider requires is in
``identity_providers``; which person an outside account opens is decided by ``UnifiedAuthService``.
"""
from __future__ import annotations

import hmac
import json
import re
import secrets
import threading
import time
from collections import OrderedDict
from collections.abc import Callable, Sequence
from dataclasses import dataclass, replace
from typing import TYPE_CHECKING, Any
from urllib.parse import parse_qsl, unquote, urlencode

from starlette.concurrency import run_in_threadpool
from starlette.requests import Request
from starlette.responses import HTMLResponse, JSONResponse, RedirectResponse, Response
from starlette.routing import Route

from tripwright.platform import appearance, pages
from tripwright.platform.auth import (
    AuthError,
    TokenClaims,
    UnifiedAuthService,
    User,
    _b64url_decode,
    _b64url_encode,
    extract_bearer_token,
    unauthorized_response,
)
from tripwright.platform.identity_providers import (
    LocalTestIdentityProvider,
    OAuthProvider,
    VerifiedExternalAccount,
    pkce_challenge,
)
from tripwright.platform.locale import LANGUAGES, negotiate
from tripwright.platform.usage import SIGN_IN, UsageLog

if TYPE_CHECKING:
    from tripwright.platform.email_login import EmailSignIn

SESSION_COOKIE_NAME = "tw_session"
BROWSER_COOKIE_NAME = "tw_signin"
_BROWSER_ID_RE = re.compile(r"[A-Za-z0-9_-]{43}")
_STATE_TTL_S = 600
_MAX_PENDING_STATES = 2048


def safe_next_path(value: str | None) -> str:
    """Allow only same-origin relative paths and block open redirects across repeated decoding.

    The query may hold full addresses (an AI app's redirect_uri); it cannot change which site the browser opens.
    """
    if not value or not isinstance(value, str) or re.search(r"[\x00-\x1f\x7f\\]", value):
        return "/"
    check = re.split(r"[?#]", value, maxsplit=1)[0]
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


def private_headers() -> dict[str, str]:
    return {
        "Cache-Control": "private, no-store",
        "X-Robots-Tag": "noindex, nofollow",
        "Referrer-Policy": "same-origin",
        "X-Content-Type-Options": "nosniff",
    }


@dataclass(frozen=True)
class _PendingSignIn:
    provider: str
    browser: str
    code_verifier: str
    nonce: str
    redirect_uri: str
    next_path: str
    link_user_id: str | None
    expires_at: float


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
    def __init__(
        self,
        auth: UnifiedAuthService,
        *,
        origin: str,
        signing_secret: str | bytes,
        providers: Sequence[OAuthProvider] = (),
        enable_local_test_auth: bool = False,
        clock: Callable[[], float] | None = None,
        revocation_store: Any | None = None,
        usage: UsageLog | None = None,
        by_email: EmailSignIn | None = None,
    ) -> None:
        self.auth = auth
        self._usage = usage
        self.by_email = by_email  # None: this server sends no emails, and no page offers a code by email
        self.origin = origin.rstrip("/")
        # The public address decides, not request headers: behind a tunnel the app itself only sees http.
        self.secure_cookies = self.origin.startswith("https://")
        self.clock = clock or time.time
        self.cookies = SessionCookieCodec(signing_secret, clock=self.clock, revocation_store=revocation_store)
        self._lock = threading.RLock()
        self._pending: OrderedDict[str, _PendingSignIn] = OrderedDict()
        self.providers: dict[str, OAuthProvider] = {provider.name: provider for provider in providers}
        if enable_local_test_auth:
            local = LocalTestIdentityProvider(origin=self.origin, clock=self.clock)
            self.providers[local.name] = local

    def _provider(self, name: str) -> OAuthProvider:
        provider = self.providers.get(name)
        if provider is None:
            raise AuthError("Unknown login provider", code="unknown_provider", status_code=404)
        return provider

    def start(
        self,
        provider_name: str,
        *,
        browser: str,
        next_path: str = "/",
        link_user_id: str | None = None,
        extra: dict[str, str] | None = None,
    ) -> str:
        """Return the provider address to open. ``browser`` is this browser's cookie; only it may finish the sign-in.

        With ``link_user_id`` the outside account is added to that person instead of signing in.
        """
        state, verifier, nonce = secrets.token_urlsafe(24), secrets.token_urlsafe(48), secrets.token_urlsafe(16)
        redirect_uri = f"{self.origin}/auth/oauth/{provider_name}/callback"
        address = self._provider(provider_name).build_authorize_url(
            state=state, code_challenge=pkce_challenge(verifier), nonce=nonce, redirect_uri=redirect_uri, extra=extra,
        )
        with self._lock:
            self._pending[state] = _PendingSignIn(
                provider=provider_name, browser=browser, code_verifier=verifier, nonce=nonce, redirect_uri=redirect_uri,
                next_path=safe_next_path(next_path), link_user_id=link_user_id, expires_at=self.clock() + _STATE_TTL_S,
            )
            if len(self._pending) > _MAX_PENDING_STATES:
                self._pending.popitem(last=False)
        return address

    def outside_providers(self) -> list[tuple[str, str]]:
        """The (name, display name) of every outside account people can sign in with now."""
        return [(name, provider.display_name) for name, provider in self.providers.items()
                if provider.configured() and name != LocalTestIdentityProvider.name]

    def take_pending(self, state: str, *, provider_name: str, browser: str) -> _PendingSignIn:
        """Spend the state. A state replayed, expired, or carried into another browser is refused."""
        with self._lock:
            pending = self._pending.pop(state, None)
        if (
            pending is None
            or self.clock() > pending.expires_at
            or pending.provider != provider_name
            or not hmac.compare_digest(pending.browser.encode(), browser.encode())
        ):
            raise AuthError("Invalid or expired OAuth state", code="invalid_state", status_code=400)
        return pending

    def verify_account(self, pending: _PendingSignIn, code: str) -> VerifiedExternalAccount:
        """Ask the provider who came back. Blocks on the network."""
        if not code:
            raise AuthError("Missing code", code="provider_rejected", status_code=400)
        return self._provider(pending.provider).exchange_and_verify(
            code=code, code_verifier=pending.code_verifier, nonce=pending.nonce, redirect_uri=pending.redirect_uri,
        )

    def admit(self, account: VerifiedExternalAccount) -> User:
        """Find or create the person this account opens."""
        user = self.auth.authenticate_identity(account.provider, account.external_id, display_name=account.display_name)
        if self._usage is not None:
            self._usage.note(SIGN_IN, user.user_id)
        return user

    def keep_signed_in(self, response: Response, user: User, provider: str, *, framed: bool = False) -> None:
        """Give this browser a session. ``framed`` is for a page inside another site's frame, where browsers drop a Lax cookie."""
        value, _ = self.cookies.issue(user_id=user.user_id, provider=provider, scopes=self.auth.oauth_config.scopes_supported)
        framed = framed and self.secure_cookies  # browsers take SameSite=None only together with Secure
        response.set_cookie(SESSION_COOKIE_NAME, value, max_age=self.cookies.ttl_s, path="/", httponly=True,
                            secure=self.secure_cookies, samesite="none" if framed else "lax")
        if framed:  # tie it to the framing site; http.cookies only knows this attribute from Python 3.14
            name, header = response.raw_headers.pop()
            response.raw_headers.append((name, header + b"; Partitioned"))

    def forget_browser(self, response: Response) -> None:
        response.delete_cookie(SESSION_COOKIE_NAME, path="/", httponly=True, secure=self.secure_cookies, samesite="lax")

    def browser_session(self, request: Request) -> TokenClaims | None:
        claims = self.cookies.verify(request.cookies.get(SESSION_COOKIE_NAME))
        user = self.auth.get_user(claims.user_id) if claims else None
        return replace(claims, user_id=user.user_id) if claims and user else None

    def authenticate_bearer(
        self, request: Request, *, required_scopes: tuple[str, ...] = ()
    ) -> tuple[TokenClaims | None, Response | None]:
        """Accept only an access token. Every refusal tells the AI app how to get a token that would work."""
        config = self.auth.oauth_config

        def refuse(detail: str, code: str, error: str | None, status_code: int = 401) -> tuple[None, Response]:
            response = unauthorized_response(
                config.resource_metadata_url, detail=detail, code=code, error=error, status_code=status_code,
                scope=" ".join(config.scopes_supported),
            )
            response.headers.update(private_headers())
            return None, response

        token = extract_bearer_token(request)
        if token is None:
            return refuse("Sign in to use this server", "login_required", None)
        try:
            claims = self.auth.verify_access_token(
                token, expected_resource=config.normalized_resource, required_scopes=required_scopes,
            )
        except AuthError as exc:
            if exc.status_code == 403:
                return refuse(str(exc), exc.code, "insufficient_scope", 403)
            return refuse(str(exc), exc.code, "invalid_token")
        if claims.provider == "anonymous":
            return refuse("Signed-in account required; anonymous tokens are not accepted here", "login_required", "invalid_token")
        if claims.client_id and not self.auth.may_connect_apps(claims.user_id):
            return None, not_invited()
        return claims, None

    def authenticate_request(
        self, request: Request, *, required_scopes: tuple[str, ...] = ()
    ) -> tuple[TokenClaims | None, Response | None]:
        """Accept an access token or the browser session. (None, None) means neither was presented."""
        if extract_bearer_token(request):
            return self.authenticate_bearer(request, required_scopes=required_scopes)
        claims = self.browser_session(request)
        if claims is not None and not set(required_scopes) <= set(claims.scopes):
            return None, JSONResponse(
                {"error": "insufficient_scope", "detail": "Session lacks required scopes"},
                status_code=403,
                headers=private_headers(),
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
        elif (fetch_site != "same-origin" and request.method not in ("GET", "HEAD")
              and SESSION_COOKIE_NAME in request.cookies and extract_bearer_token(request) is None):
            # Every browser says where a POST comes from. Without that, nothing shows that this site asked for it. "same-site"
            # is not enough: another product on a neighbouring subdomain is the same site.
            return JSONResponse(
                {"error": "csrf_origin_mismatch", "detail": "Send the Origin header with a request that uses the session cookie"},
                status_code=403,
                headers=private_headers(),
            )
        return None


def not_invited() -> Response:
    """No way to a better token is named: signing in again would not help."""
    return JSONResponse({"error": "not_invited", "detail": "This account cannot connect AI apps to this server yet"},
                        status_code=403, headers=private_headers())


def sign_in_page(service: OAuthLoginService, request: Request, *, next_path: str, error: str = "",
                 facts: dict[str, Any] | None = None, address: str = "") -> str:
    """``error`` is an error code; the page has the sentence for it, which ``facts`` fill. ``address`` was typed before."""
    query = urlencode({"next": safe_next_path(next_path)})
    mode = appearance.from_request(request)
    return pages.render_login(
        pages.Frame(negotiate(request), {lang: f"/auth/login?{query}&lang={lang}" for lang in LANGUAGES}, can_sign_in=True,
                    apps=service.auth.oauth_config.app_accounts is None, theme=appearance.negotiate(request),
                    theme_mode=mode, theme_switch=appearance.cycle_link(request, mode)),
        providers=service.outside_providers(),
        next_path=safe_next_path(next_path),
        error=error,
        facts=facts,
        by_email=service.by_email is not None,
        address=address,
        test_accounts=LocalTestIdentityProvider.name in service.providers,
    )


def build_browser_auth_routes(
    service: OAuthLoginService, *, limited: Callable[..., Any], show: Callable[[str, int], Response]
) -> list[Route]:
    def show_login(request: Request, next_path: str, exc: AuthError | None = None) -> Response:
        return show(sign_in_page(service, request, next_path=next_path, error=exc.code if exc else ""),
                    exc.status_code if exc else 200)

    def set_cookie(response: Response, name: str, value: str, max_age: int) -> None:
        response.set_cookie(name, value, max_age=max_age, path="/", httponly=True,
                            secure=service.secure_cookies, samesite="lax")

    async def login_page(request: Request) -> Response:
        return show_login(request, safe_next_path(request.query_params.get("next")))

    async def oauth_start(request: Request) -> Response:
        """Begin signing in. A POST with link=1 from a signed-in person adds another way into their account."""
        params = dict(request.query_params)
        if request.method == "POST":
            params |= dict(parse_qsl((await request.body()).decode("utf-8", "replace")))
        next_path = safe_next_path(params.get("next"))
        link_user_id = None
        if params.get("link") == "1":
            refused = service.check_same_origin(request)
            if refused is not None:
                return refused
            session = service.browser_session(request)
            if request.method != "POST" or session is None:
                return RedirectResponse("/auth/login", status_code=303, headers=private_headers())
            link_user_id = session.user_id
        browser = request.cookies.get(BROWSER_COOKIE_NAME, "")
        if not _BROWSER_ID_RE.fullmatch(browser):
            browser = secrets.token_urlsafe(32)
        try:
            address = service.start(
                request.path_params["provider"], browser=browser, next_path=next_path, link_user_id=link_user_id,
                extra=params,
            )
        except AuthError as exc:
            return show_login(request, next_path, exc)
        response = RedirectResponse(address, status_code=303, headers=private_headers())
        set_cookie(response, BROWSER_COOKIE_NAME, browser, _STATE_TTL_S)
        return response

    async def oauth_callback(request: Request) -> Response:
        query = request.query_params
        next_path = "/"
        try:
            pending = service.take_pending(
                query.get("state", ""), provider_name=request.path_params["provider"],
                browser=request.cookies.get(BROWSER_COOKIE_NAME, ""),
            )
            next_path = pending.next_path
            if query.get("error"):
                raise AuthError("The provider reported an error", status_code=400,
                                code="access_denied" if query["error"] == "access_denied" else "provider_rejected")
            account = await run_in_threadpool(service.verify_account, pending, query.get("code", ""))
            response = RedirectResponse(next_path, status_code=303, headers=private_headers())
            if pending.link_user_id is None:
                service.keep_signed_in(response, service.admit(account), account.provider)
            else:
                session = service.browser_session(request)
                if session is None or session.user_id != pending.link_user_id:
                    raise AuthError("Session changed while linking", code="link_session_changed", status_code=403)
                service.auth.link_identity(session.user_id, account.provider, account.external_id)
        except AuthError as exc:
            return show_login(request, next_path, exc)
        return response

    async def logout(request: Request) -> Response:
        csrf_err = service.check_same_origin(request)
        if csrf_err is not None:
            return csrf_err
        service.logout_request(request)
        if "application/json" in request.headers.get("accept", "") and "text/html" not in request.headers.get("accept", ""):
            resp: Response = JSONResponse({"ok": True}, status_code=200, headers=private_headers())
        else:
            resp = RedirectResponse("/auth/login", status_code=303, headers=private_headers())
        service.forget_browser(resp)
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
                # An app was allowed to use trips. How the person signs in, with their email address, is not part of that.
                "identities": [] if claims.client_id else [i.to_dict() for i in service.auth.list_identities(claims.user_id)],
            },
            status_code=200,
            headers=private_headers(),
        )

    return [
        Route("/auth/login", login_page, methods=["GET"]),
        Route("/auth/oauth/{provider:str}/start", limited(oauth_start), methods=["GET", "POST"]),
        Route("/auth/oauth/{provider:str}/callback", limited(oauth_callback), methods=["GET"]),
        Route("/auth/logout", logout, methods=["POST"]),
        Route("/api/v1/auth/me", auth_me, methods=["GET"]),
    ]
