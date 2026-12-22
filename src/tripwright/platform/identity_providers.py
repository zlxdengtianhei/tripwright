"""Who the visitor is, according to an outside account. Each provider hides one vendor's protocol."""
from __future__ import annotations

import hashlib
import hmac
import re
import secrets
import threading
import time
from collections import OrderedDict
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any, Protocol
from urllib.parse import urlencode, urlparse

import httpx
import jwt

from tripwright.platform.auth import AuthError, _b64url_encode

_SAFE_ACCOUNT_ID_RE = re.compile(r"^[a-z0-9][a-z0-9._-]{0,39}$")
_LOOPBACK_HOSTS = frozenset({"127.0.0.1", "::1", "localhost"})
_LOCAL_CODE_TTL_S = 180.0
_MAX_LOCAL_CODES = 2048


@dataclass(frozen=True)
class VerifiedExternalAccount:
    provider: str
    external_id: str
    display_name: str


class OAuthProvider(Protocol):
    """Redirect the browser to ``build_authorize_url``; hand the returned code to ``exchange_and_verify``.

    ``exchange_and_verify`` blocks on the network and raises AuthError unless the vendor vouches for the account.
    ``external_id`` must be the vendor's permanent id, never an email address or a user name.
    """

    name: str
    display_name: str

    def configured(self) -> bool: ...
    def build_authorize_url(
        self, *, state: str, code_challenge: str, nonce: str, redirect_uri: str, extra: dict[str, str] | None = None
    ) -> str: ...
    def exchange_and_verify(
        self, *, code: str, code_verifier: str, nonce: str, redirect_uri: str
    ) -> VerifiedExternalAccount: ...


def is_loopback_origin(origin: str) -> bool:
    """Return True only when origin is an explicit http:// loopback origin."""
    parsed = urlparse(origin or "")
    return parsed.scheme == "http" and (parsed.hostname or "").lower() in _LOOPBACK_HOSTS


def pkce_challenge(verifier: str) -> str:
    return _b64url_encode(hashlib.sha256(verifier.encode("ascii")).digest())


def _request_json(method: str, url: str, **kwargs: Any) -> dict[str, Any]:
    try:
        response = httpx.request(method, url, timeout=10, **kwargs)
        body = response.json()
    except (httpx.HTTPError, ValueError):
        raise AuthError("Sign-in service did not answer", code="provider_unavailable", status_code=502) from None
    if response.status_code >= 500 or not isinstance(body, dict):
        raise AuthError("Sign-in service did not answer", code="provider_unavailable", status_code=502)
    # GitHub reports a refused code as 200 with an "error" member.
    if response.status_code >= 400 or "error" in body:
        raise AuthError("Sign-in service refused the request", code="provider_rejected", status_code=400)
    return body


class _RegisteredApp:
    """The part GitHub and Google share: one registered app that redeems a code with its secret and PKCE."""

    name: str
    display_name: str
    authorize_url: str
    token_url: str
    scope: str

    def __init__(self, client_id: str, client_secret: str) -> None:
        self._client_id = client_id
        self._client_secret = client_secret

    def configured(self) -> bool:
        return True

    def build_authorize_url(
        self, *, state: str, code_challenge: str, nonce: str, redirect_uri: str, extra: dict[str, str] | None = None
    ) -> str:
        del extra
        return f"{self.authorize_url}?" + urlencode({
            "client_id": self._client_id,
            "redirect_uri": redirect_uri,
            "response_type": "code",
            "scope": self.scope,
            "state": state,
            "nonce": nonce,
            "code_challenge": code_challenge,
            "code_challenge_method": "S256",
            "prompt": "select_account",
        })

    def _redeem(self, *, code: str, code_verifier: str, redirect_uri: str) -> dict[str, Any]:
        return _request_json("POST", self.token_url, headers={"Accept": "application/json"}, data={
            "grant_type": "authorization_code",
            "client_id": self._client_id,
            "client_secret": self._client_secret,
            "code": code,
            "code_verifier": code_verifier,
            "redirect_uri": redirect_uri,
        })


class GitHubProvider(_RegisteredApp):
    """https://docs.github.com/en/apps/oauth-apps/building-oauth-apps/authorizing-oauth-apps"""

    name = "github"
    display_name = "GitHub"
    authorize_url = "https://github.com/login/oauth/authorize"
    token_url = "https://github.com/login/oauth/access_token"
    user_url = "https://api.github.com/user"
    scope = "read:user user:email"

    def exchange_and_verify(
        self, *, code: str, code_verifier: str, nonce: str, redirect_uri: str
    ) -> VerifiedExternalAccount:
        del nonce
        token = self._redeem(code=code, code_verifier=code_verifier, redirect_uri=redirect_uri).get("access_token")
        user = _request_json("GET", self.user_url, headers={
            "Authorization": f"Bearer {token}",
            "Accept": "application/vnd.github+json",
            "User-Agent": "tripwright",
        })
        account_id = user.get("id")
        if type(account_id) is not int:
            raise AuthError("GitHub returned no account id", code="provider_rejected", status_code=400)
        return VerifiedExternalAccount(
            provider=self.name,
            external_id=str(account_id),
            display_name=str(user.get("name") or user.get("login") or ""),
        )


class GoogleProvider(_RegisteredApp):
    """https://developers.google.com/identity/openid-connect/openid-connect"""

    name = "google"
    display_name = "Google"
    authorize_url = "https://accounts.google.com/o/oauth2/v2/auth"
    token_url = "https://oauth2.googleapis.com/token"
    jwks_url = "https://www.googleapis.com/oauth2/v3/certs"
    issuers = ("https://accounts.google.com", "accounts.google.com")
    scope = "openid email profile"

    def __init__(self, client_id: str, client_secret: str) -> None:
        super().__init__(client_id, client_secret)
        self._keys = jwt.PyJWKClient(self.jwks_url, timeout=10)

    def exchange_and_verify(
        self, *, code: str, code_verifier: str, nonce: str, redirect_uri: str
    ) -> VerifiedExternalAccount:
        id_token = self._redeem(code=code, code_verifier=code_verifier, redirect_uri=redirect_uri).get("id_token")
        try:
            claims = jwt.decode(
                str(id_token or ""),
                self._keys.get_signing_key_from_jwt(str(id_token or "")),
                algorithms=["RS256"],
                audience=self._client_id,
                issuer=self.issuers,
                leeway=30,
                options={"require": ["iss", "aud", "exp", "iat", "sub"]},
            )
        except jwt.PyJWKClientConnectionError:
            raise AuthError("Google signing keys are unavailable", code="provider_unavailable", status_code=502) from None
        except jwt.PyJWTError:
            raise AuthError("Google id_token failed verification", code="invalid_id_token", status_code=400) from None
        if claims.get("azp", self._client_id) != self._client_id:
            raise AuthError("Google id_token was issued to another app", code="invalid_id_token", status_code=400)
        if not hmac.compare_digest(str(claims.get("nonce") or "").encode(), nonce.encode()):
            raise AuthError("Google id_token belongs to another sign-in", code="invalid_id_token", status_code=400)
        if claims.get("email_verified") is not True:
            raise AuthError("Google has not verified this email", code="email_unverified", status_code=403)
        return VerifiedExternalAccount(
            provider=self.name,
            external_id=claims["sub"],
            display_name=str(claims.get("name") or claims.get("email") or ""),
        )


class LocalTestIdentityProvider:
    """Sign in as any made-up account. Refuses to exist on anything but an http:// loopback origin."""

    name = "dev_local"
    display_name = "本机测试身份（仅 127.0.0.1 联调）"

    def __init__(self, *, origin: str, clock: Callable[[], float] | None = None) -> None:
        if not is_loopback_origin(origin):
            raise ValueError("LocalTestIdentityProvider is strictly restricted to http:// loopback origins")
        self._clock = clock or time.time
        self._lock = threading.RLock()
        self._codes: OrderedDict[str, dict[str, Any]] = OrderedDict()

    def configured(self) -> bool:
        return True

    def build_authorize_url(
        self, *, state: str, code_challenge: str, nonce: str, redirect_uri: str, extra: dict[str, str] | None = None
    ) -> str:
        account_id = str((extra or {}).get("account_id") or "alice").strip().lower()
        if not _SAFE_ACCOUNT_ID_RE.fullmatch(account_id):
            raise AuthError("account_id must match [a-z0-9._-]{1,40}", code="invalid_account_id", status_code=400)
        display_name = str((extra or {}).get("display_name") or f"Test {account_id.title()}").strip()[:64] or account_id
        code = "twl_" + secrets.token_urlsafe(24)
        with self._lock:
            self._codes[code] = {
                "account_id": account_id,
                "display_name": display_name,
                "code_challenge": code_challenge,
                "nonce": nonce,
                "redirect_uri": redirect_uri,
                "expires_at": self._clock() + _LOCAL_CODE_TTL_S,
            }
            if len(self._codes) > _MAX_LOCAL_CODES:
                self._codes.popitem(last=False)
        return f"{redirect_uri}?{urlencode({'code': code, 'state': state})}"

    def exchange_and_verify(
        self, *, code: str, code_verifier: str, nonce: str, redirect_uri: str
    ) -> VerifiedExternalAccount:
        with self._lock:
            rec = self._codes.pop(code, None)
        if rec is None or self._clock() > rec["expires_at"]:
            raise AuthError("Invalid or expired local authorization code", code="invalid_grant", status_code=400)
        if rec["redirect_uri"] != redirect_uri or rec["nonce"] != nonce:
            raise AuthError("OAuth callback binding mismatch", code="invalid_grant", status_code=400)
        if not hmac.compare_digest(pkce_challenge(code_verifier), rec["code_challenge"]):
            raise AuthError("PKCE verification failed", code="invalid_pkce", status_code=400)
        return VerifiedExternalAccount(
            provider=self.name, external_id=f"local:{rec['account_id']}", display_name=rec["display_name"],
        )
