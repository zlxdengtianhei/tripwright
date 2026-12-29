"""A site can let everybody in and keep AI apps to a few accounts. Real HTTP, made-up accounts and apps."""
from __future__ import annotations

import pytest
from oauth_fakes import Browser, FakeVendor, configure, free_port, serve
from test_connected_apps import CALLBACK, VERIFIER, App

from tripwright.platform.auth import compute_pkce_s256
from tripwright.platform.cloud_server import build_staging_app_from_env, read_app_accounts
from tripwright.platform.pages.text import TEXT

OFFERS = ("AI app", "/connect", "Claude", "ChatGPT", "/mcp")


@pytest.fixture
def outside(tmp_path, monkeypatch):
    vendor, port = FakeVendor(), free_port()
    with serve(vendor.app, free_port()) as at:
        vendor.install(monkeypatch, at)
        configure(monkeypatch, tmp_path / "site", f"http://127.0.0.1:{port}")
        yield vendor, port


def someone(base: str, vendor: FakeVendor, account: int) -> Browser:
    vendor.github_user = {"id": account, "login": f"user{account}", "name": f"Person {account}"}
    browser = Browser(base)
    browser.sign_in()
    return browser


def ask_to_connect(app: App, browser: Browser):
    return browser.get("/oauth/authorize", params={
        "response_type": "code", "client_id": app.client_id, "redirect_uri": CALLBACK, "state": "s",
        "code_challenge": compute_pkce_s256(VERIFIER), "code_challenge_method": "S256", "resource": f"{app.base}/mcp"})


def test_only_invited_accounts_connect_an_ai_app(outside, monkeypatch):
    vendor, port = outside
    monkeypatch.setenv("TRIPWRIGHT_AI_APP_ACCOUNTS", "github:700000001, github:700000003")
    app = build_staging_app_from_env()
    with serve(app, port) as base:
        invited, other = someone(base, vendor, 700000001), someone(base, vendor, 700000002)
        assert App(base).connect(invited).reads() == 200
        assert f"{base}/mcp" in invited.get("/connect").text and 'href="/connect"' in invited.get("/").text

        refused = ask_to_connect(App(base), other)
        assert refused.status_code == 403 and "Only invited accounts" in refused.text and 'name="action"' not in refused.text
        closed = other.get("/connect")
        assert closed.status_code == 403 and "Only invited accounts" in closed.text and "/mcp" not in closed.text
        user = other.get("/api/v1/auth/me").json()["user"]["user_id"]
        for own in (app.state.cloud_auth.issue_access_token(user, provider="telegram"),):
            answer = App(base).http.post("/mcp", headers={"Authorization": f"Bearer {own}", "Accept": "application/json, text/event-stream"},
                                         json={"jsonrpc": "2.0", "id": 1, "method": "tools/list"})
            assert (answer.status_code, answer.json()["error"]) == (403, "not_invited")

        # The website itself is for everybody, and does not send them to an app they cannot connect.
        made = other.post("/trips/new", data={"title": "Lake", "start": "2030-05-01", "end": "2030-05-02", "requirements": "No museums"})
        assert made.status_code == 200 and made.url.path.startswith("/trips/")
        visitor = Browser(base)
        for name, page in (("made", made.text), ("home", other.get("/").text), ("account", other.get("/account").text),
                           ("visitor", visitor.get("/").text), ("login", visitor.get("/auth/login").text)):
            found = [word for word in OFFERS if word in page]
            assert not found, (name, found, [page[max(0, page.find(word) - 80):page.find(word) + 120] for word in found])


def test_an_account_taken_off_the_list_loses_its_apps(outside, monkeypatch):
    vendor, port = outside
    with serve(build_staging_app_from_env(), port) as base:
        chat = App(base).connect(someone(base, vendor, 700000002))
        assert chat.reads() == 200
    monkeypatch.setenv("TRIPWRIGHT_AI_APP_ACCOUNTS", "github:700000001")
    with serve(build_staging_app_from_env(), port):
        assert chat.reads() == 403
        assert chat.http.get("/api/v1/trips", headers={"Authorization": f"Bearer {chat.access}"}).status_code in (401, 403)
    monkeypatch.delenv("TRIPWRIGHT_AI_APP_ACCOUNTS")
    with serve(build_staging_app_from_env(), port):
        assert chat.reads() == 200


@pytest.mark.parametrize("written, meant", [
    (None, None), ("", frozenset()), ("  ", frozenset()), ("github:12", {"github:12"}), ("github:12,google:ab-3\ntelegram:9", {"github:12", "google:ab-3", "telegram:9"})])
def test_how_the_list_is_written(monkeypatch, written, meant):
    monkeypatch.delenv("TRIPWRIGHT_AI_APP_ACCOUNTS", raising=False)
    if written is not None:
        monkeypatch.setenv("TRIPWRIGHT_AI_APP_ACCOUNTS", written)
    assert read_app_accounts() == meant


def test_a_name_instead_of_a_number_stops_the_start(monkeypatch):
    monkeypatch.setenv("TRIPWRIGHT_AI_APP_ACCOUNTS", "somebody")
    with pytest.raises(ValueError, match="provider:id"):
        read_app_accounts()


def test_a_text_that_does_without_apps_names_none():
    alone = {key: texts for key, texts in TEXT.items() if key.endswith(".alone")}
    assert alone and all(key.removesuffix(".alone") in TEXT for key in alone)
    assert not [key for key, texts in alone.items() for text in texts if "AI" in text or "/connect" in text or "应用" in text]
