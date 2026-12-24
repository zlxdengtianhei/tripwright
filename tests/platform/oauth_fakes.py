"""Stand-ins for GitHub, Google, Telegram and WeChat, and a small browser. All accounts are made up."""
from __future__ import annotations

import base64
import hashlib
import hmac
import json
import re
import secrets
import socket
import threading
import time
from contextlib import contextmanager
from html import unescape
from urllib.parse import parse_qsl, urlencode

import httpx
import jwt
import uvicorn
from cryptography.hazmat.primitives.asymmetric import rsa
from starlette.applications import Starlette
from starlette.responses import JSONResponse, RedirectResponse
from starlette.routing import Route

from tripwright.platform.identity_providers import GitHubProvider, GoogleProvider
from tripwright.platform.telegram import TelegramBot
from tripwright.platform.wechat import WeChatMiniProgram

CLIENT_ID, CLIENT_SECRET = "fake-client-id", "fake-client-secret"


BOT_TOKEN = "123456:made-up-bot-token"


def telegram_launch(account_id: int, name: str, *, age: int = 5, token: str = BOT_TOKEN) -> str:
    """The launch data Telegram's servers would sign for this person (core.telegram.org/bots/webapps)."""
    fields = {"auth_date": str(int(time.time()) - age), "query_id": "AAE_example", "signature": "third-party-use",
              "user": json.dumps({"id": account_id, "first_name": name, "language_code": "en"}, separators=(",", ":"))}
    signed = "\n".join(f"{key}={fields[key]}" for key in sorted(fields))
    key = hmac.digest(b"WebAppData", token.encode(), "sha256")
    return urlencode({**fields, "hash": hmac.digest(key, signed.encode(), "sha256").hex()})


def free_port() -> int:
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


@contextmanager
def serve(app, port: int):
    server = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=port, log_level="error"))
    thread = threading.Thread(target=server.run, daemon=True)
    thread.start()
    deadline = time.monotonic() + 60
    while not server.started:
        assert thread.is_alive() and time.monotonic() < deadline, "server did not start"
        time.sleep(0.02)
    try:
        yield f"http://127.0.0.1:{port}"
    finally:
        server.should_exit = True
        thread.join(15)


class FakeVendor:
    """Checks what the real services check: secret, single-use code, redirect_uri and PKCE."""

    def __init__(self) -> None:
        self.github_user = {"id": 1001, "login": "nora", "name": "Nora Example"}
        self.google_claims = {"sub": "g-2001", "name": "Gus Example", "email": "gus@example.com", "email_verified": True}
        self.override: dict = {}
        self.token_answer = None  # a response to give instead of redeeming the code
        self.signing_key = self.published_key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
        self._codes: dict[str, dict] = {}
        self.app = Starlette(routes=[
            Route("/{vendor}/authorize", self._authorize),
            Route("/{vendor}/token", self._token, methods=["POST"]),
            Route("/github/user", self._user),
            Route("/google/certs", self._certs),
        ])

    async def _authorize(self, request):
        query = dict(request.query_params)
        assert query["client_id"] == CLIENT_ID and query["code_challenge_method"] == "S256"
        code = secrets.token_urlsafe(16)
        self._codes[code] = query
        return RedirectResponse(f"{query['redirect_uri']}?{urlencode({'code': code, 'state': query['state']})}", 302)

    async def _token(self, request):
        if self.token_answer is not None:
            return self.token_answer
        form = dict(parse_qsl((await request.body()).decode()))
        asked = self._codes.pop(form.get("code", ""), None)
        challenge = base64.urlsafe_b64encode(hashlib.sha256(form["code_verifier"].encode()).digest()).rstrip(b"=").decode()
        if (asked is None or form["client_secret"] != CLIENT_SECRET or form["redirect_uri"] != asked["redirect_uri"]
                or challenge != asked["code_challenge"]):
            return JSONResponse({"error": "bad_verification_code"})
        if request.path_params["vendor"] == "github":
            return JSONResponse({"access_token": "gho_fake", "token_type": "bearer"})
        now = int(time.time())
        claims = {"iss": "https://accounts.google.com", "aud": CLIENT_ID, "iat": now, "exp": now + 600,
                  "nonce": asked["nonce"], **self.google_claims, **self.override}
        assert asked["scope"] == "openid"  # with more, Google would send a name and an address
        return JSONResponse({"id_token": jwt.encode(claims, self.signing_key, "RS256", headers={"kid": "k1"})})

    async def _user(self, request):
        assert request.headers["authorization"] == "Bearer gho_fake"
        return JSONResponse(self.github_user)

    async def _certs(self, _request):
        key = jwt.algorithms.RSAAlgorithm.to_jwk(self.published_key.public_key(), as_dict=True)
        return JSONResponse({"keys": [{**key, "kid": "k1", "alg": "RS256", "use": "sig"}]})

    def install(self, monkeypatch, base: str) -> None:
        for provider in (GitHubProvider, GoogleProvider):
            monkeypatch.setattr(provider, "authorize_url", f"{base}/{provider.name}/authorize")
            monkeypatch.setattr(provider, "token_url", f"{base}/{provider.name}/token")
            monkeypatch.setenv(f"TRIPWRIGHT_{provider.name.upper()}_CLIENT_ID", CLIENT_ID)
            monkeypatch.setenv(f"TRIPWRIGHT_{provider.name.upper()}_CLIENT_SECRET", CLIENT_SECRET)
        monkeypatch.setattr(GitHubProvider, "user_url", f"{base}/github/user")
        monkeypatch.setattr(GoogleProvider, "jwks_url", f"{base}/google/certs")


class FakeTelegram:
    """The Bot API for one bot. Keeps what was set, as Telegram does."""

    def __init__(self) -> None:
        self.calls: list[tuple[str, dict]] = []
        self.app = Starlette(routes=[Route("/bot{token}/{method}", self._method, methods=["POST"])])

    async def _method(self, request):
        if request.path_params["token"] != BOT_TOKEN:
            return JSONResponse({"ok": False, "description": "Unauthorized"}, 401)
        method, body = request.path_params["method"], await request.json()
        self.calls.append((method, body))
        return JSONResponse({"ok": True, "result": {"username": "example_trip_bot"} if method == "getMe" else True})

    def install(self, monkeypatch, base: str) -> None:
        monkeypatch.setattr(TelegramBot, "api", base)
        monkeypatch.setenv("TRIPWRIGHT_TG_BOT_TOKEN", BOT_TOKEN)


class FakeWeChat:
    """code2Session with the answers its documentation gives: always HTTP 200, the outcome in errcode."""

    def __init__(self) -> None:
        self.people = {"code-1": "oFakeOpenId_1"}  # wx.login code -> the person's id; a code works once
        self.problem = 0
        self.app = Starlette(routes=[Route("/sns/jscode2session", self._session)])

    async def _session(self, request):
        query = dict(request.query_params)
        assert query["grant_type"] == "authorization_code"
        if (query["appid"], query["secret"]) != (CLIENT_ID, CLIENT_SECRET):
            return JSONResponse({"errcode": 40125, "errmsg": "invalid appsecret"})
        if self.problem:
            return JSONResponse({"errcode": self.problem, "errmsg": "system error"})
        openid = self.people.pop(query["js_code"], None)
        if openid is None:
            return JSONResponse({"errcode": 40029, "errmsg": "invalid code"})
        return JSONResponse({"openid": openid, "session_key": "not a key", "errcode": 0, "errmsg": "ok"})

    def install(self, monkeypatch, base: str) -> None:
        monkeypatch.setattr(WeChatMiniProgram, "api", base)
        monkeypatch.setenv("TRIPWRIGHT_WECHAT_APP_ID", CLIENT_ID)
        monkeypatch.setenv("TRIPWRIGHT_WECHAT_APP_SECRET", CLIENT_SECRET)


def configure(monkeypatch, directory, origin: str) -> None:
    for name in ("WORKSPACE_TRIP_DIR", "SITE_PASSCODE_FILE", "SITE_PASSCODE", "ENABLE_LOCAL_TEST_AUTH", "DATABASE_URL"):
        monkeypatch.delenv(f"TRIPWRIGHT_{name}", raising=False)
    monkeypatch.setenv("TRIPWRIGHT_HOST", "127.0.0.1")
    monkeypatch.setenv("TRIPWRIGHT_PUBLIC_ORIGIN", origin)
    monkeypatch.setenv("TRIPWRIGHT_DATA_DIR", str(directory))
    monkeypatch.setenv("TRIPWRIGHT_UNIFIED_WORKSPACE", "1")


class Browser(httpx.Client):
    def __init__(self, base_url: str) -> None:
        super().__init__(base_url=base_url, follow_redirects=True, timeout=30, headers={"Accept-Language": "en"},
                         event_hooks={"request": [self._say_where_from]})

    def _say_where_from(self, request: httpx.Request) -> None:
        if request.method == "POST":
            request.headers.setdefault("Origin", str(self.base_url).rstrip("/"))

    def click_sign_in(self, page: httpx.Response, provider: str) -> httpx.Response:
        link = re.search(rf'href="(/auth/oauth/{provider}/start[^"]*)"', page.text)
        assert link, f"no {provider} button on the page"
        return self.get(unescape(link[1]))

    def sign_in(self, provider: str = "github", next_path: str = "/") -> httpx.Response:
        return self.click_sign_in(self.get("/auth/login", params={"next": next_path}), provider)

    def answer_consent(self, page: httpx.Response, action: str) -> httpx.Response:
        assert page.url.path == "/oauth/authorize" and page.status_code == 200, page.text
        fields = {unescape(k): unescape(v) for k, v in re.findall(r'type="hidden" name="([^"]+)" value="([^"]*)"', page.text)}
        return self.post("/oauth/authorize", data={**fields, "action": action}, follow_redirects=False,
                         headers={"Origin": str(self.base_url).rstrip("/")})
