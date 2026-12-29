"""What a person connected can be seen and ended: over real HTTP, with made-up accounts and apps."""
from __future__ import annotations

import re
import sqlite3
import time
from html import unescape
from urllib.parse import parse_qs, urlsplit

import httpx
import pytest
from oauth_fakes import Browser, FakeTelegram, FakeVendor, configure, free_port, serve, telegram_launch

from tripwright.platform import oauth_clients
from tripwright.platform.auth import (
    AuthError,
    OAuthConfig,
    SQLiteIdentityStore,
    UnifiedAuthService,
    compute_pkce_s256,
)
from tripwright.platform.cloud_server import build_staging_app_from_env
from tripwright.platform.oauth_grants import OAuthGrantStore, RefreshGrant, hash_secret

CALLBACK = "https://chat.example.com/callback"
DOCUMENT_URL = "https://app.example.org/oauth/client.json"
VERIFIER = "v" * 64
_next_account = iter(range(5000, 6000))


@pytest.fixture(scope="module")
def world(tmp_path_factory):
    vendor, telegram = FakeVendor(), FakeTelegram()
    with pytest.MonkeyPatch.context() as patch, serve(vendor.app, free_port()) as at, serve(telegram.app, free_port()) as bot:
        vendor.install(patch, at)
        telegram.install(patch, bot)
        document = {"client_id": DOCUMENT_URL, "client_name": "Desk <b>App</b>", "redirect_uris": ["http://127.0.0.1/callback"]}
        patch.setattr(oauth_clients, "fetch_client_document", lambda _url: (document, "max-age=60"))
        port, directory = free_port(), tmp_path_factory.mktemp("cloud")
        configure(patch, directory, f"http://127.0.0.1:{port}")
        yield vendor, directory, port


@pytest.fixture(scope="module")
def running(world):
    vendor, _, port = world
    with serve(build_staging_app_from_env(), port) as base:
        yield base, vendor


def person(site, name: str = "Nora Example") -> Browser:
    base, vendor = site
    vendor.github_user = {"id": next(_next_account), "login": "someone", "name": name}
    browser = Browser(base)
    browser.sign_in()
    return browser


class App:
    """An AI app that was given nothing but the server's address."""

    def __init__(self, base: str, name: str = "Chat App", callback: str = CALLBACK, client_id: str = "") -> None:
        self.base, self.callback, self.http = base, callback, httpx.Client(base_url=base, timeout=60)
        self.client_id = client_id or self.http.post(
            "/oauth/register", json={"client_name": name, "redirect_uris": [callback]}).json()["client_id"]

    def approved_by(self, browser: Browser) -> str:
        page = browser.get("/oauth/authorize", params={
            "response_type": "code", "client_id": self.client_id, "redirect_uri": self.callback, "state": "s",
            "code_challenge": compute_pkce_s256(VERIFIER), "code_challenge_method": "S256", "resource": f"{self.base}/mcp"})
        return parse_qs(urlsplit(browser.answer_consent(page, "approve").headers["location"]).query)["code"][0]

    def token(self, **form) -> httpx.Response:
        return self.http.post("/oauth/token", data={"client_id": self.client_id, "resource": f"{self.base}/mcp", **form})

    def redeem(self, code: str) -> httpx.Response:
        return self.token(grant_type="authorization_code", code=code, redirect_uri=self.callback, code_verifier=VERIFIER)

    def connect(self, browser: Browser) -> App:
        answer = self.redeem(self.approved_by(browser))
        assert answer.status_code == 200, answer.text
        self.keep(answer)
        return self

    def keep(self, answer: httpx.Response) -> None:
        self.access, self.refresh = answer.json()["access_token"], answer.json()["refresh_token"]

    def refreshed(self) -> httpx.Response:
        return self.token(grant_type="refresh_token", refresh_token=self.refresh)

    def reads(self, access: str = "") -> int:
        answer = self.http.post("/mcp", headers={"Authorization": f"Bearer {access or self.access}",
                                                 "Accept": "application/json, text/event-stream"},
                                json={"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": {"name": "state", "arguments": {}}})
        if answer.status_code == 401:
            assert "resource_metadata=" in answer.headers["www-authenticate"]  # tells the app how to ask again
        return answer.status_code


def listed(browser: Browser) -> dict[str, str]:
    """client_id -> what the page says about that app."""
    found = re.findall(r'<li><span>(.*?)</span><form method="post" action="/auth/apps/disconnect">.*?name="app" value="([^"]*)"',
                       browser.get("/account").text)
    return {unescape(app): text for text, app in found}


def disconnect(browser: Browser, app: App, **headers) -> httpx.Response:
    return browser.post("/auth/apps/disconnect", data={"app": app.client_id},
                        headers={"Origin": str(browser.base_url).rstrip("/"), **headers})


def test_disconnecting_ends_one_app_at_once_and_it_can_be_connected_again(running):
    nora = person(running)
    assert listed(nora) == {} and "No AI app is connected yet" in nora.get("/account").text
    chat, other = App(running[0]).connect(nora), App(running[0], "Other App").connect(nora)
    assert chat.reads() == other.reads() == 200
    assert "Chat App" in listed(nora)[chat.client_id] and "chat.example.com" in listed(nora)[chat.client_id]

    done = disconnect(nora, chat)
    assert done.url.path == "/account" and "can no longer read" in done.text
    assert chat.reads() == 401
    refused = chat.refreshed()
    assert refused.status_code == 400 and refused.json()["error"] == "invalid_grant"
    assert listed(nora).keys() == {other.client_id} and other.reads() == 200 and other.refreshed().status_code == 200
    assert nora.get("/api/v1/auth/me").status_code == 200

    old = chat.access
    chat.connect(nora)
    assert chat.reads() == 200 and chat.reads(old) == 401 and chat.client_id in listed(nora)


def test_every_connection_of_the_app_ends_with_it(running):
    nora = person(running)
    first = App(running[0]).connect(nora)
    second = App(running[0], client_id=first.client_id).connect(nora)
    second.keep(second.refreshed())
    waiting = first.approved_by(nora)
    assert len(listed(nora)) == 1
    disconnect(nora, first)
    assert first.reads() == second.reads() == 401
    assert first.redeem(waiting).json()["error"] == "invalid_grant"  # approved before, used after
    assert listed(nora) == {}


def test_only_the_person_on_this_site_can_disconnect(running):
    nora, stranger = person(running), person(running, "Bo Example")
    app = App(running[0]).connect(nora)
    assert "can no longer read" not in disconnect(stranger, app).text
    assert disconnect(Browser(running[0]), app).url.path == "/auth/login"
    assert disconnect(nora, app, Origin="https://evil.example").status_code == 403
    assert disconnect(nora, app, **{"Sec-Fetch-Site": "cross-site"}).status_code == 403
    by_app = app.http.post("/auth/apps/disconnect", data={"app": app.client_id}, headers={"Authorization": f"Bearer {app.access}"})
    assert by_app.headers["location"] == "/auth/login"
    looked = app.http.get("/account", headers={"Authorization": f"Bearer {app.access}"})  # nor read the account page
    assert looked.status_code == 303 and looked.headers["location"].startswith("/auth/login")
    assert app.reads() == 200 and app.client_id in listed(nora)


def test_signing_out_leaves_the_apps_and_says_so_beforehand(running):
    nora = person(running)
    app = App(running[0]).connect(nora)
    assert "They stay connected after you sign out" in nora.get("/account").text
    nora.post("/auth/logout")
    assert nora.get("/api/v1/auth/me").status_code == 401 and app.reads() == 200


@pytest.mark.parametrize("kind", ["access", "refresh"])
def test_an_app_can_end_its_own_connection(running, kind):
    base, _ = running
    metadata = httpx.get(f"{base}/.well-known/oauth-authorization-server").json()
    assert metadata["revocation_endpoint"] == f"{base}/oauth/revoke"
    nora = person(running)
    app, other = App(base).connect(nora), App(base).connect(nora)

    def revoke(**form) -> httpx.Response:
        return httpx.post(metadata["revocation_endpoint"], data=form)

    token = getattr(app, kind)
    assert revoke(token=token, client_id=other.client_id).status_code == 400 and app.reads() == 200
    assert revoke(client_id=app.client_id).json()["error"] == "invalid_request"
    assert revoke(token=token, client_id=app.client_id, token_type_hint="refresh_token").status_code == 200
    assert app.reads() == 401 and app.refreshed().status_code == 400
    assert revoke(token=token, client_id=app.client_id).status_code == revoke(token="unknown").status_code == 200
    assert listed(nora).keys() == {other.client_id} and other.reads() == 200


def test_apps_of_two_joined_accounts_are_listed_and_ended_together(running):
    base, _ = running
    phone = Browser(base)
    number = next(_next_account)
    phone.post("/api/v1/auth/telegram", json={"init_data": telegram_launch(number, "Nora")})
    web = person(running)
    from_phone, from_web = App(base, "Phone App").connect(phone), App(base, "Web App").connect(web)
    code = re.search(r'class="code">(\w{4}) (\w{4})<', web.post("/auth/link/new", data={"to": "telegram"}).text)
    code = code[1] + code[2]
    phone.post("/auth/link", data={"code": code, "act": "claim"})
    web.post("/auth/link", data={"code": code, "act": "confirm"})
    assert listed(web).keys() == listed(phone).keys() == {from_phone.client_id, from_web.client_id}
    assert from_phone.reads() == 200
    disconnect(web, from_phone)
    assert from_phone.reads() == 401 and from_phone.refreshed().status_code == 400 and from_web.reads() == 200
    disconnect(phone, from_web)
    assert from_web.reads() == 401 and listed(web) == {}


def test_the_page_shows_what_is_proven_about_an_app(running):
    nora = person(running)
    desk = App(running[0], client_id=DOCUMENT_URL, callback="http://127.0.0.1:41234/callback").connect(nora)
    shown = listed(nora)[desk.client_id]
    assert "Desk &lt;b&gt;App&lt;/b&gt;" in shown and "app.example.org" in shown and "on a computer" in shown
    chinese = nora.get("/account", headers={"Accept-Language": "zh"}).text
    assert ">AI 应用<" in chinese and "退出登录以后它们仍然连着" in chinese and "在电脑上运行的程序" in chinese
    assert "Disconnect" in nora.get("/privacy").text and "Disconnect" in nora.get("/connect").text


# The tables as they were before connections had names. A server in use has them, and the previous release may return to them.
BEFORE = """
CREATE TABLE oauth_clients (client_id TEXT PRIMARY KEY, metadata TEXT NOT NULL, client_secret_hash TEXT);
CREATE TABLE oauth_refresh_tokens (
    token_hash TEXT PRIMARY KEY, user_id TEXT NOT NULL, client_id TEXT NOT NULL, resource TEXT NOT NULL,
    scopes TEXT NOT NULL, family_id TEXT NOT NULL, expires_at REAL NOT NULL, used INTEGER NOT NULL DEFAULT 0
);
CREATE INDEX idx_oauth_refresh_family ON oauth_refresh_tokens(family_id);
"""


def test_an_app_connected_before_this_release_is_listed_and_ended_and_stays_ended_after_a_restart(tmp_path, monkeypatch, world):
    port = free_port()
    configure(monkeypatch, tmp_path, f"http://127.0.0.1:{port}")
    database = tmp_path / "identities.sqlite"
    with sqlite3.connect(database) as old:
        old.executescript(BEFORE)
    old.close()
    world[0].github_user = {"id": next(_next_account), "login": "nora", "name": "Nora"}
    with serve(build_staging_app_from_env(), port) as base:
        nora, app = Browser(base), App(base)
        nora.sign_in()
        user_id = nora.get("/api/v1/auth/me").json()["user"]["user_id"]
        config = OAuthConfig(issuer=base, resource_url=f"{base}/mcp")
        signer = UnifiedAuthService(SQLiteIdentityStore(database), oauth_config=config,
                                    token_secret=(tmp_path / "signing_secret").read_text().strip())
        app.access = signer.issue_access_token(user_id, client_id=app.client_id, scopes=("trip:read", "trip:write"))
        app.refresh = "twr_from_before"
        assert app.reads() == 401
        connected = time.time() - 3 * 86400
        with sqlite3.connect(database) as old:
            old.execute("INSERT INTO oauth_refresh_tokens VALUES (?, ?, ?, ?, 'trip:read', 'f1', ?, 0)",
                        (hash_secret(app.refresh), user_id, app.client_id, f"{base}/mcp", connected + 30 * 86400))
        old.close()
        assert app.reads() == 200
        shown = listed(nora)[app.client_id]
        assert "Chat App" in shown and "chat.example.com" in shown
        assert f"{time.gmtime(connected).tm_mday} " in shown and str(time.gmtime(connected).tm_year) in shown
        unnamed = app.access
        app.keep(app.refreshed())
        disconnect(nora, app)
        ended = app.access
    with serve(build_staging_app_from_env(), port) as base:
        assert app.reads(ended) == 401 and app.refreshed().status_code == 400 and listed(nora) == {}
        app.connect(nora)
        assert app.reads() == 200 and app.reads(ended) == app.reads(unnamed) == 401


def test_a_refresh_under_way_does_not_undo_a_disconnect(tmp_path):
    grants = OAuthGrantStore(tmp_path / "identities.sqlite")
    auth = UnifiedAuthService(grants=grants)
    user = auth.authenticate_identity("github", "1")
    grant = RefreshGrant(user.user_id, "app", "r", ("trip:read",), "f1", time.time() + 1000)
    grants.open_connection("first", grant, app_name="App", return_host="app.example.org", now=time.time())
    taken = grants.redeem_refresh_token("first", now=time.time(), check=lambda _grant: None)
    assert auth.disconnect_app(user.user_id, "app")
    assert not grants.extend_connection("second", taken)
    assert auth.connected_apps(user.user_id) == []
    with pytest.raises(AuthError):
        auth.exchange_refresh_token(refresh_token="second", client_id="app")
