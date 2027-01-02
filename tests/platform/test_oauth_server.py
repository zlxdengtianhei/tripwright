"""Sign in with an outside account, then let an AI app in, over real HTTP against stand-in GitHub and Google servers."""
from __future__ import annotations

import asyncio
import re
import time
from urllib.parse import parse_qs, urlsplit

import httpx
import httpx2
import pytest
from cryptography.hazmat.primitives.asymmetric import rsa
from mcp import ClientSession
from mcp.client.auth import OAuthClientProvider
from mcp.client.streamable_http import streamable_http_client
from mcp.shared.auth import AuthorizationCodeResult, OAuthClientMetadata
from oauth_fakes import CLIENT_ID, Browser, FakeVendor, configure, free_port, serve
from starlette.responses import HTMLResponse, JSONResponse
from starlette.testclient import TestClient

from tripwright.platform import oauth_clients
from tripwright.platform.auth import (
    AuthError,
    OAuthConfig,
    SQLiteIdentityStore,
    UnifiedAuthService,
    validate_redirect_uri,
    compute_pkce_s256,
)
from tripwright.platform.cloud_server import build_staging_app_from_env
from tripwright.platform.oauth_clients import ClientDirectory, fetch_client_document, redirect_uri_allowed
from tripwright.platform.oauth_grants import OAuthGrantStore
from tripwright.platform.oauth_login import safe_next_path

SEVEN_TOOLS = {"turn", "query", "propose", "commit", "result", "state", "explain"}
APP_CALLBACK = "http://127.0.0.1:43117/callback"
APP_DOCUMENT_URL = "https://app.example.com/oauth/client.json"
VERIFIER = "v" * 64


@pytest.fixture(scope="module")
def running(tmp_path_factory):
    vendor = FakeVendor()
    with pytest.MonkeyPatch.context() as patch, serve(vendor.app, free_port()) as vendor_base:
        vendor.install(patch, vendor_base)
        document = {"client_id": APP_DOCUMENT_URL, "client_name": "Example", "redirect_uris": ["http://127.0.0.1/callback"]}
        patch.setattr(oauth_clients, "fetch_client_document", lambda _url: (document, "max-age=60"))
        port = free_port()
        configure(patch, tmp_path_factory.mktemp("cloud"), f"http://127.0.0.1:{port}")
        with serve(build_staging_app_from_env(), port) as base:
            yield base, vendor


@pytest.fixture
def site(running, monkeypatch):
    base, vendor = running
    monkeypatch.setattr(vendor, "github_user", dict(vendor.github_user))
    monkeypatch.setattr(vendor, "google_claims", dict(vendor.google_claims))
    monkeypatch.setattr(vendor, "override", {})
    monkeypatch.setattr(vendor, "token_answer", None)
    return base, vendor


def register(browser: Browser, name: str = "Example App") -> str:
    answer = browser.post("/oauth/register", json={"client_name": name, "redirect_uris": [APP_CALLBACK]})
    assert answer.status_code == 201, answer.text
    return answer.json()["client_id"]


def ask(base: str, app: str, **changes) -> dict[str, str]:
    return {
        "response_type": "code", "client_id": app, "redirect_uri": APP_CALLBACK, "state": "app-state",
        "code_challenge": compute_pkce_s256(VERIFIER), "code_challenge_method": "S256", "resource": f"{base}/mcp",
    } | changes


def answered(response: httpx.Response) -> dict[str, str]:
    assert response.status_code == 303 and response.headers["location"].startswith(APP_CALLBACK), response.text
    return {key: value[0] for key, value in parse_qs(urlsplit(response.headers["location"]).query).items()}


class MemoryTokens:
    tokens = client = None

    async def get_tokens(self):
        return self.tokens

    async def set_tokens(self, tokens):
        self.tokens = tokens

    async def get_client_info(self):
        return self.client

    async def set_client_info(self, client):
        self.client = client


async def connect_ai_app(base: str, provider: str, work, *, document_url: str | None = None, tokens: MemoryTokens | None = None):
    """What a connector does with only the /mcp address; ``provider`` is the button the person presses. An app that already
    holds ``tokens`` connects without asking the person."""
    browser, tokens, landed = Browser(base), tokens or MemoryTokens(), {}

    def person(url: str) -> None:
        login = browser.get(url)
        assert login.url.path == "/auth/login"
        landed.update(answered(browser.answer_consent(browser.click_sign_in(login, provider), "approve")))

    async def open_browser(url: str) -> None:
        await asyncio.to_thread(person, url)

    async def wait_for_callback() -> AuthorizationCodeResult:
        return AuthorizationCodeResult(code=landed["code"], state=landed["state"], iss=landed["iss"])

    auth = OAuthClientProvider(
        f"{base}/mcp",
        OAuthClientMetadata(client_name="Example App", redirect_uris=[APP_CALLBACK]),
        tokens, open_browser, wait_for_callback, client_metadata_url=document_url,
    )
    async with (
        httpx2.AsyncClient(auth=auth, timeout=60) as http,
        streamable_http_client(f"{base}/mcp", http_client=http) as streams,
        ClientSession(streams[0], streams[1]) as session,
    ):
        await session.initialize()
        result = await work(session)
    return browser, tokens, result


async def list_and_call(session: ClientSession):
    names = {tool.name for tool in (await session.list_tools()).tools}
    return names, await session.call_tool("turn", {"text": "春天想去海边走三天"})


def test_official_client_connects_and_calls_a_tool_for_someone_with_no_trip_yet(site):
    base, _ = site
    browser, tokens, (names, turn) = asyncio.run(connect_ai_app(base, "github", list_and_call))
    assert names == SEVEN_TOOLS
    assert not turn.is_error and turn.structured_content["ctx_id"]
    me = browser.get("/api/v1/auth/me").json()
    assert [i["external_id"] for i in me["identities"]] == ["1001"]
    assert tokens.client.client_id.startswith("twc_") and tokens.tokens.refresh_token


def test_official_client_connects_by_document_url_with_google(site):
    base, _ = site
    _, tokens, (names, turn) = asyncio.run(connect_ai_app(base, "google", list_and_call, document_url=APP_DOCUMENT_URL))
    assert names == SEVEN_TOOLS and not turn.is_error
    assert tokens.client.client_id == APP_DOCUMENT_URL


def test_from_a_new_account_to_a_first_trip_without_opening_the_website(site):
    base, vendor = site
    vendor.github_user |= {"id": 1777}
    walk = {"id": "b1", "start": "10:00", "end": "11:00", "kind": "visit", "text": "Walk along the beach"}
    plan = {
        "id": "sea", "title": "A day by the sea", "start": "2030-05-01", "end": "2030-05-01", "timezone": "Europe/Stockholm",
        "areas": ["Example Bay"], "people": [{"id": "p1", "name": "Nora"}], "default_pace": "relaxed", "budgets": {},
        "places": [], "bookings": [],
        "days": [{
            "date": "2030-05-01", "title": "Arrive", "area": "Example Bay", "notes": None, "anchors": [],
            "plans": [{"id": "P1", "name": "Main", "note": None, "tracks": [{"subject": ["p1"], "blocks": [walk]}]}],
        }],
    }

    reads = [("state", {}), ("state", {"view": "day", "date": "2030-05-01"}), ("state", {"view": "trips"}),
             ("explain", {}), ("explain", {"version": 1})]

    async def save(session):
        assert {tool.name for tool in (await session.list_tools()).tools} == SEVEN_TOOLS
        for tool, arguments in reads:
            empty = await session.call_tool(tool, arguments)
            assert not empty.is_error and "no saved trip yet" in empty.structured_content["next_step"], (tool, arguments)
            assert "no saved trip yet" in empty.content[0].text
        assert (await session.call_tool("state", {"view": "nonsense"})).is_error
        turn = (await session.call_tool("turn", {"text": "Save this trip"})).structured_content
        draft = await session.call_tool("propose", {"ctx_id": turn["ctx_id"], "base_version": 0, "plan": plan})
        assert not draft.is_error, draft
        draft_id = draft.structured_content["draft_id"]
        saved = await session.call_tool("commit", {"draft_id": draft_id, "accept_unverified": True})
        for tool, arguments in reads:
            found = await session.call_tool(tool, arguments)
            assert not found.is_error and "next_step" not in found.structured_content, (tool, arguments)
        return saved

    browser, _, saved = asyncio.run(connect_ai_app(base, "github", save))
    assert not saved.is_error, saved
    assert [trip["title"] for trip in browser.get("/api/v1/trips").json()["trips"]] == ["A day by the sea"]


@pytest.mark.parametrize("answer, status, says", [
    (JSONResponse({"error": "bad_verification_code"}), 400, "Sign-in did not finish"),
    (JSONResponse({"error": "invalid_grant"}), 400, "Sign-in did not finish"),
    (JSONResponse({"error": "invalid_client"}), 502, "Our sign-in setup has a problem"),
    (HTMLResponse("<h1>Down</h1>", status_code=503), 502, "not responding"),
    (HTMLResponse("<h1>Hello</h1>"), 502, "not responding"),
])
@pytest.mark.parametrize("provider", ["github", "google"])
def test_provider_trouble_is_explained_and_signs_nobody_in(site, provider, answer, status, says):
    base, vendor = site
    vendor.token_answer = answer
    browser = Browser(base)
    page = browser.sign_in(provider)
    assert page.status_code == status and says in page.text
    assert browser.get("/api/v1/auth/me").status_code == 401


@pytest.mark.parametrize("path", ["/mcp", "/mcp/"])
def test_unauthenticated_mcp_call_says_where_to_sign_in(site, path):
    base, _ = site
    refused = httpx.post(f"{base}{path}", json={"jsonrpc": "2.0", "id": 1, "method": "initialize"})
    assert refused.status_code == 401
    pointer = re.search(r'resource_metadata="([^"]+)"', refused.headers["www-authenticate"])[1]
    resource = httpx.get(pointer).json()
    assert resource["resource"] == f"{base}/mcp"
    server = httpx.get(f"{resource['authorization_servers'][0]}/.well-known/oauth-authorization-server").json()
    assert server["issuer"] == resource["authorization_servers"][0]
    assert "none" in server["token_endpoint_auth_methods_supported"] and server["client_id_metadata_document_supported"]


def test_browser_session_alone_does_not_open_mcp(site):
    base, _ = site
    browser = Browser(base)
    browser.sign_in()
    assert browser.get("/api/v1/auth/me").status_code == 200
    assert browser.post("/mcp", json={"jsonrpc": "2.0", "id": 1, "method": "tools/list"}).status_code == 401


def test_each_account_sees_only_its_own_trips(site):
    base, vendor = site
    first, second = Browser(base), Browser(base)
    assert first.sign_in().url.path == "/"
    made = first.post("/api/v1/trips", json={"title": "Nora's week", "areas": ["Example Bay"]})
    assert made.status_code == 201, made.text
    vendor.github_user |= {"id": 1002, "login": "omar", "name": "Omar Example"}
    assert second.sign_in().url.path == "/"
    assert second.get("/api/v1/trips").json()["trips"] == []
    assert second.get(f"/api/v1/trips/{made.json()['trip_id']}").status_code == 404
    vendor.github_user |= {"id": 1001, "login": "renamed", "name": "New Name"}
    again = Browser(base)
    again.sign_in()
    assert again.get("/api/v1/auth/me").json()["user"] == first.get("/api/v1/auth/me").json()["user"]


@pytest.mark.parametrize("claims", [
    {"exp": 1_700_000_000}, {"aud": "another-app"}, {"iss": "https://evil.example"}, {"nonce": "another-sign-in"},
    {"nonce": None}, {"azp": "another-app"},
], ids=str)
def test_google_identity_that_does_not_check_out_is_refused(site, claims):
    base, vendor = site
    vendor.override = claims
    browser = Browser(base)
    assert browser.sign_in("google").status_code in (400, 403)
    assert browser.get("/api/v1/auth/me").status_code == 401


def test_nothing_google_says_about_a_person_is_kept_but_the_id(site, tmp_path_factory):
    base, vendor = site
    # Google would not send these two. They are long, because a short name turns up by chance among random ids.
    vendor.google_claims |= {"sub": "g-2700", "name": "Wilhelmina Example", "email": "wilhelmina@example.com"}
    browser = Browser(base)
    browser.sign_in("google")
    me = browser.get("/api/v1/auth/me").json()
    assert me["user"]["display_name"] == "" and [i["external_id"] for i in me["identities"]] == ["g-2700"]
    stored = b"".join(path.read_bytes() for path in tmp_path_factory.getbasetemp().rglob("*.sqlite*"))
    assert b"g-2700" in stored
    assert b"wilhelmina" not in stored.lower()


def test_a_name_kept_by_an_earlier_version_goes_at_the_next_google_sign_in(tmp_path):
    auth = UnifiedAuthService(SQLiteIdentityStore(tmp_path / "identities.sqlite"), token_secret="k" * 32)
    alone = auth.authenticate_identity("google", "g-1", display_name="violetta@example.com")
    both = auth.authenticate_identity("github", "1001", display_name="Violetta")
    auth.link_identity(both.user_id, "google", "g-2")
    assert auth.authenticate_identity("google", "g-1").user_id == alone.user_id
    assert auth.get_user(alone.user_id).display_name == ""
    assert auth.authenticate_identity("google", "g-2").display_name == "Violetta"


def test_the_name_google_from_an_earlier_version_goes_when_the_site_starts(tmp_path):
    path = tmp_path / "identities.sqlite"
    auth = UnifiedAuthService(SQLiteIdentityStore(path), token_secret="k" * 32)
    gus, nora = (auth.authenticate_identity(provider, "1", display_name="Google") for provider in ("google", "github"))
    assert auth.get_user(gus.user_id).display_name == "Google"
    auth = UnifiedAuthService(SQLiteIdentityStore(path), token_secret="k" * 32)
    assert (auth.get_user(gus.user_id).display_name, auth.get_user(nora.user_id).display_name) == ("", "Google")


def test_an_account_without_a_name_has_a_button_that_says_account_and_not_google(site):
    base, vendor = site
    vendor.google_claims |= {"sub": "g-2800"}
    gus = Browser(base)
    header = re.search(r'<a class="btn account".*?</a>', gus.sign_in("google").text)[0]
    assert "<span>Account</span>" in header and "Google" not in header
    account = gus.get("/account?lang=en")
    assert "You are signed in as" not in account.text and "<li>Google</li>" in account.text
    assert ">账号</span>" in gus.get("/account?lang=zh").text
    assert "private" in gus.get("/privacy").headers["cache-control"], "a page for someone signed in is not kept by a cache"


def test_google_identity_with_a_forged_signature_is_refused(site, monkeypatch):
    base, vendor = site
    monkeypatch.setattr(vendor, "signing_key", rsa.generate_private_key(public_exponent=65537, key_size=2048))
    browser = Browser(base)
    assert browser.sign_in("google").status_code == 400
    assert browser.get("/api/v1/auth/me").status_code == 401


def test_callback_works_once_and_only_in_the_browser_that_started(site):
    base, _ = site
    victim, attacker = Browser(base), Browser(base)
    start = attacker.get("/auth/oauth/github/start", follow_redirects=False)
    callback = httpx.get(start.headers["location"]).headers["location"]
    assert victim.get(callback).status_code == 400
    assert victim.get("/api/v1/auth/me").status_code == 401
    assert attacker.get(callback).status_code == 400, "a refused callback must not stay usable"

    start = attacker.get("/auth/oauth/github/start", follow_redirects=False)
    callback = httpx.get(start.headers["location"]).headers["location"]
    assert attacker.get(callback).status_code == 200
    assert attacker.get(callback).status_code == 400


def test_cancelling_at_the_provider_keeps_the_way_back(site):
    base, _ = site
    browser = Browser(base)
    start = browser.get("/auth/oauth/github/start", params={"next": "/trips/abc"}, follow_redirects=False)
    state = parse_qs(urlsplit(start.headers["location"]).query)["state"][0]
    page = browser.get("/auth/oauth/github/callback", params={"error": "access_denied", "state": state})
    assert page.status_code == 400 and "cancelled" in page.text and "%2Ftrips%2Fabc" in page.text


def test_consent_page_names_the_app_and_cannot_be_framed(site):
    base, _ = site
    browser = Browser(base)
    page = browser.sign_in(next_path=f"/oauth/authorize?{httpx.QueryParams(ask(base, register(browser)))}")
    assert "Example App" in page.text and "127.0.0.1" in page.text and "Nora Example" in page.text
    assert page.headers["x-frame-options"] == "DENY"
    assert "frame-ancestors 'none'" in page.headers["content-security-policy"]


def test_only_a_person_who_saw_the_page_can_allow(site):
    base, vendor = site
    browser = Browser(base)
    client_id = register(browser)
    browser.sign_in()
    query = ask(base, client_id)
    page = browser.get("/oauth/authorize", params=query)
    ticket = re.search(r'name="request" value="([^"]+)"', page.text)[1]
    allow = {"request": ticket, "action": "approve"}

    def post(who, data, **headers):
        return who.post("/oauth/authorize", data=data, headers=headers, follow_redirects=False)

    assert post(browser, {**query, "action": "approve"}).status_code == 400
    assert post(browser, allow, Origin="https://evil.example").status_code == 403
    assert post(browser, allow, **{"Sec-Fetch-Site": "cross-site"}).status_code == 403
    vendor.github_user |= {"id": 1003}
    other = Browser(base)
    other.sign_in()
    for stranger in (Browser(base), other):
        bounced = post(stranger, allow)
        assert bounced.status_code == 303 and bounced.headers["location"].startswith("/oauth/authorize?")
    assert post(browser, {"request": ticket}).status_code == 400
    denied = answered(post(browser, {"request": ticket, "action": "deny"}))
    assert denied == {"error": "access_denied", "iss": base, "state": "app-state"}
    assert answered(post(browser, allow)).keys() == {"code", "iss", "state"}


def test_unknown_app_or_foreign_return_address_never_redirects(site):
    base, _ = site
    browser = Browser(base)
    client_id = register(browser)
    browser.sign_in()
    for changes in ({"client_id": "never-registered"}, {"redirect_uri": "https://evil.example/cb"},
                    {"redirect_uri": "http://127.0.0.1:43117/other"}, {"redirect_uri": "http://localhost:43117/callback"}):
        assert browser.get("/oauth/authorize", params=ask(base, client_id, **changes),
                           follow_redirects=False).status_code == 400


@pytest.mark.parametrize("changes, error", [
    ({"scope": "admin:all"}, "invalid_scope"), ({"code_challenge_method": "plain"}, "invalid_request"),
    ({"resource": "https://other.example/mcp"}, "invalid_target"), ({"response_type": "token"}, "unsupported_response_type"),
])
def test_known_app_is_told_what_was_wrong(site, changes, error):
    base, _ = site
    browser = Browser(base)
    client_id = register(browser)
    browser.sign_in()
    told = answered(browser.get("/oauth/authorize", params=ask(base, client_id, **changes), follow_redirects=False))
    assert (told["error"], told["iss"], told["state"]) == (error, base, "app-state")


def test_code_is_useless_to_another_app_and_app_token_cannot_change_the_account(site):
    base, _ = site
    browser = Browser(base)
    client_id, other_id = register(browser), register(browser)
    browser.sign_in()
    page = browser.get("/oauth/authorize", params=ask(base, client_id))
    code = answered(browser.answer_consent(page, "approve"))["code"]
    form = {"grant_type": "authorization_code", "code": code, "client_id": client_id, "redirect_uri": APP_CALLBACK,
            "code_verifier": VERIFIER, "resource": f"{base}/mcp"}
    for changes in ({"client_id": other_id}, {"redirect_uri": "http://127.0.0.1:43117/other"}, {"code_verifier": "w" * 64}):
        refused = httpx.post(f"{base}/oauth/token", data=form | changes)
        assert (refused.status_code, refused.json()["error"]) == (400, "invalid_grant")
    issued = httpx.post(f"{base}/oauth/token", data=form)
    assert issued.status_code == 200
    bearer = {"Authorization": f"Bearer {issued.json()['access_token']}"}
    assert httpx.get(f"{base}/api/v1/trips", headers=bearer).status_code == 200
    body = {"code": "ABCD2345", "agree": True}
    assert httpx.post(f"{base}/api/v1/auth/link-claim", headers=bearer, json=body).status_code == 403


def test_the_account_page_needs_sign_in_and_holds_what_left_my_trips(site):
    base, vendor = site
    asked = Browser(base).get("/account", follow_redirects=False)
    assert asked.status_code == 303 and asked.headers["location"] == "/auth/login?next=%2Faccount"
    vendor.github_user |= {"id": 1502}
    browser = Browser(base)
    assert browser.sign_in("github", next_path="/account").url.path == "/account"
    mine, account = browser.get("/"), browser.get("/account")
    assert 'href="/account"' in mine.text and "private" in account.headers["cache-control"]
    for moved in ('href="/account/delete"', 'action="/auth/logout"', 'name="link"'):
        assert moved not in mine.text and moved in account.text
    assert "<li>GitHub</li>" in account.text
    signed_out = browser.post("/auth/logout")
    assert signed_out.url.path == "/auth/login" and browser.get("/account").url.path == "/auth/login"


def test_second_sign_in_can_be_added_but_never_taken_from_another_account(site):
    base, vendor = site
    vendor.github_user |= {"id": 1500}
    vendor.google_claims |= {"sub": "g-2500"}
    browser = Browser(base)
    browser.sign_in("github")
    me = browser.get("/api/v1/auth/me").json()
    assert browser.get("/auth/oauth/google/start", params={"link": "1"}).url.path == "/auth/login"
    assert browser.post("/auth/oauth/google/start", data={"link": "1"},
                        headers={"Origin": "https://evil.example"}).status_code == 403
    offered = re.findall(r'action="(/auth/oauth/[^"]+/start)"><input type="hidden" name="link" value="1">', browser.get("/account").text)
    assert offered == ["/auth/oauth/google/start"]
    assert browser.post("/auth/oauth/google/start", data={"link": "1", "next": "/account"}).url.path == "/account"
    assert 'name="link"' not in browser.get("/account").text
    assert {i["provider"] for i in browser.get("/api/v1/auth/me").json()["identities"]} == {"github", "google"}
    by_google = Browser(base)
    by_google.sign_in("google")
    assert by_google.get("/api/v1/auth/me").json()["user"] == me["user"]

    vendor.github_user |= {"id": 1501}
    newcomer = Browser(base)
    newcomer.sign_in("github")
    conflict = newcomer.post("/auth/oauth/google/start", data={"link": "1", "next": "/"})
    assert conflict.status_code == 409 and "already opens another TripWright account" in conflict.text
    assert {i["provider"] for i in newcomer.get("/api/v1/auth/me").json()["identities"]} == {"github"}


def test_linking_stops_when_the_session_changes_on_the_way(site):
    base, vendor = site
    vendor.github_user |= {"id": 1600}
    vendor.google_claims |= {"sub": "g-2600"}
    browser = Browser(base)
    browser.sign_in("github")
    start = browser.post("/auth/oauth/google/start", data={"link": "1"}, follow_redirects=False)
    callback = httpx.get(start.headers["location"]).headers["location"]
    browser.post("/auth/logout")
    assert browser.get(callback).status_code == 403


def test_public_https_site_sets_secure_cookies_even_when_the_tunnel_speaks_http(tmp_path, monkeypatch, running):
    configure(monkeypatch, tmp_path / "https", "https://trip.example.com")
    with TestClient(build_staging_app_from_env(), base_url="http://trip.example.com") as client:
        start = client.get("/auth/oauth/github/start", follow_redirects=False)
        location = httpx.URL(start.headers["location"])
        assert location.params["redirect_uri"] == "https://trip.example.com/auth/oauth/github/callback"
        browser_cookie = start.headers["set-cookie"]
        vendor_answer = httpx.get(location).headers["location"]
        callback = client.get(httpx.URL(vendor_answer).raw_path.decode(), follow_redirects=False,
                              headers={"Cookie": browser_cookie.split(";")[0]})
        session_cookie = callback.headers["set-cookie"]
        assert callback.status_code == 303 and session_cookie.startswith("tw_session=")
        for cookie in (browser_cookie, session_cookie):
            assert all(flag in cookie for flag in ("Secure", "HttpOnly", "SameSite=lax"))


def test_sign_in_options_follow_the_credentials(tmp_path, monkeypatch):
    configure(monkeypatch, tmp_path / "options", "http://127.0.0.1:18791")
    for name in ("GITHUB_CLIENT_ID", "GITHUB_CLIENT_SECRET", "GOOGLE_CLIENT_ID", "GOOGLE_CLIENT_SECRET"):
        monkeypatch.delenv(f"TRIPWRIGHT_{name}", raising=False)
    monkeypatch.setenv("TRIPWRIGHT_GITHUB_CLIENT_ID", CLIENT_ID)
    with pytest.raises(ValueError, match="TRIPWRIGHT_GITHUB_CLIENT_SECRET"):
        build_staging_app_from_env()
    secret_file = tmp_path / "github_secret"
    secret_file.write_text("from-a-file\n")
    monkeypatch.setenv("TRIPWRIGHT_GITHUB_CLIENT_SECRET_FILE", str(secret_file))
    with TestClient(build_staging_app_from_env(), base_url="http://127.0.0.1:18791") as client:
        page = client.get("/auth/login").text
        assert "/auth/oauth/github/start" in page and "Google" not in page and "微信" not in page


@pytest.mark.parametrize("value, kept", [
    ("/oauth/authorize?redirect_uri=https%3A%2F%2Fapp.example%2Fcb&state=a", True), ("/trips/abc#day-2", True),
    ("//evil.example", False), ("/%2Fevil.example", False), ("/\\evil.example", False), ("https://evil.example", False),
    ("/%255Cevil.example", False), ("/ok\r\nX: 1", False), (None, False),
])
def test_next_never_leaves_the_site(value, kept):
    assert safe_next_path(value) == (value if kept else "/")


def test_apps_stay_connected_across_a_restart_and_a_stolen_refresh_token_ends_the_connection(tmp_path):
    config = OAuthConfig(issuer="https://trip.example.com", resource_url="https://trip.example.com/mcp")

    def boot():
        path = tmp_path / "identities.sqlite"
        return UnifiedAuthService(SQLiteIdentityStore(path), oauth_config=config, token_secret="k" * 32,
                                  grants=OAuthGrantStore(path))

    auth = boot()
    user = auth.authenticate_identity("github", "1001")
    client, secret = auth.register_client(redirect_uris=[APP_CALLBACK], token_endpoint_auth_method="client_secret_post")
    code = auth.create_authorization_code(
        user_id=user.user_id, client_id=client.client_id, redirect_uri=APP_CALLBACK,
        code_challenge=compute_pkce_s256(VERIFIER), code_challenge_method="S256", resource=config.resource_url,
    )
    first = auth.exchange_authorization_code(
        code=code, client_id=client.client_id, client_secret=secret, redirect_uri=APP_CALLBACK, code_verifier=VERIFIER,
        resource=config.resource_url,
    )["refresh_token"]
    stored = (tmp_path / "identities.sqlite").read_bytes() + (tmp_path / "identities.sqlite-wal").read_bytes()
    assert first.encode() not in stored and secret.encode() not in stored

    auth = boot()
    assert auth.get_registered_client(client.client_id) == client
    with pytest.raises(AuthError):
        auth.exchange_refresh_token(refresh_token=first, client_id=client.client_id, client_secret="wrong")
    second = auth.exchange_refresh_token(refresh_token=first, client_id=client.client_id, client_secret=secret)
    auth = boot()
    for spent_or_revoked in (first, second["refresh_token"]):
        with pytest.raises(AuthError) as refused:
            auth.exchange_refresh_token(refresh_token=spent_or_revoked, client_id=client.client_id, client_secret=secret)
        assert refused.value.code == "invalid_grant"


def directory_for(document, calls=None, **kwargs) -> ClientDirectory:
    def fetch(url):
        if calls is not None:
            calls.append(url)
        return document, "max-age=600"

    return ClientDirectory(UnifiedAuthService(), fetch=fetch, **kwargs)


def test_app_document_is_read_checked_and_cached():
    document = {
        "client_id": APP_DOCUMENT_URL, "client_name": "A Famous App", "redirect_uris": ["https://app.example.com/cb"],
        "token_endpoint_auth_method": "private_key_jwt", "token_endpoint_auth_methods_supported": ["none", "private_key_jwt"],
    }
    calls, clock = [], [time.time()]
    directory = directory_for(document, calls, clock=lambda: clock[0])
    for _ in range(2):
        app = directory.resolve(APP_DOCUMENT_URL, "https://app.example.com/cb")
        assert app.display_name == "app.example.com", "the name an app gives itself proves nothing"
    assert len(calls) == 1
    clock[0] += 601
    directory.resolve(APP_DOCUMENT_URL, "https://app.example.com/cb")
    assert len(calls) == 2
    with pytest.raises(AuthError):
        directory.resolve(APP_DOCUMENT_URL, "https://evil.example/cb")
    for broken in ({"client_id": "https://app.example.com/other.json"}, {"redirect_uris": []}, {"client_name": None},
                   {"token_endpoint_auth_methods_supported": ["private_key_jwt"]}):
        with pytest.raises(AuthError):
            directory_for(document | broken).resolve(APP_DOCUMENT_URL, "https://app.example.com/cb")
    for bad in ([], "text", None):
        with pytest.raises(AuthError):
            directory_for(bad).resolve(APP_DOCUMENT_URL, "https://app.example.com/cb")


@pytest.mark.parametrize("client_id", [
    "http://app.example.com/c.json", "https://app.example.com", "https://app.example.com/", "https://u:p@app.example.com/c",
    "https://app.example.com/a/../c", "https://app.example.com/c#x", "https://app.example.com\\@evil.example/c", "",
])
def test_app_document_address_must_be_plain_https(client_id):
    calls = []
    with pytest.raises(AuthError):
        directory_for({}, calls).resolve(client_id, APP_CALLBACK)
    assert not calls


@pytest.mark.parametrize("address", ["127.0.0.1", "10.0.0.8", "169.254.169.254", "::1", "::ffff:10.0.0.8", "100.64.0.1"])
def test_app_document_is_never_fetched_from_our_own_network(monkeypatch, address):
    monkeypatch.setattr("socket.getaddrinfo", lambda *a, **k: [(0, 0, 0, "", ("93.184.215.14", 443)), (0, 0, 0, "", (address, 443))])
    monkeypatch.setattr("httpx.Client.stream", lambda *a, **k: pytest.fail("connected"))
    with pytest.raises(ValueError, match="public internet"):
        fetch_client_document(APP_DOCUMENT_URL)


@pytest.mark.parametrize("requested, registered, allowed", [
    ("http://localhost:3118/callback", "http://localhost/callback", True),
    ("http://127.0.0.1:5/callback", "http://127.0.0.1:9/callback", True),
    ("http://[::1]:5/callback", "http://[::1]/callback", True),
    ("http://127.0.0.1:5/callback", "http://localhost/callback", False),
    ("http://localhost:5/other", "http://localhost/callback", False),
    ("http://localhost:5@evil.example/callback", "http://localhost/callback", False),
    ("https://app.example.com:444/cb", "https://app.example.com/cb", False),
    ("https://app.example.com/cb?x=1", "https://app.example.com/cb", False),
])
def test_only_the_loopback_port_may_differ(requested, registered, allowed):
    assert redirect_uri_allowed(requested, [registered]) is allowed


@pytest.mark.parametrize("uri", [
    "https://evil.example\\@app.example.com/cb", "https://app.example.com@evil.example/cb", "https://app.example.com/c b",
    "https://аpp.example.com/cb", "http://app.example.com/cb", "https://app.example.com/cb#x", "javascript:alert(1)",
    "https://[bad/cb", "https://app.example.com:port/cb",
])
def test_return_address_that_could_mislead_the_reader_is_refused(uri):
    with pytest.raises(AuthError):
        validate_redirect_uri(uri)
