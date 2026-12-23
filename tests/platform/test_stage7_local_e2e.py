"""Stage-7 local end-to-end verification: login -> create trip -> AI edit (web + 7-tool MCP) -> web visible + isolation."""
from __future__ import annotations

import json
import pytest
from starlette.testclient import TestClient

from tripwright.platform.cloud_server import build_staging_app_from_env

SITE = "http://127.0.0.1:18790"
EXPECTED_SEVEN_TOOLS = {"turn", "query", "propose", "commit", "result", "state", "explain"}


def _configure_local_env(monkeypatch, data_dir, *, port: int = 18790, host: str = "127.0.0.1", origin: str | None = None):
    monkeypatch.delenv("TRIPWRIGHT_WORKSPACE_TRIP_DIR", raising=False)
    monkeypatch.delenv("TRIPWRIGHT_SITE_PASSCODE_FILE", raising=False)
    monkeypatch.delenv("TRIPWRIGHT_SITE_PASSCODE", raising=False)
    monkeypatch.setenv("TRIPWRIGHT_HOST", host)
    monkeypatch.setenv("TRIPWRIGHT_PORT", str(port))
    monkeypatch.setenv("TRIPWRIGHT_PUBLIC_ORIGIN", origin or f"http://127.0.0.1:{port}")
    monkeypatch.setenv("TRIPWRIGHT_DATA_DIR", str(data_dir))
    monkeypatch.setenv("TRIPWRIGHT_UNIFIED_WORKSPACE", "1")
    monkeypatch.setenv("TRIPWRIGHT_ENABLE_LOCAL_TEST_AUTH", "1")


def _login_local(client: TestClient, account_id: str, display_name: str, *, next_path: str = "/"):
    resp = client.post(
        "/auth/oauth/dev_local/start",
        data={"account_id": account_id, "display_name": display_name, "next": next_path},
        follow_redirects=False,
    )
    assert resp.status_code == 303
    callback_url = resp.headers["location"]
    cb = client.get(callback_url, follow_redirects=False)
    assert cb.status_code == 303
    assert "tw_session=" in cb.headers.get("set-cookie", "")
    return cb


def _app_token(client: TestClient) -> str:
    """The access token an AI app holds after this signed-in person approved it."""
    user_id = client.get("/api/v1/auth/me").json()["user"]["user_id"]
    return client.app.state.cloud_auth.issue_access_token(user_id, provider="dev_local", scopes=("trip:read", "trip:write"))


def _mcp_call(client: TestClient, token: str, payload: dict, *, trip_id: str | None = None):
    path = f"/mcp?trip={trip_id}" if trip_id else "/mcp"
    return client.post(
        path,
        headers={
            "Authorization": f"Bearer {token}",
            "Accept": "application/json, text/event-stream",
            "Content-Type": "application/json",
        },
        json=payload,
    )


def test_local_test_auth_fail_closed_off_loopback(tmp_path, monkeypatch):
    _configure_local_env(monkeypatch, tmp_path / "bad1", host="0.0.0.0", origin="http://127.0.0.1:18790")
    with pytest.raises(ValueError, match="loopback"):
        build_staging_app_from_env()

    _configure_local_env(monkeypatch, tmp_path / "bad2", host="127.0.0.1", origin="https://trip.example.com")
    with pytest.raises(ValueError, match="loopback"):
        build_staging_app_from_env()


def test_unauthenticated_guards_oauth_state_and_revocation(tmp_path, monkeypatch):
    _configure_local_env(monkeypatch, tmp_path / "auth_guard")
    app = build_staging_app_from_env()
    with TestClient(app, base_url=SITE, headers={"Origin": SITE}) as client:
        assert client.get("/healthz").json() == {"status": "ok"}

        # Anyone may read the home page; pages about trips redirect to /auth/login; API and /mcp return 401.
        assert 'href="/auth/login"' in client.get("/").text
        for page in ("/trips/some-trip", "/t/some-page"):
            guarded = client.get(page, headers={"Accept": "text/html"}, follow_redirects=False)
            assert guarded.status_code == 303 and guarded.headers["location"].startswith("/auth/login")
        for api_path in ["/api/v1/auth/me", "/api/v1/trips", "/api/v1/canvases"]:
            r = client.get(api_path)
            assert r.status_code == 401
            assert r.headers.get("cache-control") == "private, no-store"
        assert client.post("/mcp", json={"jsonrpc": "2.0", "id": 1, "method": "tools/list"}).status_code == 401

        # A provider without credentials does not exist here.
        for ext in ("github", "google", "wechat_open"):
            assert client.get(f"/auth/oauth/{ext}/start").status_code == 404

        # Open redirect blocked; tampered & replayed OAuth state rejected.
        start = client.post(
            "/auth/oauth/dev_local/start",
            data={"account_id": "alice", "display_name": "Alice", "next": "//evil.example/pwn"},
            follow_redirects=False,
        )
        assert start.status_code == 303
        cb_url = start.headers["location"]
        assert client.get(cb_url + "tampered", headers={"Accept": "application/json"}).status_code == 400
        cb_ok = client.get(cb_url, follow_redirects=False)
        assert cb_ok.status_code == 303 and cb_ok.headers["location"] == "/"
        # Replay same callback code/state must fail.
        assert client.get(cb_url, headers={"Accept": "application/json"}).status_code == 400

        # Anonymous guest tokens must NOT bypass require_login on workspace, auth/me, or /mcp.
        assert client.post("/api/v1/auth/anonymous", json={"display_name": "Anon"}).status_code == 404
        anon_tok = client.app.state.cloud_auth.create_anonymous_session()["access_token"]
        anon_hdr = {"Authorization": f"Bearer {anon_tok}"}
        assert client.get("/api/v1/auth/me", headers=anon_hdr).status_code == 401
        assert client.get("/api/v1/trips", headers=anon_hdr).status_code == 401
        assert client.post("/api/v1/trips", headers=anon_hdr, json={"title": "偷建"}).status_code == 401
        assert client.get("/api/v1/canvases", headers=anon_hdr).status_code == 401
        assert client.post("/mcp", headers=anon_hdr, json={"jsonrpc": "2.0", "id": 1, "method": "tools/list"}).status_code == 401

        # Server-side JTI revocation on logout invalidates captured cookie even if replayed & across restart.
        captured_cookie = client.cookies.get("tw_session")
        assert captured_cookie
        assert client.get("/api/v1/auth/me").status_code == 200
        # Cross-origin POST rejected with 403.
        assert client.post(
            "/api/v1/trips",
            headers={"Origin": "https://evil.example"},
            json={"title": "CSRF"},
        ).status_code == 403
        assert client.post(
            "/auth/logout",
            headers={"Origin": "https://evil.example", "Accept": "application/json"},
        ).status_code == 403
        assert client.post("/auth/logout", headers={"Accept": "application/json"}).status_code == 200
        assert client.get("/api/v1/auth/me", headers={"Cookie": f"tw_session={captured_cookie}"}).status_code == 401
        # Tampered cookie signature rejected.
        bad_cookie = captured_cookie[:-2] + ("00" if not captured_cookie.endswith("00") else "11")
        assert client.get("/api/v1/auth/me", headers={"Cookie": f"tw_session={bad_cookie}"}).status_code == 401

    # Restarted instance MUST still reject the logged-out cookie (persisted revocation table).
    with TestClient(build_staging_app_from_env(), base_url=SITE, headers={"Origin": SITE}) as after_restart:
        assert after_restart.get("/api/v1/auth/me", headers={"Cookie": f"tw_session={captured_cookie}"}).status_code == 401


def test_full_e2e_login_create_ai_edit_7tool_mcp_web_isolation_and_restart(tmp_path, monkeypatch):
    data_dir = tmp_path / "stage7_data"
    _configure_local_env(monkeypatch, data_dir)

    with TestClient(build_staging_app_from_env(), base_url=SITE, headers={"Origin": SITE}) as alice_client:
        # 1. Alice logs in with local test identity.
        _login_local(alice_client, "alice", "Alice Tester")
        me = alice_client.get("/api/v1/auth/me").json()
        alice_uid = me["user"]["user_id"]
        assert me["provider"] == "dev_local"
        saved_alice_cookie = alice_client.cookies.get("tw_session")
        assert saved_alice_cookie

        # 2. Alice creates a trip via browser form (or API) -> lands in Tripwright core V1.
        created = alice_client.post(
            "/api/v1/trips",
            json={
                "title": "云端抱石三日测试行",
                "start": "2027-02-08",
                "end": "2027-02-10",
                "areas": ["维也纳", "市区"],
                "traveler_name": "Alice",
                "initial_note": "上午抵达并在市区散步",
            },
        )
        assert created.status_code == 201, created.text
        trip = created.json()
        trip_id = trip["trip_id"]
        assert trip["version"] == 1
        assert len(trip["plan"]["days"]) == 3
        assert any(c["slug"] == f"{trip_id}-schedule" for c in trip["canvases"])

        # Web dashboard & detail page immediately show V1.
        dash_html = alice_client.get("/").text
        assert "云端抱石三日测试行" in dash_html and "V1" in dash_html
        detail_html = alice_client.get(f"/trips/{trip_id}").text
        assert "云端抱石三日测试行" in detail_html and "data-trip-version=\"V1\"" in detail_html

        # 3. AI Edit via Web API -> commits real V2 in core Tripwright engine + topic canvas.
        edited = alice_client.post(
            f"/api/v1/trips/{trip_id}/ai-edit",
            json={
                "instruction": "把第 2 天改成室内抱石馆对比，并生成抱石专题页",
                "add_requirement": "优先选地铁直达的室内抱石馆",
                "topic_title": "维也纳抱石馆对比",
                "topic_body": "对比三家地铁直达抱石馆的难度路线与租鞋服务。",
            },
        )
        assert edited.status_code == 200, edited.text
        v2 = edited.json()
        web_edit_ver = v2["version"]
        assert v2["previous_version"] == 1 and web_edit_ver >= 2
        assert "室内抱石馆对比" in v2["plan"]["days"][1]["title"]
        assert any("地铁直达" in i["text"] for i in v2["items"])
        topic_slug = f"{trip_id}-ai-topic"
        assert any(c["slug"] == topic_slug for c in v2["canvases"])

        # 4. Real 7-tool official /mcp endpoint on the SAME backend -> edits to next version!
        alice_token = _app_token(alice_client)

        init_resp = _mcp_call(
            alice_client,
            alice_token,
            {
                "jsonrpc": "2.0",
                "id": 1,
                "method": "initialize",
                "params": {
                    "protocolVersion": "2025-03-26",
                    "capabilities": {},
                    "clientInfo": {"name": "stage7-test", "version": "1.0"},
                },
            },
            trip_id=trip_id,
        )
        assert init_resp.status_code == 200, init_resp.text

        tools_resp = _mcp_call(
            alice_client,
            alice_token,
            {"jsonrpc": "2.0", "id": 2, "method": "tools/list", "params": {}},
            trip_id=trip_id,
        )
        assert tools_resp.status_code == 200, tools_resp.text
        tool_names = {t["name"] for t in tools_resp.json()["result"]["tools"]}
        assert tool_names == EXPECTED_SEVEN_TOOLS

        # Call real MCP turn -> state(day) -> propose(days + canvases) -> commit!
        t_resp = _mcp_call(
            alice_client,
            alice_token,
            {
                "jsonrpc": "2.0",
                "id": 3,
                "method": "tools/call",
                "params": {"name": "turn", "arguments": {"text": "第 3 天改成咖啡馆休整并整理行装"}},
            },
            trip_id=trip_id,
        )
        assert t_resp.status_code == 200
        turn_data = t_resp.json()["result"]["structuredContent"]
        assert turn_data["base_version"] == web_edit_ver

        day3_resp = _mcp_call(
            alice_client,
            alice_token,
            {
                "jsonrpc": "2.0",
                "id": 4,
                "method": "tools/call",
                "params": {"name": "state", "arguments": {"view": "day", "date": "2027-02-10"}},
            },
            trip_id=trip_id,
        )
        day3 = day3_resp.json()["result"]["structuredContent"]["json"]
        day3["title"] = "MCP 实改：咖啡馆休整与返程打包"

        mcp_canvas_slug = f"{trip_id}-mcp-note"
        p_resp = _mcp_call(
            alice_client,
            alice_token,
            {
                "jsonrpc": "2.0",
                "id": 5,
                "method": "tools/call",
                "params": {
                    "name": "propose",
                    "arguments": {
                        "ctx_id": turn_data["ctx_id"],
                        "base_version": turn_data["base_version"],
                        "days": [day3],
                        "canvases": [
                            {
                                "slug": mcp_canvas_slug,
                                "kind": "topic",
                                "title": "MCP 实时专题页",
                                "summary": "由官方云 7 工具 MCP 直接写入并在网页立即可见",
                                "blocks": [
                                    {
                                        "type": "markdown_note",
                                        "title": "返程清单",
                                        "body": "确认护具与护照，轻松喝完最后一杯维也纳咖啡。",
                                    }
                                ],
                            }
                        ],
                    },
                },
            },
            trip_id=trip_id,
        )
        prop_data = p_resp.json()["result"]["structuredContent"]
        assert prop_data["draft_id"] and not prop_data.get("refusals"), prop_data

        c_resp = _mcp_call(
            alice_client,
            alice_token,
            {
                "jsonrpc": "2.0",
                "id": 6,
                "method": "tools/call",
                "params": {
                    "name": "commit",
                    "arguments": {"draft_id": prop_data["draft_id"], "accept_unverified": True},
                },
            },
            trip_id=trip_id,
        )
        commit_data = c_resp.json()["result"]["structuredContent"]
        assert not commit_data.get("refusals")
        mcp_ver = web_edit_ver + 1

        # 5. Web immediately sees new version + MCP-edited day 3 + MCP-created canvas HTML!
        v3_html = alice_client.get(f"/trips/{trip_id}").text
        assert f'data-trip-version="V{mcp_ver}"' in v3_html
        assert "MCP 实改：咖啡馆休整与返程打包" in v3_html
        assert "MCP 实时专题页" in v3_html

        canvases_api = alice_client.get(f"/api/v1/canvases?trip={trip_id}").json()
        assert canvases_api["trip_meta"]["version"] == mcp_ver
        slugs = {c["slug"] for c in canvases_api["canvases"]}
        assert {f"{trip_id}-schedule", topic_slug, mcp_canvas_slug}.issubset(slugs)

        hosted_mcp_html = alice_client.get(f"/t/{mcp_canvas_slug}?trip={trip_id}")
        assert hosted_mcp_html.status_code == 200
        assert "确认护具与护照" in hosted_mcp_html.text

        # Read-only Bearer token can call state() on /mcp but is refused 403 on write turn().
        ro_token = alice_client.app.state.cloud_auth.issue_access_token(
            alice_uid, provider="dev_local", scopes=("trip:read",)
        )
        ro_state = _mcp_call(
            alice_client,
            ro_token,
            {"jsonrpc": "2.0", "id": 7, "method": "tools/call", "params": {"name": "state", "arguments": {"view": "current"}}},
            trip_id=trip_id,
        )
        assert ro_state.status_code == 200
        ro_write = _mcp_call(
            alice_client,
            ro_token,
            {"jsonrpc": "2.0", "id": 8, "method": "tools/call", "params": {"name": "turn", "arguments": {"text": "越权写"}}},
            trip_id=trip_id,
        )
        assert ro_write.status_code == 403

        # 6. Strict cross-user owner_id isolation (Bob sees ZERO of Alice's data).
        bob_client = TestClient(alice_client.app, base_url=SITE, headers={"Origin": SITE})
        _login_local(bob_client, "bob", "Bob Outsider")
        bob_tok = _app_token(bob_client)
        assert bob_client.get("/api/v1/trips").json()["trips"] == []
        assert "云端抱石三日测试行" not in bob_client.get("/").text
        for forbidden in [
            bob_client.get(f"/api/v1/trips/{trip_id}"),
            bob_client.post(f"/api/v1/trips/{trip_id}/ai-edit", json={"instruction": "偷改"}),
            bob_client.get(f"/trips/{trip_id}"),
            bob_client.get(f"/api/v1/canvases/{mcp_canvas_slug}"),
            bob_client.get(f"/t/{mcp_canvas_slug}?trip={trip_id}", headers={"Accept": "application/json"}),
            _mcp_call(
                bob_client,
                bob_tok,
                {"jsonrpc": "2.0", "id": 9, "method": "tools/list", "params": {}},
                trip_id=trip_id,
            ),
        ]:
            assert forbidden.status_code in (403, 404), f"Expected 403/404, got {forbidden.status_code}: {forbidden.text}"
            assert "云端抱石三日测试行" not in forbidden.text
            assert "确认护具与护照" not in forbidden.text

    # 7. Cross-restart persistence: new app instance on same data_dir retains latest version + cookie session!
    with TestClient(build_staging_app_from_env(), base_url=SITE, headers={"Origin": SITE}) as restarted:
        restarted.cookies.set("tw_session", saved_alice_cookie)
        v3_after = restarted.get(f"/api/v1/trips/{trip_id}")
        assert v3_after.status_code == 200
        body = v3_after.json()
        assert body["version"] == mcp_ver
        assert "MCP 实改：咖啡馆休整与返程打包" in body["plan"]["days"][2]["title"]
        assert restarted.get(f"/t/{mcp_canvas_slug}?trip={trip_id}").status_code == 200
