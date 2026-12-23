"""What strangers, busy apps and other sites cannot do to a site where people have accounts."""
from __future__ import annotations

import asyncio
import time

import httpx
import pytest
from oauth_fakes import Browser, FakeVendor, configure, free_port, serve
from starlette.applications import Starlette
from starlette.middleware import Middleware
from starlette.requests import Request
from starlette.responses import JSONResponse
from starlette.routing import Route
from starlette.testclient import TestClient

from tripwright.platform import oauth_grants, oauth_server, trip_mcp
from tripwright.platform.auth import AuthError, UnifiedAuthService
from tripwright.platform.body_limit import BodyLimitMiddleware
from tripwright.platform.cloud_server import build_staging_app_from_env
from tripwright.platform.quota import caller_address

LIST_TOOLS = {"jsonrpc": "2.0", "id": 1, "method": "tools/list"}


@pytest.fixture
def site(tmp_path, monkeypatch):
    configure(monkeypatch, tmp_path, "https://trip.example.com")
    monkeypatch.setattr(trip_mcp, "APP_CALLS", 5)
    for module in (trip_mcp, oauth_server):
        monkeypatch.setattr(module, "TOKEN_CALLS", 5)
    app = build_staging_app_from_env()
    with TestClient(app, base_url="https://trip.example.com") as client:
        yield client, app.state.cloud_auth


def as_app(auth: UnifiedAuthService, number: str) -> dict[str, str]:
    """Headers of a call made for one person. Our own sign-in token: the limit is about the person, not the app."""
    user = auth.authenticate_identity("github", number)
    token = auth.issue_access_token(user.user_id, scopes=("trip:read", "trip:write"))
    return {"Authorization": f"Bearer {token}", "Accept": "application/json, text/event-stream"}


@pytest.mark.parametrize("path", ["/api/v1/auth/anonymous", "/api/v1/auth/merge", "/api/v1/chat/preview", "/api/v1/canvases/compile"])
def test_a_site_with_accounts_gives_nothing_to_someone_not_signed_in(site, path):
    client, auth = site
    assert client.post(path, json={"message": "hello", "use_live_llm": True}, headers=as_app(auth, "1")).status_code in (404, 405)


@pytest.mark.parametrize("path", [
    "/auth/oauth/github/start", "/auth/oauth/telegram/start", "/auth/logout", "/auth/link", "/oauth/token", "/oauth/register",
    "/api/v1/auth/magic/start", "/api/v1/copy-bridge/lake/import", "/api/v1/trips", "/trips/new", "/mcp"])
def test_nobody_can_make_the_site_hold_a_large_request(site, path):
    client, auth = site
    headers = {**as_app(auth, "1"), "Origin": "https://trip.example.com", "Content-Type": "application/x-www-form-urlencoded"}
    assert client.post(path, content=b"x" * 2 * 1024 * 1024, headers=headers, follow_redirects=False).status_code == 413


@pytest.mark.parametrize("path", ["/auth/oauth/github/start", "/oauth/token", "/mcp"])
def test_a_large_request_that_does_not_say_so_is_refused_too(site, path):
    client, auth = site
    headers = {**as_app(auth, "1"), "Origin": "https://trip.example.com", "Content-Type": "application/x-www-form-urlencoded"}
    pieces = (b"x" * 256 * 1024 for _ in range(8))
    assert client.post(path, content=pieces, headers=headers, follow_redirects=False).status_code == 413


def test_the_limit_stops_reading_and_leaves_small_requests_alone():
    async def echo(request):
        return JSONResponse({"size": len(await request.body())})

    app = Starlette(routes=[Route("/", echo, methods=["POST"])], middleware=[Middleware(BodyLimitMiddleware, max_bytes=1000)])
    read = []

    async def ask(parts, headers=()):
        waiting, sent = list(parts), []

        async def receive():
            read.append(waiting[0])
            return {"type": "http.request", "body": waiting.pop(0), "more_body": bool(waiting)}

        async def send(message):
            sent.append(message)

        read.clear()
        await app({"type": "http", "method": "POST", "path": "/", "raw_path": b"/", "root_path": "", "scheme": "http",
                   "query_string": b"", "headers": list(headers), "http_version": "1.1"}, receive, send)
        return sent[0]["status"], len(read)

    assert asyncio.run(ask([b"x" * 400, b"x" * 600])) == (200, 2)
    assert asyncio.run(ask([b"x" * 400] * 50)) == (413, 3)
    assert asyncio.run(ask([b"x" * 400] * 50, [(b"content-length", b"20000")])) == (413, 0)


def test_plain_http_is_sent_to_https_and_never_takes_a_token(site):
    client, auth = site
    plain = {"X-Forwarded-Proto": "http"}
    page = client.get("/privacy?lang=en", headers=plain, follow_redirects=False)
    assert (page.status_code, page.headers["location"]) == (308, "https://trip.example.com/privacy?lang=en")
    elsewhere = client.get("https://trip.example.com//evil.example/x", headers=plain, follow_redirects=False)
    assert elsewhere.headers["location"].startswith("https://trip.example.com/")
    call = {**as_app(auth, "1"), **plain}
    for refused in (client.post("/mcp", json=LIST_TOOLS, headers=call), client.get("/mcp", headers=call),
                    client.post("/auth/oauth/github/start", headers=plain)):
        assert refused.status_code == 403 and "location" not in refused.headers and "set-cookie" not in refused.headers
    secure = client.get("/privacy", headers={"X-Forwarded-Proto": "https"})
    assert secure.status_code == 200 and secure.headers["strict-transport-security"] == "max-age=2592000"
    assert client.get("/healthz").status_code == 200  # a check from inside the machine sends no such header


def test_the_passcode_page_is_not_shown_over_plain_http(tmp_path, monkeypatch):
    configure(monkeypatch, tmp_path, "https://trip.example.com")
    monkeypatch.setenv("TRIPWRIGHT_SITE_PASSCODE", "a fictional passcode")
    with TestClient(build_staging_app_from_env(), base_url="https://trip.example.com") as client:
        answer = client.get("/", headers={"X-Forwarded-Proto": "http"}, follow_redirects=False)
        assert (answer.status_code, answer.headers["location"]) == (308, "https://trip.example.com/")


def test_a_real_account_joined_into_a_guest_account_is_not_a_guest():
    auth = UnifiedAuthService()
    guest, other = auth.create_anonymous_user(), auth.authenticate_identity("github", "2")
    auth.confirm_link(claimed(auth, guest.user_id, "github", "1"), user_id=guest.user_id)
    with pytest.raises(AuthError) as refused:
        auth.merge_anonymous(guest.user_id, other.user_id)
    assert refused.value.code == "source_not_anonymous"
    assert auth.authenticate_identity("github", "1").user_id == guest.user_id
    assert auth.merge_anonymous(auth.create_anonymous_user().user_id, other.user_id).merged


def claimed(auth: UnifiedAuthService, owner: str, provider: str, number: str) -> str:
    code = auth.issue_link_code(owner).code
    auth.claim_link_code(code, user_id=auth.authenticate_identity(provider, number).user_id, provider=provider)
    return code


def test_a_busy_app_is_slowed_for_its_own_account_only(site):
    client, auth = site
    busy, quiet = as_app(auth, "1"), as_app(auth, "2")
    assert [client.post("/mcp", json=LIST_TOOLS, headers=busy).status_code for _ in range(6)] == [200] * 5 + [429]
    refused = client.post("/mcp", json=LIST_TOOLS, headers=as_app(auth, "1"))  # another token does not help
    assert refused.status_code == 429 and 0 < int(refused.headers["retry-after"]) <= 60
    assert client.post("/mcp", json=LIST_TOOLS, headers=quiet).status_code == 200


@pytest.mark.parametrize("path", ["/mcp", "/oauth/token", "/oauth/revoke"])
def test_guessing_tokens_is_limited(site, path):
    client, _ = site
    guesses = [client.post(path, data={"token": "x"}, headers={"Authorization": "Bearer x"}).status_code for _ in range(6)]
    assert 429 not in guesses[:5] and guesses[5] == 429


@pytest.mark.parametrize("first, second, same", [
    ("203.0.113.1", "203.0.113.2", False),
    ("2001:db8:1:2::1", "2001:db8:1:2:ffff::9", True),
    ("2001:db8:1:2::1", "2001:db8:1:3::1", False),
])
def test_one_customer_is_one_address(first, second, same):
    seen = [caller_address(Request({"type": "http", "client": (host, 1)})) for host in (first, second)]
    assert (seen[0] == seen[1]) is same


def test_registrations_nobody_approved_do_not_pile_up(tmp_path, monkeypatch):
    monkeypatch.setattr(oauth_grants, "MAX_UNUSED_CLIENTS", 3)
    now = [1_000_000.0]
    auth = UnifiedAuthService(grants=oauth_grants.OAuthGrantStore(tmp_path / "identities.sqlite"), clock=lambda: now[0])

    def register() -> str:
        return auth.register_client(redirect_uris=["https://chat.example.com/callback"])[0].client_id

    def known(clients: list[str]) -> list[bool]:
        return [auth.get_registered_client(client) is not None for client in clients]

    approved = register()
    auth.create_authorization_code(
        user_id=auth.authenticate_identity("github", "1").user_id, client_id=approved, code_challenge="c" * 43,
        redirect_uri="https://chat.example.com/callback", code_challenge_method="S256", resource=auth.oauth_config.resource_url)
    flood = [register() for _ in range(5)]
    assert known([approved, *flood]) == [True, False, False, True, True, True]
    now[0] += oauth_grants.UNUSED_CLIENT_TTL_S + 1
    latest = register()
    assert known([approved, *flood, latest]) == [True, *[False] * 5, True]


def test_a_write_with_the_session_cookie_must_say_where_it_comes_from(tmp_path, monkeypatch):
    vendor, port = FakeVendor(), free_port()
    with serve(vendor.app, free_port()) as at:
        vendor.install(monkeypatch, at)
        configure(monkeypatch, tmp_path, f"http://127.0.0.1:{port}")
        app = build_staging_app_from_env()
        with serve(app, port) as base:
            nora = Browser(base)
            nora.sign_in()
            trip = {"title": "By the sea", "start": "2030-05-01", "end": "2030-05-02"}
            nora.event_hooks = {}
            for path in ("/trips/new", "/auth/logout", "/auth/link/new", "/auth/apps/disconnect"):
                assert nora.post(path, data=trip).status_code == 403, path
            assert nora.get("/api/v1/trips").json()["trips"] == []
            token = as_app(app.state.cloud_auth, "1001")  # a mini program has a token, and no page to come from
            assert nora.post("/api/v1/trips", json=trip, headers=token).status_code == 201
            assert nora.post("/trips/new", data=trip, headers={"Origin": base}).status_code == 200
            assert nora.post("/auth/logout", headers={"Sec-Fetch-Site": "same-origin"}).url.path == "/auth/login"


def test_an_app_that_keeps_listening_does_not_hold_up_the_site(tmp_path, monkeypatch):
    """Claude opens ``subscriptions/listen`` as soon as it connects (protocol 2026-07-28) and leaves it open."""
    port = free_port()
    configure(monkeypatch, tmp_path, f"http://127.0.0.1:{port}")
    app = build_staging_app_from_env()

    def call(method: str, number: int, **params):
        meta = {"io.modelcontextprotocol/protocolVersion": "2026-07-28", "io.modelcontextprotocol/clientCapabilities": {},
                "io.modelcontextprotocol/clientInfo": {"name": "a listening app", "version": "1"}}
        return {"headers": {**as_app(app.state.cloud_auth, "1"), "MCP-Protocol-Version": "2026-07-28", "Mcp-Method": method},
                "json": {"jsonrpc": "2.0", "id": number, "method": method, "params": {**params, "_meta": meta}}}

    with serve(app, port) as base, httpx.Client(base_url=base, timeout=5) as listener, httpx.Client(base_url=base, timeout=5) as other:
        with listener.stream("POST", "/mcp", **call("subscriptions/listen", 1, notifications={"toolsListChanged": True})) as stream:
            assert stream.status_code == 200 and stream.headers["content-type"].startswith("text/event-stream")
            assert "subscriptions/acknowledged" in next(line for line in stream.iter_lines() if line.startswith("data:"))
            assert other.get("/healthz").status_code == 200
            tools = other.post("/mcp", **call("tools/list", 2)).json()["result"]["tools"]
            assert "turn" in {tool["name"] for tool in tools}
        assert other.get("/healthz").status_code == 200  # and after the app has gone


def test_one_person_cannot_take_every_place_to_listen(tmp_path, monkeypatch):
    monkeypatch.setattr(trip_mcp, "MAX_LISTENING", 2)
    port = free_port()
    configure(monkeypatch, tmp_path, f"http://127.0.0.1:{port}")
    app = build_staging_app_from_env()
    people = {number: as_app(app.state.cloud_auth, number) for number in ("1", "2")}
    meta = {"io.modelcontextprotocol/protocolVersion": "2026-07-28", "io.modelcontextprotocol/clientCapabilities": {},
            "io.modelcontextprotocol/clientInfo": {"name": "a listening app", "version": "1"}}

    with serve(app, port) as base, httpx.Client(base_url=base, timeout=5) as client:
        def listen(person: str, number: int):
            return client.stream("POST", "/mcp", headers={**people[person], "MCP-Protocol-Version": "2026-07-28", "Mcp-Method": "subscriptions/listen"},
                                 json={"jsonrpc": "2.0", "id": number, "method": "subscriptions/listen",
                                       "params": {"notifications": {"toolsListChanged": True}, "_meta": meta}})

        with listen("1", 1) as first, listen("1", 2) as second:
            assert (first.status_code, second.status_code) == (200, 200)
            with listen("1", 3) as third, listen("2", 4) as someone_else:
                assert (third.status_code, someone_else.status_code) == (429, 200)
        for _ in range(50):  # the places are free again once the app has gone
            with listen("1", 5) as again:
                if again.status_code == 200:
                    break
            time.sleep(0.05)
        assert again.status_code == 200


def test_the_privacy_page_gives_the_contact_address_the_operator_set(tmp_path, monkeypatch):
    configure(monkeypatch, tmp_path, "https://trip.example.com")
    with TestClient(build_staging_app_from_env(), base_url="https://trip.example.com") as client:
        assert "/issues" in client.get("/privacy?lang=en").text
    monkeypatch.setenv("TRIPWRIGHT_CONTACT_EMAIL", "support@example.com")
    with TestClient(build_staging_app_from_env(), base_url="https://trip.example.com") as client:
        for lang in ("zh", "en"):
            page = client.get(f"/privacy?lang={lang}").text
            assert page.count("mailto:support@example.com") == 1 and "/issues" not in page
    monkeypatch.setenv("TRIPWRIGHT_CONTACT_EMAIL", '"><script>@example.com')
    with pytest.raises(ValueError, match="not an email address"):
        build_staging_app_from_env()
