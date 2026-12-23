"""Opening the site from Telegram, joining that account to a website one, and the bot itself."""
from __future__ import annotations

import re
import sys
from urllib.parse import parse_qs, urlsplit

import pytest
from oauth_fakes import BOT_TOKEN, Browser, FakeTelegram, FakeVendor, free_port, serve, telegram_launch
from starlette.testclient import TestClient

from tripwright.platform import telegram_setup
from tripwright.platform.cloud_server import build_staging_app_from_env
from tripwright.platform.telegram import TelegramBot


def configure(monkeypatch, directory, origin: str) -> None:
    for name in ("WORKSPACE_TRIP_DIR", "SITE_PASSCODE_FILE", "SITE_PASSCODE", "ENABLE_LOCAL_TEST_AUTH", "DATABASE_URL"):
        monkeypatch.delenv(f"TRIPWRIGHT_{name}", raising=False)
    monkeypatch.setenv("TRIPWRIGHT_HOST", "127.0.0.1")
    monkeypatch.setenv("TRIPWRIGHT_PUBLIC_ORIGIN", origin)
    monkeypatch.setenv("TRIPWRIGHT_DATA_DIR", str(directory))
    monkeypatch.setenv("TRIPWRIGHT_UNIFIED_WORKSPACE", "1")


@pytest.fixture(scope="module")
def running(tmp_path_factory):
    vendor, telegram = FakeVendor(), FakeTelegram()
    with (pytest.MonkeyPatch.context() as patch, serve(vendor.app, free_port()) as vendor_base,
          serve(telegram.app, free_port()) as telegram_base):
        vendor.install(patch, vendor_base)
        telegram.install(patch, telegram_base)
        port = free_port()
        configure(patch, tmp_path_factory.mktemp("cloud"), f"http://127.0.0.1:{port}")
        with serve(build_staging_app_from_env(), port) as base:
            yield base, vendor


@pytest.fixture
def site(running, monkeypatch):
    base, vendor = running
    monkeypatch.setattr(vendor, "github_user", dict(vendor.github_user))
    return base, vendor


def enter(browser: Browser, launch: str, **more):
    return browser.post("/api/v1/auth/telegram", json={"init_data": launch, **more})


def in_telegram(base: str, account_id: int, name: str) -> Browser:
    browser = Browser(base)
    assert enter(browser, telegram_launch(account_id, name)).status_code == 200
    return browser


def on_the_website(site, account_id: int, name: str) -> Browser:
    base, vendor = site
    vendor.github_user |= {"id": account_id, "name": name}
    browser = Browser(base)
    browser.sign_in("github")
    return browser


def make_trip(browser: Browser, title: str) -> str:
    page = browser.post("/trips/new", data={"title": title, "start": "2027-02-10", "end": "2027-02-11"})
    assert page.status_code == 200 and page.url.path.startswith("/trips/")
    return page.url.path


def trips(browser: Browser) -> set[str]:
    return {trip["title"] for trip in browser.get("/api/v1/trips").json()["trips"]}


def me(browser: Browser) -> str:
    return browser.get("/api/v1/auth/me").json()["user"]["user_id"]


def new_code(browser: Browser) -> str:
    page = browser.post("/auth/link/new", data={"to": "telegram"})
    return re.search(r'class="code">(\w{4}) (\w{4})<', page.text).expand(r"\1\2")


def test_a_signed_launch_opens_the_site_signed_in_and_the_trip_can_be_changed(site):
    base, _ = site
    browser = Browser(base)
    opened = enter(browser, telegram_launch(501, "Ada"), next="/")
    assert opened.json()["next"] == "/" and "access_token" not in opened.json()
    assert "My trips" in browser.get("/").text
    path = make_trip(browser, "Lake weekend")
    changed = browser.post(f"{path}/ai-edit", data={"add_block_text": "Row across the lake", "day_date": "2027-02-10", "block_start": "10:00"})
    assert changed.status_code == 200 and "Row across the lake" in changed.text
    # The next launch is the same person, on another device too.
    assert trips(in_telegram(base, 501, "Ada")) == {"Lake weekend"}
    assert trips(in_telegram(base, 502, "Bo")) == set()


@pytest.mark.parametrize("launch, error", [
    (telegram_launch(503, "Cy").replace("Cy", "Cz"), "invalid_signature"),
    (telegram_launch(503, "Cy", token="654321:another-bot"), "invalid_signature"),
    (telegram_launch(503, "Cy", age=301), "expired_init_data"),
    (telegram_launch(503, "Cy", age=-120), "expired_init_data"),
    (telegram_launch(503, "Cy") + "&auth_date=1", "invalid_init_data"),
    ("", "invalid_init_data"),
])
def test_launch_data_that_was_changed_or_is_old_opens_nothing(site, launch, error):
    browser = Browser(site[0])
    refused = enter(browser, launch)
    assert (refused.status_code, refused.json()["error"]) == (401, error)
    assert not browser.cookies and browser.get("/api/v1/trips").status_code == 401


def test_launch_works_again_within_its_five_minutes_but_not_from_another_site(site):
    launch = telegram_launch(504, "Di")
    first, again = Browser(site[0]), Browser(site[0])
    assert enter(first, launch).status_code == enter(again, launch).status_code == 200
    assert me(first) == me(again)
    stranger = Browser(site[0])
    stranger.headers["Origin"] = "https://evil.example"
    assert enter(stranger, launch).status_code == 403 and not stranger.cookies
    assert enter(first, launch, next="//evil.example/x").json()["next"] == "/"


def test_the_web_app_opens_before_anyone_is_known_and_only_telegram_may_frame_it(tmp_path, monkeypatch):
    configure(monkeypatch, tmp_path / "data", "https://trip.example")
    monkeypatch.setenv("TRIPWRIGHT_TG_BOT_TOKEN", BOT_TOKEN)
    (tmp_path / "shell").mkdir()
    (tmp_path / "shell/index.html").write_text("<!doctype html>app")
    monkeypatch.setenv("TRIPWRIGHT_WEB_SHELL_DIST", str(tmp_path / "shell"))
    with TestClient(build_staging_app_from_env(), base_url="https://trip.example") as client:
        shell = client.get("/app/?trip=not-mine")
        assert shell.status_code == 200 and shell.headers["cache-control"] == "private, no-store"
        assert shell.headers["content-security-policy"] == "frame-ancestors https://web.telegram.org"
        plain = client.post("/api/v1/auth/telegram", json={"init_data": telegram_launch(505, "Ed")}).headers["set-cookie"]
        assert "SameSite=lax" in plain and "Secure" in plain and "Partitioned" not in plain
        framed = client.post("/api/v1/auth/telegram", json={"init_data": telegram_launch(505, "Ed"), "framed": True}).headers["set-cookie"]
        assert "SameSite=none" in framed and "Secure" in framed and framed.endswith("; Partitioned")
        assert "frame-ancestors https://web.telegram.org" in client.get("/").headers["content-security-policy"]


def test_a_website_account_and_a_telegram_account_become_one_after_both_agree(site):
    web = on_the_website(site, 9101, "Fay Web")
    make_trip(web, "Made on the website")
    phone = in_telegram(site[0], 510, "Fay Phone")
    make_trip(phone, "Made in Telegram")
    assert 'href="/auth/link"' in phone.get("/").text and "/auth/oauth/" not in phone.get("/").text
    assert "Add Telegram" in web.get("/").text

    shown = web.post("/auth/link/new", data={"to": "telegram"})
    code = parse_qs(urlsplit(str(shown.url)).query)["code"][0]
    assert f"https://t.me/example_trip_bot?start={code}" in shown.text and shown.headers["refresh"]
    offer = phone.get("/auth/link", params={"code": f"{code[:4]} {code[4:].lower()}"})
    assert "Fay Web" in offer.text and "GitHub" in offer.text
    waiting = phone.post("/auth/link", data={"code": code, "act": "claim"})
    assert "One more step" in waiting.text and waiting.headers["refresh"]
    assert me(web) != me(phone), "one side alone must not join them"

    asked = web.get("/auth/link", params={"code": code})
    assert "Fay Phone" in asked.text and "Telegram" in asked.text and "refresh" not in asked.headers
    assert web.post("/auth/link", data={"code": code, "act": "confirm"}).url.path == "/"
    assert phone.get("/auth/link", params={"code": code}).url.path == "/"  # the waiting page moves on by itself
    assert me(web) == me(phone) == me(in_telegram(site[0], 510, "Fay Phone"))
    assert "Add Telegram" not in web.get("/").text and "/auth/link" not in phone.get("/").text
    assert trips(web) == trips(phone) == {"Made on the website", "Made in Telegram"}


def test_someone_elses_code_connects_nothing(site):
    owner = on_the_website(site, 9102, "Gil")
    make_trip(owner, "Private plans")
    thief = in_telegram(site[0], 511, "Hal")
    code = new_code(owner)
    assert thief.post("/auth/link", data={"code": code, "act": "claim"}).status_code == 200
    # Only the account that made the code can agree, and it is shown who asks.
    assert thief.post("/auth/link", data={"code": code, "act": "confirm"}).status_code == 404
    assert "Hal" in owner.get("/auth/link", params={"code": code}).text
    assert trips(thief) == set() and me(thief) != me(owner)
    third = in_telegram(site[0], 512, "Ivy")
    assert "already used" in third.post("/auth/link", data={"code": code, "act": "claim"}).text
    for wrong in ("ZZZZZZZZ", "", "<b>"):
        assert third.post("/auth/link", data={"code": wrong, "act": "claim"}).status_code == 404
    evil = {"Origin": "https://evil.example"}
    assert owner.post("/auth/link", data={"code": code, "act": "confirm"}, headers=evil).status_code == 403
    assert Browser(site[0]).get("/auth/link", params={"code": code}).url.path == "/auth/login"


def test_bot_answers_with_a_button_only_when_telegram_asks(site):
    base, _ = site
    browser, secret = Browser(base), {"X-Telegram-Bot-Api-Secret-Token": TelegramBot(BOT_TOKEN).webhook_secret}

    def say(text: str, language: str = "en", chat: str = "private"):
        return {"message": {"text": text, "from": {"language_code": language}, "chat": {"id": 77, "type": chat}}}

    def button(answer) -> dict:
        assert (answer["method"], answer["chat_id"]) == ("sendMessage", 77)
        return answer["reply_markup"]["inline_keyboard"][0][0]

    assert browser.post("/telegram/webhook", json=say("/trips")).status_code == 404
    opened = button(browser.post("/telegram/webhook", json=say("/start"), headers=secret).json())
    assert opened == {"text": "Open my trips", "web_app": {"url": f"{base}/app/"}}
    linked = button(browser.post("/telegram/webhook", json=say("/start ABCD2345", "zh-hans"), headers=secret).json())
    assert linked["text"] == "接上网站账号"
    assert parse_qs(urlsplit(linked["web_app"]["url"]).query) == {"next": ["/auth/link?code=ABCD2345"]}
    for silent in (say("hello", chat="group"), {"edited_message": {}}, {"message": "x"}):
        assert browser.post("/telegram/webhook", json=silent, headers=secret).json() == {}


def test_setup_sets_both_languages_twice_over_and_never_shows_the_secret(monkeypatch, capsys, caplog):
    caplog.set_level("DEBUG")
    telegram = FakeTelegram()
    with serve(telegram.app, free_port()) as base:
        telegram.install(monkeypatch, base)
        monkeypatch.setenv("TRIPWRIGHT_PUBLIC_ORIGIN", "https://trip.example")
        monkeypatch.setattr(sys, "argv", ["telegram_setup", "--dry-run"])
        telegram_setup.main()
        assert telegram.calls == []
        monkeypatch.setattr(sys, "argv", ["telegram_setup"])
        telegram_setup.main()
        first, telegram.calls = telegram.calls, []
        telegram_setup.main()
        assert [call for call in telegram.calls if call[0] != "getMe"] == [call for call in first if call[0] != "getMe"]
        sent = dict(first)
        assert sent["setChatMenuButton"]["menu_button"]["web_app"]["url"] == "https://trip.example/app/"
        assert sent["setWebhook"]["url"] == "https://trip.example/telegram/webhook"
        about = [body for method, body in first if method == "setMyShortDescription"]
        assert [body.get("language_code") for body in about] == [None, "zh"]
        assert all(len(body["short_description"]) <= 120 for body in about)
        shown = capsys.readouterr().out
        assert BOT_TOKEN not in shown and sent["setWebhook"]["secret_token"] not in shown and "example_trip_bot" in shown
        monkeypatch.setenv("TRIPWRIGHT_TG_BOT_TOKEN", "1:wrong")
        with pytest.raises(RuntimeError, match="refused setMyShortDescription: Unauthorized") as refused:
            telegram_setup.main()
        assert "1:wrong" not in str(refused.value)
    unreachable = TelegramBot(BOT_TOKEN)
    assert unreachable.username() is None
    with pytest.raises(RuntimeError) as offline:
        unreachable.call("getMe")
    assert BOT_TOKEN not in repr(offline.value) and offline.value.__cause__ is None
    assert BOT_TOKEN not in caplog.text
