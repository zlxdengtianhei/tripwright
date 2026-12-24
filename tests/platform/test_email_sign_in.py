"""Signing in with a code sent by email: over real HTTP, with a mail server on this computer. People and addresses are made up."""
from __future__ import annotations

import re
import sqlite3
import threading
from concurrent.futures import ThreadPoolExecutor
from html import unescape
from urllib.parse import parse_qs, urlsplit

import httpx
import pytest
from mail_fakes import PASSWORD, SENDER, USERNAME, FakeMailServer, certificate
from oauth_fakes import Browser, FakeVendor, configure, free_port, serve
from test_connected_apps import App

from tripwright.platform import mail
from tripwright.platform.auth import AuthError
from tripwright.platform.cloud_server import build_staging_app_from_env
from tripwright.platform.email_codes import CODE_TTL_S, DAY_S, HOUR_S, TRIES, EmailCodes, EmailRefused, EmailLimits, mailbox_of, read_address

NORA, OMAR = "nora@harbour.example", "omar@harbour.example"


# --- the codes, by the clock -----------------------------------------------------------------------------------------


class Desk:
    """The codes of one site, with a clock to set and a restart."""

    def __init__(self, path, **limits) -> None:
        self.path, self.now, self.limits = path, 1_800_000_000.0, EmailLimits(**limits)
        self.open()

    def open(self) -> None:
        self.codes = EmailCodes(self.path, b"k" * 32, limits=self.limits, clock=lambda: self.now)

    def ask(self, mailbox: str = NORA, browser: str = "laptop", network: str = "home", **more) -> str:
        with self.codes.sending(mailbox, browser=browser, network=network, **more) as code:
            return code

    def refusal(self, action, *what, **more) -> str:
        with pytest.raises(AuthError) as refused:
            action(*what, **more)
        return refused.value.code

    def enter(self, code: str, mailbox: str = NORA, browser: str = "laptop", **more) -> str:
        """The refusal, or nothing when the code was right."""
        try:
            self.codes.redeem(mailbox, code, browser=browser, **more)
        except AuthError as refused:
            return refused.code
        return ""


@pytest.fixture
def desk(tmp_path):
    def open_desk(**limits) -> Desk:
        return Desk(tmp_path / "identities.sqlite", **limits)
    return open_desk


def other(code: str) -> str:
    return f"{(int(code) + 1) % 10**6:06d}"


def test_a_code_works_once_for_ten_minutes_and_after_a_restart(desk):
    desk = desk()
    code = desk.ask()
    assert re.fullmatch(r"\d{6}", code)
    desk.open()
    assert desk.enter(f" {code[:3]} {code[3:]} ") == ""
    assert desk.enter(code) == "email_code_expired"
    code = desk.ask()
    desk.now += CODE_TTL_S - 1
    assert desk.enter("１" + "２" * 5) in ("email_code_wrong", "")  # digits as a Chinese keyboard types them
    desk.now += 1
    assert desk.enter(code) == "email_code_expired"


def test_five_wrong_codes_end_it_and_what_is_not_a_code_is_not_counted(desk):
    desk = desk()
    code = desk.ask()
    assert [desk.enter(typed) for typed in ("", "12345", "1234567", "abcdef")] == ["email_code_format"] * 4
    assert [desk.enter(other(code)) for _ in range(TRIES)] == ["email_code_wrong"] * (TRIES - 1) + ["email_code_spent"]
    assert desk.enter(code) == "email_code_expired"


def test_a_code_is_worth_nothing_in_another_browser_and_nobody_else_can_use_up_its_tries(desk):
    desk = desk()
    code = desk.ask()
    assert [desk.enter(typed, browser="stranger") for typed in (code, *[other(code)] * 9)] == ["email_code_expired"] * 10
    assert desk.enter(code) == ""


def test_the_next_code_ends_the_one_before(desk):
    desk = desk()
    first, second = desk.ask(), desk.ask(browser="phone")
    assert desk.enter(first) == "email_code_expired" and desk.enter(second, browser="phone") == ""


def test_of_two_emails_sent_at_the_same_moment_the_later_one_counts_whichever_arrives_first(desk):
    desk = desk()
    with desk.codes.sending(NORA, browser="laptop", network="home") as first:
        second = desk.ask()
    assert desk.enter(second) == "" and desk.enter(first) == "email_code_expired"


def test_a_code_does_only_what_it_was_asked_for(desk):
    desk = desk()
    code = desk.ask(for_user="usr_1")
    assert desk.enter(code) == desk.enter(code, for_user="usr_2") == "link_session_changed"
    assert desk.enter(code, for_user="usr_1") == ""


def test_an_address_and_a_network_wait_an_hour_and_the_site_a_day_also_after_a_restart(desk):
    desk = desk(address_hour=3, network_hour=5, site_day=8)
    for _ in range(3):
        desk.ask()
        desk.now += 60
    with pytest.raises(EmailRefused) as refused:
        desk.ask()
    assert (refused.value.code, refused.value.facts) == ("email_often", {"minutes": 57})
    desk.open()
    assert desk.refusal(desk.ask) == "email_often"
    desk.ask(OMAR), desk.ask(OMAR)
    assert desk.refusal(desk.ask, "ada@harbour.example") == "email_network"
    for number in range(3):
        desk.ask(f"a{number}@harbour.example", network="office")
    desk.open()
    assert desk.refusal(desk.ask, "b@harbour.example", network="cafe") == "email_day_full"
    desk.now += HOUR_S
    assert desk.refusal(desk.ask) == "email_day_full"
    desk.now += DAY_S - HOUR_S
    assert desk.ask()


def test_people_asking_at_the_same_moment_cannot_pass_the_limit_of_the_day(desk):
    desk = desk(site_day=5)
    start = threading.Barrier(8)

    def one(number: int) -> str:
        start.wait()
        try:
            return desk.ask(f"a{number}@harbour.example", network=str(number))
        except EmailRefused as refused:
            return refused.code

    with ThreadPoolExecutor(8) as pool:
        assert sorted(pool.map(one, range(8)))[5:] == ["email_day_full"] * 3


def test_an_email_the_server_refused_is_not_counted_and_leaves_the_code_before_it_alone(desk):
    desk = desk(address_hour=2, network_hour=4, site_day=2)
    code = desk.ask()
    for _ in range(3):
        with pytest.raises(mail.NotMailed), desk.codes.sending(NORA, browser="laptop", network="home"):
            raise mail.NotMailed
    assert desk.enter(code) == ""
    assert desk.refusal(desk.ask) == "email_network", "failures count for the network, or it could make the server try for ever"
    with pytest.raises(mail.MailError), desk.codes.sending(NORA, browser="laptop", network="office"):
        raise mail.MailError  # it may have arrived
    assert desk.refusal(desk.ask, network="cafe") == "email_often"
    assert desk.refusal(desk.ask, OMAR, network="cafe") == "email_day_full"


def test_new_codes_do_not_buy_more_guesses(desk):
    desk = desk(wrong_day=2 * TRIES)
    for _ in range(2):
        code = desk.ask()
        for _ in range(TRIES):
            desk.enter(other(code))
    assert desk.refusal(desk.ask) == "email_guesses"
    desk.now += HOUR_S
    assert desk.refusal(desk.ask, browser="phone", network="cafe") == "email_guesses"
    assert desk.ask(OMAR)
    desk.now += DAY_S
    code = desk.ask()
    desk.enter(other(code)), desk.enter(code)
    assert [row[0] for row in sqlite3.connect(desk.path).execute("SELECT wrong FROM email_codes")] == [0], "the owner came: start again"


def test_the_database_names_nobody_and_forgets_after_a_day(desk):
    desk = desk()
    code = desk.ask(browser="laptop", network="203.0.113.9", for_user="usr_1")
    stored = b"".join(path.read_bytes() for path in desk.path.parent.iterdir())
    for secret in (code, "nora", "harbour", "203.0.113.9", "laptop", "usr_1"):
        assert secret.encode() not in stored
    desk.now += DAY_S
    desk.codes.expire()
    assert sqlite3.connect(desk.path).execute("SELECT COUNT(*) FROM email_codes").fetchone() == (0,)


# --- addresses -------------------------------------------------------------------------------------------------------


@pytest.mark.parametrize("typed, answer", [
    (" Nora.Example@Harbour.Example ", "nora.example@harbour.example"), ("n+trip@mail.harbour.example", "n+trip@mail.harbour.example"),
    ("13800000000@163.com", "13800000000@163.com"),
    ("", "email_invalid"), ("nora", "email_invalid"), ("nora@harbour", "email_invalid"), ("nora@@harbour.example", "email_invalid"),
    ("no ra@harbour.example", "email_invalid"), ("nora@harbour.example\nBcc: x@y.example", "email_invalid"), (".nora@harbour.example", "email_invalid"),
    ("nora@-harbour.example", "email_invalid"), ("x" * 65 + "@harbour.example", "email_invalid"), ("nora@" + "x" * 250 + ".example", "email_invalid"),
    ("nora@mailinator.com", "email_disposable"), ("nora@deep.down.mailinator.com", "email_disposable"), ("nora@mailinator.com.harbour.example", "nora@mailinator.com.harbour.example"),
])
def test_what_is_taken_as_an_address(typed, answer):
    try:
        assert read_address(typed) == answer
    except EmailRefused as refused:
        assert refused.code == answer


@pytest.mark.parametrize("address, mailbox", [
    ("n.o.r.a+1@gmail.com", "nora@gmail.com"), ("nora@googlemail.com", "nora@gmail.com"), ("n.ora+x@outlook.com", "n.ora@outlook.com"),
    ("n.ora+x@harbour.example", "n.ora+x@harbour.example"), ("+x@icloud.com", "+x@icloud.com"),
])
def test_one_mailbox_is_one_account_only_where_the_provider_says_so(address, mailbox):
    assert mailbox_of(address) == mailbox


def test_a_name_that_no_dns_knows_is_told_from_one_without_an_answer(monkeypatch):
    import socket

    for error, exists in ((socket.EAI_NONAME, False), (socket.EAI_NODATA, True), (socket.EAI_AGAIN, True)):
        def answer(*_args, error=error, **_kwargs):
            raise socket.gaierror(error, "")
        monkeypatch.setattr(socket, "getaddrinfo", answer)
        assert mail.domain_exists("harbour.example") is exists


# --- the mail server -------------------------------------------------------------------------------------------------


@pytest.fixture(scope="module")
def cert(tmp_path_factory):
    return certificate(tmp_path_factory.mktemp("cert"))


EMAIL = mail.Email(NORA, "123456 是你的码", "码：123456\n", "<p>码：<b>123456</b></p>")


@pytest.mark.parametrize("tls_from_the_start", [False, True])
def test_an_email_goes_out_over_tls_either_way(cert, monkeypatch, tls_from_the_start):
    monkeypatch.setenv("SSL_CERT_FILE", cert[0])
    server = FakeMailServer(cert, tls_from_the_start=tls_from_the_start)
    with server.running() as port:
        monkeypatch.setattr(mail, "TLS_FROM_THE_START", {port} if tls_from_the_start else set())
        mail.SmtpMailer("localhost", port, USERNAME, PASSWORD, SENDER).send(EMAIL)
    [got] = server.inbox
    assert (got["To"], got["From"], got["Subject"], got["Auto-Submitted"]) == (NORA, SENDER, EMAIL.subject, "auto-generated")
    assert got.as_bytes().isascii() and got["Message-ID"].endswith("@mail.example.org>") and got["Date"]
    assert "123456" in got.get_body(("plain",)).get_content() and "<b>123456</b>" in got.get_body(("html",)).get_content()


@pytest.mark.parametrize("answers, kind", [
    ({"AUTH": "535 no"}, mail.NotMailed), ({"RCPT": f"550 no such person {NORA}"}, mail.NotMailed), ({"MAIL": "451 later"}, mail.NotMailed),
    ({"DATA": "452 daily quota"}, mail.NotMailed), ({"STARTTLS": "454 no"}, mail.NotMailed), ({"EHLO": "hang up"}, mail.NotMailed),
    ({"sent": "hang up"}, mail.MailError),
])
def test_whether_a_failed_email_can_still_arrive_is_told_apart_and_no_address_is_logged(cert, monkeypatch, caplog, answers, kind):
    monkeypatch.setenv("SSL_CERT_FILE", cert[0])
    server = FakeMailServer(cert)
    server.answers = answers
    with server.running() as port, pytest.raises(mail.MailError) as failed:
        mail.SmtpMailer("localhost", port, USERNAME, PASSWORD, SENDER, timeout=3).send(EMAIL)
    assert type(failed.value) is kind and not server.inbox
    assert "an email was not sent" in caplog.text and "nora" not in caplog.text and PASSWORD not in caplog.text


def test_the_password_never_goes_to_a_server_without_tls_or_with_a_stranger_s_certificate(cert, monkeypatch, tmp_path):
    server = FakeMailServer(cert)
    with server.running() as port:
        mailer = mail.SmtpMailer("localhost", port, USERNAME, PASSWORD, SENDER, timeout=3)
        monkeypatch.setenv("SSL_CERT_FILE", certificate(tmp_path)[0])
        with pytest.raises(mail.NotMailed):
            mailer.send(EMAIL)
        monkeypatch.setenv("SSL_CERT_FILE", cert[0])
        server.offers_tls = False
        with pytest.raises(mail.NotMailed):
            mailer.send(EMAIL)
    assert not server.inbox


# --- the site --------------------------------------------------------------------------------------------------------


class Site:
    def __init__(self, base, vendor, mails, directory, app) -> None:
        self.base, self.vendor, self.mails, self.directory, self.app = base, vendor, mails, directory, app

    def visitor(self, lang: str = "en") -> Visitor:
        visitor = Visitor(self.base)
        visitor.headers["Accept-Language"] = lang
        visitor.mails = self.mails
        return visitor


class Visitor(Browser):
    """A browser whose person can read the mail server's emails."""

    mails: FakeMailServer

    def press(self, page: httpx.Response, action: str, nth: int = 0, **typed) -> httpx.Response:
        """Fill in one of the page's forms and send it, with everything it carries along."""
        form = re.findall(rf'<form[^>]*action="{action}"[^>]*>(.*?)</form>', page.text, re.S)[nth]
        fields = {unescape(name): unescape(value) for name, value in re.findall(r'<input type="hidden" name="([^"]+)" value="([^"]*)"', form)}
        return self.post(action, data={**fields, **typed})

    def ask(self, address: str, next_path: str = "/") -> httpx.Response:
        return self.press(self.get("/auth/login", params={"next": next_path}), "/auth/email", email=address)

    def enter(self, page: httpx.Response, code: str) -> httpx.Response:
        return self.press(page, "/auth/email/code", code=code)

    def by_email(self, address: str, next_path: str = "/") -> httpx.Response:
        return self.enter(self.ask(address, next_path), self.mails.code_for(address))

    def add(self, address: str) -> httpx.Response:
        page = self.press(self.get(re.search(r'href="(/auth/email)"', self.get("/account").text)[1]), "/auth/email", email=address)
        return self.enter(page, self.mails.code_for(address)) if page.url.path == "/auth/email/code" else page

    def me(self) -> dict:
        return self.get("/api/v1/auth/me").json()


def alert(page: httpx.Response) -> str:
    found = re.search(r'role="alert">(.*?)</p>', page.text, re.S)
    return unescape(re.sub("<[^>]+>", "", found[1])) if found else ""


def start_site(monkeypatch, tmp_path, cert, *, limits: dict[str, str] | None = None):
    """A context manager: the whole site as it is started for real, with a stand-in for Google, GitHub and the mail server."""
    from contextlib import contextmanager

    @contextmanager
    def running():
        vendor, mails, directory, port = FakeVendor(), FakeMailServer(cert), tmp_path / "site", free_port()
        with serve(vendor.app, free_port()) as at, mails.running() as smtp:
            vendor.install(monkeypatch, at)
            mails.install(monkeypatch, smtp, cert)
            for name, value in (limits or {}).items():
                monkeypatch.setenv(f"TRIPWRIGHT_EMAIL_{name}", value)
            configure(monkeypatch, directory, f"http://127.0.0.1:{port}")
            app = build_staging_app_from_env()
            with serve(app, port) as base:
                yield Site(base, vendor, mails, directory, app)
    return running()


@pytest.fixture
def site(tmp_path, monkeypatch, cert):
    with start_site(monkeypatch, tmp_path, cert, limits={"NETWORK_HOUR": "1000", "SITE_DAY": "1000"}) as running:
        yield running


def test_a_new_visitor_signs_in_and_lands_where_they_were_going(site):
    nora = site.visitor()
    page = nora.ask(NORA, "/example?day=2")
    assert page.url.path == "/auth/email/code" and NORA in page.text and not alert(page)
    email = site.mails.last_to(NORA)
    code = site.mails.code_for(NORA)
    assert email["Subject"] == f"{code} is your TripWright sign-in code"
    for part in (email.get_body((kind,)).get_content() for kind in ("plain", "html")):
        assert code in part and urlsplit(site.base).netloc in part and "10 minutes" in part and "ignore this email" in part
    done = nora.enter(page, code)
    assert (done.url.path, done.url.query) == ("/example", b"day=2")
    assert ">nora<" in done.text and nora.me()["identities"] == [
        {**nora.me()["identities"][0], "provider": "email", "external_id": NORA}]
    again = site.visitor("zh-CN")
    assert again.by_email("NORA@harbour.example").url.path == "/" and again.me()["user"] == nora.me()["user"]
    assert site.mails.last_to(NORA)["Subject"].endswith("是你的 TripWright 登录验证码")
    assert "10 分钟" in site.mails.last_to(NORA).get_body(("plain",)).get_content()


def test_the_site_says_the_same_to_someone_with_and_without_an_account(site):
    site.visitor().by_email(NORA)
    pages = []
    for address in (NORA, OMAR):
        visitor = site.visitor()
        page = visitor.ask(address)
        wrong = visitor.enter(page, other(site.mails.code_for(address)))
        pages.append([re.sub("nora|omar", "", one.text) for one in (page, wrong)] + [(page.status_code, wrong.status_code, len(page.history))])
    assert pages[0] == pages[1]


def test_an_ai_app_that_asks_for_sign_in_goes_on_after_the_code(site):
    app, nora = App(site.base), site.visitor()
    ask = {"response_type": "code", "client_id": app.client_id, "redirect_uri": app.callback, "state": "s", "code_challenge": "c" * 43,
           "code_challenge_method": "S256", "resource": f"{site.base}/mcp"}
    login = nora.get("/oauth/authorize", params=ask)
    assert login.url.path == "/auth/login"
    consent = nora.enter(nora.press(login, "/auth/email", email=NORA), site.mails.code_for(NORA))
    assert consent.url.path == "/oauth/authorize" and "signed in as nora." in consent.text
    answer = nora.answer_consent(consent, "approve")
    assert parse_qs(urlsplit(answer.headers["location"]).query)["code"]
    app.connect(nora)
    seen = app.http.get("/api/v1/auth/me", headers={"Authorization": f"Bearer {app.access}"})
    assert "nora" not in seen.text, "an app was allowed to use trips, not to read an email address"


@pytest.mark.parametrize("address", ["https://evil.example", "//evil.example", "/\\evil.example"])
def test_the_way_back_stays_on_this_site(site, address):
    assert site.visitor().by_email(NORA, address).url.path == "/"
    nora = site.visitor()
    nora.ask(NORA)
    page = nora.get("/auth/email/code", params={"next": address})  # a link somebody else sent
    assert nora.enter(page, site.mails.code_for(NORA)).url.path == "/"


def test_wrong_used_up_and_foreign_codes_each_get_a_sentence_and_a_way_on(site):
    nora, stranger = site.visitor(), site.visitor()
    page, code = nora.ask(NORA, "/connect"), site.mails.code_for(NORA)
    said = [alert(nora.enter(page, other(code))) for _ in range(TRIES)]
    assert [f"Tries left: {left}" in sentence for left, sentence in zip((4, 3, 2, 1), said, strict=False)] == [True] * 4
    assert "After 5 wrong tries" in said[4] and "expired" in alert(nora.enter(page, code))
    gone = nora.enter(page, code)
    assert 'name="code"' not in gone.text and NORA in gone.text, "only a new code helps now"
    again = nora.press(gone, "/auth/email")
    assert again.url.path == "/auth/email/code"
    stranger.cookies.set("tw_signin_email", nora.cookies["tw_signin_email"])
    assert "another browser" in alert(stranger.enter(page, site.mails.code_for(NORA)))
    assert nora.enter(again, site.mails.code_for(NORA)).url.path == "/connect"
    assert nora.press(again, "/auth/email/code", code="123456").url.path == "/auth/email/code"


def test_an_address_that_cannot_be_used_is_said_and_kept_in_the_field(site):
    for typed, words in (("nora@harbour", "complete email address"), ("nora@mailinator.com", "temporary address"), ("nora@gmail.con", "no email domain called gmail.con")):
        page = site.visitor().ask(typed)
        assert page.status_code == 400 and words in alert(page) and f'value="{typed}"' in page.text and "/auth/oauth/github/start" in page.text
    assert "一次性邮箱" in alert(site.visitor("zh").ask("nora@mailinator.com")) and not site.mails.inbox


def test_the_limits_are_said_with_the_other_ways_to_sign_in(tmp_path, monkeypatch, cert):
    with start_site(monkeypatch, tmp_path, cert, limits={"SITE_DAY": "11"}) as site:
        nora = site.visitor()
        for _ in range(3):
            page = nora.ask(NORA)
        code = site.mails.code_for(NORA)
        held = nora.press(page, "/auth/email")
        assert held.status_code == 429 and "newest email" in alert(held) and "with GitHub or Google" in alert(held)
        assert nora.enter(held, code).url.path == "/", "being told to wait does not end the code that is there"
        assert "ask again in 60 minutes" in alert(site.visitor().ask(NORA)) and len(site.mails.inbox) == 3
        for number in range(7):
            site.visitor().ask(f"a{number}@harbour.example")
        network = site.visitor("zh").ask("ada@harbour.example")
        assert "你现在用的网络" in alert(network) and "分钟再要。也可以用 GitHub 或 Google 登录。" in alert(network) and network.url.path == "/auth/email"
        # The day is counted over all networks.
        from_elsewhere = httpx.Client(base_url=site.base, headers={"X-Forwarded-For": "2001:db8:1:2::1", "Origin": site.base, "Accept-Language": "en"})
        assert from_elsewhere.post("/auth/email", data={"email": "ada@harbour.example"}).status_code == 303
        full = from_elsewhere.post("/auth/email", data={"email": "eve@harbour.example"})
        assert full.status_code == 429 and "come back tomorrow" in alert(full) and "with GitHub or Google" in alert(full)
        assert site.visitor().sign_in("github").url.path == "/"


def test_a_mail_server_that_fails_is_said_and_does_not_touch_the_other_ways(site):
    site.mails.answers = {"AUTH": "535 no"}
    page = site.visitor().ask(NORA)
    assert page.status_code == 502 and "could not be sent" in alert(page) and "with GitHub or Google" in alert(page)
    assert site.visitor().sign_in("google").url.path == site.visitor().sign_in("github").url.path == "/"
    site.mails.answers = {}
    assert [site.visitor().ask(NORA).status_code for _ in range(3)] == [200] * 3, "what was not sent is not counted"


def test_another_site_can_neither_have_emails_sent_nor_enter_a_code(site):
    nora = site.visitor()
    page = nora.ask(NORA)
    for headers in ({"Origin": "https://evil.example"}, {"Sec-Fetch-Site": "cross-site"}):
        for path, data in (("/auth/email", {"email": OMAR}), ("/auth/email/code", {"code": site.mails.code_for(NORA)})):
            assert nora.post(path, data=data, headers=headers).status_code == 403
    assert len(site.mails.inbox) == 1 and nora.enter(page, site.mails.code_for(NORA)).url.path == "/"


# --- one more way into an account ------------------------------------------------------------------------------------


def trip_of(browser: Browser, title: str) -> str:
    made = browser.post("/api/v1/trips", json={"title": title, "areas": ["Example Bay"]})
    assert made.status_code == 201, made.text
    return made.json()["trip_id"]


def test_an_address_added_on_the_account_page_opens_the_same_account(site):
    nora = site.visitor()
    nora.sign_in("github")
    trip = trip_of(nora, "Nora's week")
    added = nora.add(NORA)
    assert added.url.path == "/account" and f"Email: {NORA}" in added.text and "Nora Example" in added.text and 'href="/auth/email"' not in added.text
    assert "add this address" in site.mails.last_to(NORA).get_body(("plain",)).get_content()
    by_email = site.visitor()
    assert trip in by_email.by_email(NORA).text and by_email.me()["user"] == nora.me()["user"]


def test_someone_who_first_came_by_email_is_shown_the_way_to_the_older_account_and_it_works(site):
    before = site.visitor()
    before.sign_in("github")
    trip = trip_of(before, "Nora's week")
    nora = site.visitor()
    empty = nora.by_email(NORA)
    assert "Have you signed in with GitHub or Google before?" in empty.text and trip not in empty.text
    assert "Have you signed in with" not in before.get("/").text
    assert before.add(NORA).url.path == "/account"
    assert trip in nora.get("/").text and nora.me()["user"] == before.me()["user"], "the empty account became part of the older one"


def test_an_address_whose_account_has_trips_is_not_taken_from_it(site):
    omar, nora = site.visitor(), site.visitor()
    omar.by_email(NORA)
    trip = trip_of(omar, "Omar's week")
    assert "Have you signed in with" not in omar.get("/").text
    nora.sign_in("github")
    refused = nora.add(NORA)
    assert refused.status_code == 409 and "has trips" in alert(refused) and trip not in nora.get("/").text and trip in omar.get("/").text
    assert {one["provider"] for one in nora.me()["identities"]} == {"github"}


def test_adding_needs_the_same_person_from_start_to_end(site):
    assert site.visitor().get("/auth/email").url.path == "/auth/login"
    nora = site.visitor()
    nora.sign_in("github")
    page = nora.press(nora.get("/auth/email"), "/auth/email", email=NORA)
    site.vendor.github_user |= {"id": 1002, "login": "omar", "name": "Omar"}
    nora.sign_in("github")
    changed = nora.enter(page, site.mails.code_for(NORA))
    assert changed.status_code == 403 and "nothing was linked" in alert(changed)
    nora.post("/auth/logout")
    assert nora.enter(page, site.mails.code_for(NORA)).url.path == "/auth/login"
    assert nora.press(nora.ask(NORA), "/auth/email/code", code=site.mails.code_for(NORA), link="1").url.path == "/auth/login"


# --- names -----------------------------------------------------------------------------------------------------------


def test_an_account_without_another_name_is_called_by_its_address(site):
    gus = site.visitor()
    assert "<span>Account</span>" in gus.sign_in("google").text
    gus.add("gus.example+trips@gmail.com")
    assert "<span>gusexample</span>" in gus.get("/account").text


def test_an_address_never_becomes_the_name_of_a_traveler(site):
    nora = site.visitor()
    nora.by_email("13800000000@harbour.example")
    made = nora.post("/trips/new", data={"title": "Lake", "start": "2030-05-01", "end": "2030-05-02"})
    assert made.status_code == 200 and made.url.path.startswith("/trips/"), "the name of an address can be a phone number, which a trip does not take"
    plan = nora.get("/api/v1" + made.url.path).text
    assert "13800000000" not in plan


# --- settings --------------------------------------------------------------------------------------------------------


def test_a_site_without_a_mail_server_does_not_mention_email(tmp_path, monkeypatch):
    from starlette.testclient import TestClient

    FakeVendor().install(monkeypatch, "http://127.0.0.1:9")
    configure(monkeypatch, tmp_path, "https://trip.example.com")
    monkeypatch.setenv("TRIPWRIGHT_EMAIL_FROM", SENDER)  # what is left when only the server's name was taken out
    with TestClient(build_staging_app_from_env(), base_url="https://trip.example.com") as client:
        page = client.get("/auth/login").text
        assert "/auth/oauth/google/start" in page and 'type="email"' not in page
        assert client.get("/auth/email").status_code == client.get("/auth/email/code").status_code == 404
        assert "sign in by email" not in client.get("/privacy?lang=en").text


def test_the_privacy_page_names_the_server_that_carries_the_emails(site):
    assert "through localhost, which sees the address" in site.visitor().get("/privacy?lang=en").text


@pytest.mark.parametrize("setting, words", [
    ({"SMTP_PASSWORD": ""}, "TRIPWRIGHT_SMTP_PASSWORD"), ({"EMAIL_FROM": ""}, "TRIPWRIGHT_EMAIL_FROM"), ({"EMAIL_FROM": "nobody"}, "not an email address"),
    ({"SMTP_PORT": "smtps"}, "TRIPWRIGHT_SMTP_PORT"), ({"EMAIL_SITE_DAY": "0"}, "TRIPWRIGHT_EMAIL_SITE_DAY"),
])
def test_half_a_setting_stops_the_start_and_says_which_line(tmp_path, monkeypatch, cert, setting, words):
    configure(monkeypatch, tmp_path, "https://trip.example.com")
    FakeMailServer(cert).install(monkeypatch, 2587, cert)
    for name, value in setting.items():
        monkeypatch.setenv(f"TRIPWRIGHT_{name}", value)
    with pytest.raises(ValueError, match=words) as refused:
        build_staging_app_from_env()
    assert PASSWORD not in str(refused.value)


def test_the_password_can_come_from_a_file(tmp_path, monkeypatch, cert):
    configure(monkeypatch, tmp_path / "data", "https://trip.example.com")
    FakeMailServer(cert).install(monkeypatch, 2587, cert)
    monkeypatch.delenv("TRIPWRIGHT_SMTP_PASSWORD")
    (tmp_path / "smtp_password").write_text(PASSWORD + "\n")
    monkeypatch.setenv("TRIPWRIGHT_SMTP_PASSWORD_FILE", str(tmp_path / "smtp_password"))
    assert build_staging_app_from_env() is not None
