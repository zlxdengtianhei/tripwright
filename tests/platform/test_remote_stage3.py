"""Offline contracts for the isolated Cloud instance and personal HTTP coexistence."""
import base64
import hashlib
import logging
import re
import sys
from concurrent.futures import ThreadPoolExecutor
from contextlib import asynccontextmanager
from types import SimpleNamespace
from unittest.mock import Mock, patch

import pytest
from starlette.applications import Starlette
from starlette.responses import JSONResponse
from starlette.routing import Route
from starlette.testclient import TestClient

from tripwright.genui.expr import eval_ast
from tripwright.platform.cloud_server import build_staging_app_from_env, read_secret_env
from tripwright.platform.hosting import create_cloud_app
from tripwright.platform.magic_delivery import (
    SmtpMagicDelivery, StagingInboxDelivery, WebhookMagicDelivery, hash_recipient, mask_email,
)
from tripwright.platform.model_router import ModelResponse, ModelRouter
from tripwright.platform.staging_seed import OWNER, TRIP_ID, seed_staging
from tripwright.platform.valkey_limiter import InMemoryRateLimiter, ValkeyRateLimiter, create_rate_limiter
from tripwright.remote.app import create_cloud_app as dual_app
from tripwright.remote.config import RemoteConfig
from tripwright.site.privacy import PUBLIC_BLOCKS, Policy, scan_text


@pytest.fixture
def isolated(tmp_path, monkeypatch):
    for name in ("DATABASE_URL", "VALKEY_URL", "ANTHROPIC_API_KEY", "TG_BOT_TOKEN", "ADMIN_TOKEN"):
        for suffix in ("", "_FILE"):
            monkeypatch.delenv(f"TRIPWRIGHT_{name}{suffix}", raising=False)
    monkeypatch.setenv("TRIPWRIGHT_DATA_DIR", str(tmp_path))
    monkeypatch.setenv("TRIPWRIGHT_STAGING_SEED", "1")
    monkeypatch.setenv("TRIPWRIGHT_EXPOSE_TOKEN_IN_STAGING", "1")
    monkeypatch.setenv("TRIPWRIGHT_PUBLIC_ORIGIN", "https://winter.example")
    return tmp_path


@pytest.fixture
def client(isolated):
    with TestClient(build_staging_app_from_env()) as c:
        yield c


def _bearer(value):
    return {"Authorization": f"Bearer {value}"}


def _token(app):
    auth = app.state.cloud_auth
    user = auth.authenticate_identity("oauth_mcp", "fictional-subject")
    return auth.issue_access_token(user.user_id, provider="oauth_mcp", scopes=("trip:read", "trip:write"))


def _tools(client, path, headers=None):
    return client.post(path, headers={"Accept": "application/json, text/event-stream", **(headers or {})},
                       json={"jsonrpc": "2.0", "id": 1, "method": "tools/list", "params": {}})


def test_dual_transports_and_probes(tmp_path):
    key = "fictional-personal-credential-" + "x" * 20
    cloud = create_cloud_app()
    cfg = RemoteConfig(public_url="https://winter.example", data_dir=tmp_path)
    with TestClient(dual_app(cfg, cloud_app=cloud, key=key)) as c:
        assert c.get("/healthz").json()["status"] == "ok"
        assert c.get("/readyz").json()["ready"]
        assert c.get("/").status_code == 200
        assert _tools(c, "/mcp").status_code == 401
        assert _tools(c, "/mcp/wrong").status_code == 404
        personal = _tools(c, "/mcp/" + key).json()["result"]["tools"]
        public = _tools(c, "/mcp", _bearer(_token(cloud))).json()["result"]["tools"]
        assert "state" in {t["name"] for t in personal}
        assert {t["name"] for t in public} == {"read_canvas", "list_canvases"}


def test_child_lifecycle_and_state(tmp_path):
    events = []

    @asynccontextmanager
    async def lifetime(app):
        events.append("start")
        yield {"stage": "open"}
        events.append("stop")

    child = Starlette(routes=[Route("/", lambda r: JSONResponse(r.state.stage))], lifespan=lifetime)
    with TestClient(dual_app(RemoteConfig(public_url="https://winter.example", data_dir=tmp_path),
                             cloud_app=child, warm=False)) as c:
        assert c.get("/").json() == "open"
        assert events == ["start"]
    assert events == ["start", "stop"]


def test_inbox_is_bounded_and_production_response_is_blind(caplog):
    caplog.set_level(logging.INFO)
    inbox = StagingInboxDelivery()
    address = "fiction@example.test"
    assert mask_email(address) == "f***@example.test"
    assert hash_recipient(address.upper()) == hashlib.sha256(address.encode()).hexdigest()[:8]
    inbox.deliver(address, "https://winter.example/", "fiction", expires_in_seconds=60)
    for i in range(50):
        inbox.deliver("new@example.test", "https://winter.example/", str(i), expires_in_seconds=30)
    assert inbox.pop_latest_for(address) is None
    assert inbox.pop_latest_for("new@example.test")["token"] == "49"
    with TestClient(create_cloud_app(magic_delivery=inbox)) as c:
        response = c.post("/api/v1/auth/magic/start", json={"email": address})
        assert response.json() == dict(ok=True, channel="staging_inbox", delivered=True, expires_in_seconds=600)
        assert inbox.pop_latest_for(address)["token"].startswith("twm_")
        assert "twm_" not in caplog.text and address not in caplog.text


@pytest.mark.parametrize("host", ["127.0.0.1", "10.1.1.1", "100.64.1.1", "169.254.1.1", "[::1]", "[::ffff:127.0.0.1]"])
def test_webhook_blocks_private_ips(host):
    webhook = WebhookMagicDelivery(f"https://{host}/hook")
    with patch("httpx.Client.post") as post, pytest.raises(ValueError):
        webhook.deliver("guest@example.test", "https://winter.example/", "demo", expires_in_seconds=20)
    post.assert_not_called()


def test_webhook_pins_address_and_rejects_mixed_dns():
    webhook = WebhookMagicDelivery("https://mail.example/hook")
    records = [(None, None, None, None, ("8.8.8.8", 443))]
    with patch("socket.getaddrinfo", return_value=records), patch("httpx.Client.post") as post:
        webhook.deliver("guest@example.test", "https://winter.example/", "demo", expires_in_seconds=20)
        assert post.call_args.args[0].host == "8.8.8.8"
        assert post.call_args.kwargs["headers"]["Host"] == "mail.example"
        records.append((None, None, None, None, ("127.0.0.1", 443)))
        with pytest.raises(ValueError):
            webhook.deliver("guest@example.test", "https://winter.example/", "demo", expires_in_seconds=20)
        assert post.call_count == 1


def test_smtp_requires_private_file(tmp_path):
    path = tmp_path / "fixture"
    path.write_text("demo\n")
    path.chmod(0o644)
    with pytest.raises(ValueError):
        SmtpMagicDelivery("mail.example", 587, "guest", path, "demo@example.test")
    path.chmod(0o600)
    with patch("smtplib.SMTP") as smtp:
        delivery = SmtpMagicDelivery("mail.example", 587, "guest", path, "demo@example.test")
        delivery.deliver("guest@example.test", "https://winter.example/", "demo", expires_in_seconds=20)
        session = smtp.return_value.__enter__.return_value
        session.starttls.assert_called_once()
        session.login.assert_called_once_with("guest", "demo")
        session.send_message.assert_called_once()


def test_atomic_local_quota_and_spend(monkeypatch):
    monkeypatch.delenv("TRIPWRIGHT_VALKEY_URL", raising=False)
    limiter = create_rate_limiter()
    assert isinstance(limiter, InMemoryRateLimiter)
    with ThreadPoolExecutor(8) as pool:
        results = pool.map(lambda _: limiter.check_and_consume("ip", limit=8, window_seconds=60, cost=2), range(30))
        assert sum(r.allowed for r in results) == 4
    assert limiter.record_daily_spend("today", 0.1, daily_cap_usd=0.3) == (True, 0.1)
    assert limiter.record_daily_spend("today", 0.2, daily_cap_usd=0.3) == (True, 0.3)
    assert limiter.record_daily_spend("today", 0.01, daily_cap_usd=0.3) == (False, 0.3)
    assert limiter.record_daily_spend("tomorrow", 0.01, daily_cap_usd=0.3) == (True, 0.01)
    with pytest.raises(ValueError):
        limiter.record_daily_spend("today", -1, daily_cap_usd=0.3)


def test_valkey_atomic_scripts_and_redacted_health(monkeypatch):
    client = Mock()
    client.eval.side_effect = [[1, 2, 60], [0, 0, 1], [1, b"0.25"], [0, b"0.25"]]
    client.info.return_value = {"valkey_version": "9.2.2", "url": "unsafe"}
    fake_redis = SimpleNamespace(Redis=SimpleNamespace(from_url=Mock(return_value=client)))
    monkeypatch.setitem(sys.modules, "redis", fake_redis)
    limiter = ValkeyRateLimiter("rediss://user:unsafe@cache.example")
    assert limiter.check_and_consume("x", limit=3, window_seconds=60).remaining == 2
    assert not limiter.check_and_consume("x", limit=3, window_seconds=60).allowed
    assert limiter.record_daily_spend("day", 0.25, daily_cap_usd=0.25) == (True, 0.25)
    assert limiter.record_daily_spend("day", 1, daily_cap_usd=0.25) == (False, 0.25)
    for call in client.eval.call_args_list:
        script, n, key, *_ = call.args
        assert n == 1 and key.startswith("tw:rl:")
        assert "EXPIRE" in script and ("INCRBYFLOAT" if "spend" in key else "INCRBY") in script
    assert limiter.health()["server_version"] == "9.2.2"
    client.ping.side_effect = RuntimeError("unsafe")
    health = limiter.health()
    assert not health["ok"] and "unsafe" not in repr(health)


def test_public_pages_and_passcode(client):
    landing = client.get("/")
    assert not scan_text(landing.text, Policy(blocks=PUBLIC_BLOCKS))
    assert "TripWright" in landing.text
    for slug in (TRIP_ID, "vienna-bouldering", "evidence-graph", "passcode-demo"):
        assert f'href="/t/{slug}"' in landing.text
    budget = client.get("/t/" + TRIP_ID)
    assert budget.status_code == 200
    assert budget.text.count("data-day-row=") >= 3 and budget.text.count("data-day-opt=") >= 9
    for marker in ("Stuhleck", "Semmering", "市区抱石", "localStorage", "data-reset-all", "未核估算"):
        assert marker in budget.text
    assert "eval(" not in budget.text
    assert "<script>" not in landing.text
    for page in (client.get("/connect"), budget):
        scripts = re.findall(r"<script>(.*?)</script>", page.text, re.S)
        assert scripts
        for script in scripts:
            digest = base64.b64encode(hashlib.sha256(script.encode()).digest()).decode()
            assert "sha256-" + digest in page.headers["Content-Security-Policy"]
    gym = client.get("/t/vienna-bouldering").text
    assert all(name in gym for name in ("Boulderbar Nord", "Blockfabrik Süd", "Kletterhalle West"))
    graph = client.get("/t/evidence-graph").text
    assert 'data-graph-pane="swimlane"' in graph and "<details" in graph
    path = "/t/passcode-demo"
    prompt = client.get(path)
    assert prompt.status_code == 200 and 'type="password"' in prompt.text and "蓝色钟楼" not in prompt.text
    assert client.post(path, data={"passcode": "wrong"}).status_code == 403
    assert "蓝色钟楼" in client.post(path, data={"passcode": "alps2027"}).text


def test_public_ir_and_revocation(client):
    path = "/api/v1/canvases"
    listing = client.get(path).json()["canvases"]
    assert len(listing) == 3 and all(item["hosted_path"] == "/t/" + item["slug"] for item in listing)
    assert client.get(path + "/passcode-demo").status_code == 404
    ir = client.get(path + "/" + TRIP_ID).json()["render_ir"]
    assert ir["blocks"] and ir["_ledger"]["evidence"] and ir["assumptions"]["lunch"]["amountMinor"] == 1250
    assert len(ir["controls"]["dayOverrides"]) == 3
    env = {k: v["amountMinor"] for k, v in ir["_ledger"]["fares"].items()}
    env.update(lunch=1250, day2=1450, day3=4750, day4=1450, people=2, renters=2)
    assert eval_ast(ir["formulas"]["total"], env, formulas=ir["formulas"]) == 27400
    client.app.state.short_links.revoke(TRIP_ID)
    assert client.get(path + "/" + TRIP_ID).status_code == 404
    assert len(client.get(path).json()["canvases"]) == 2


def test_compile_is_preview_only(client):
    endpoint = "/api/v1/canvases/compile"
    doc = "---\nslug: demo-preview\ntitle: 晚场\n---\n:::spot_card{name=\"Fiction\" entry=\"fare_nord\"}\n:::\n"
    preview = client.post(endpoint, json={"format": "directives", "doc": doc})
    assert preview.status_code == 200 and preview.json()["render_ir"]["blocks"]
    assert client.get("/api/v1/canvases/demo-preview").status_code == 404
    for malformed in (doc.replace("fare_nord", "not_found"), doc.rstrip()[:-3], doc + "\n票价 €99"):
        bad = client.post(endpoint, json={"format": "directives", "doc": malformed})
        assert bad.status_code == 422
        assert all(r["field_path"] and r["fix_hint"] for r in bad.json()["refusals"])
    page = dict(slug="test-preview", title="虚构", blocks=[dict(type="markdown_note", body="欢迎")])
    assert client.post(endpoint, json={"format": "pagedoc", "doc": page}).status_code == 200


def test_guidance_chat_and_rate_limit(client):
    data = client.get("/api/v1/guidance/inspect?topic=抱石").json()
    assert data["pack_id"] and data["card_count"] == 10 and data["cluster_count"] == 5
    assert data["cards"] and data["topic_key"] == "outdoor_climbing"
    path = "/api/v1/chat/preview"
    response = client.post(path, json={"message": "抱石", "use_live_llm": True}).json()
    assert response["mode"] == "deterministic" and response["cards"] == data["cards"]
    assert "/t/vienna-bouldering" in response["reply"]
    for _ in range(9):
        assert client.post(path, json={"message": "预算"}).status_code == 200
    assert client.post(path, json={"message": "预算"}).status_code == 429


def test_live_requires_authority_and_budget():
    class Fake:
        name = "claude_platform"
        api_key = "fictional-provider-key"
        calls = 0

        def configured(self):
            return True

        async def complete(self, request):
            self.calls += 1
            return ModelResponse(self.name, request.model, "ok " + self.api_key, 120, 10, 0,
                                 cache_read_input_tokens=20)

    provider = Fake()
    app = create_cloud_app(model_router=ModelRouter({provider.name: provider}), daily_cap_usd=0.02)
    with TestClient(app) as c:
        path = "/api/v1/chat/preview"
        body = {"message": "budget", "use_live_llm": True}
        assert c.post(path, json=body).status_code == 401
        headers = _bearer(_token(app))
        ok = c.post(path, json=body, headers=headers)
        assert provider.api_key not in ok.text and ok.json()["cache_read_input_tokens"] == 20
        assert ok.json()["tier"] == "fast" and ok.json()["cost_usd"] > 0
        assert c.post(path, json=body, headers=headers).status_code == 429
        assert provider.calls == 1


def test_magic_and_copy_bridge(client, caplog):
    caplog.set_level(logging.INFO)
    email = "jonas@example.test"
    start = client.post("/api/v1/auth/magic/start", json={"email": email}).json()
    hint = start["staging_delivery_hint"]
    assert hint["magic_url"].startswith("https://winter.example/app/#")
    verify = "/api/v1/auth/magic/verify"
    headers = _bearer(client.post(verify, json=hint).json()["access_token"])
    assert client.post(verify, json=hint).status_code == 401
    assert email not in caplog.text and "twm_" not in caplog.text
    base = "/api/v1/copy-bridge/" + TRIP_ID
    assert client.post(base + "/export", headers=headers).status_code == 200
    reply = client.post(base + "/import", json={"raw_text": "核对雪场开放时间。"}, headers=headers)
    assert reply.status_code == 201
    pending = client.get(base + "/pending", headers=headers).json()["pending"]
    assert len(pending) == 1
    review = base + "/pending/" + reply.json()["import_id"] + "/review"
    assert client.post(review, headers=headers, json={"decision": "reject"}).status_code == 200


def test_admin_health_and_idempotent_seed(client, isolated):
    assert client.get("/healthz").status_code == client.get("/readyz").status_code == 200
    path = isolated / "admin_token"
    assert path.stat().st_mode & 0o777 == 0o600
    token = path.read_text().strip()
    assert len(token) == 64
    state = client.app.state
    seed_staging(state.storage_port, state.short_links, state.copy_bridge)
    assert len(state.storage_port.all("versions", OWNER)) == 1
    assert len(state.storage_port.all("canvases", OWNER)) == 3
    assert client.get("/admin/health").status_code == 401
    assert client.get("/admin/health", headers=_bearer(_token(client.app))).status_code == 401
    health = client.get("/admin/health", headers=_bearer(token))
    assert health.status_code == 200 and token not in health.text and str(isolated) not in health.text
    payload = health.json()
    assert payload["database"]["backend"] == "sqlite" and len(payload["database"]["table_rows"]) == 23
    assert payload["rate_limiter"]["backend"] == "memory"
    assert payload["metrics"]["hosted_pages_active"] == 4 and payload["metrics"]["pending_bridge_imports"] == 1


def test_forbidden_values_never_appear_in_preview_errors(client):
    endpoint = "/api/v1/canvases/compile"
    for sentinel in ("twm_fictional_proof", "rediss://user:fake@winter.example",
                     "postgresql://user:fake@winter.example"):
        doc = {"slug": "bad", "title": sentinel, "blocks": [{"type": "markdown_note", "body": "sample"}]}
        result = client.post(endpoint, json={"format": "pagedoc", "doc": doc})
        assert result.status_code == 422 and sentinel not in result.text
    assert client.post(endpoint, json={"doc": "x" * 65536}).status_code == 413


def test_staging_exposure_requires_inbox_and_explicit_flag():
    delivery = Mock()
    delivery.deliver.return_value = {"delivered": True, "channel": "webhook", "token": "fictional-proof"}
    with TestClient(create_cloud_app(magic_delivery=delivery, expose_token_in_staging=True)) as c:
        path = "/api/v1/auth/magic/start"
        data = {"email": "visitor@example.test"}
        response = c.post(path, json=data)
        assert response.status_code == 200 and "fictional-proof" not in response.text
        assert "staging_delivery_hint" not in response.json()
        delivery.deliver.side_effect = RuntimeError("fictional-failure")
        response = c.post(path, json=data)
        assert response.status_code == 502 and "fictional-failure" not in response.text
        token = delivery.deliver.call_args.args[2]
        assert c.post("/api/v1/auth/magic/verify", json={"token": token}).status_code == 401


def test_file_precedence_and_spa(isolated, monkeypatch):
    config = isolated / "fixture"
    config.write_text("test-only\n")
    monkeypatch.setenv("TRIPWRIGHT_ADMIN_TOKEN", "ignored")
    monkeypatch.setenv("TRIPWRIGHT_ADMIN_TOKEN_FILE", str(config))
    assert read_secret_env("TRIPWRIGHT_ADMIN_TOKEN") == "test-only"
    dist = isolated / "dist"
    dist.mkdir()
    (dist / "index.html").write_text("<p>demo shell</p>")
    (dist / "main.js").write_text("void 0")
    (dist / "outside").symlink_to(config)
    monkeypatch.setenv("TRIPWRIGHT_WEB_SHELL_DIST", str(dist))
    monkeypatch.setenv("TRIPWRIGHT_STAGING_SEED", "0")
    with TestClient(build_staging_app_from_env()) as c:
        assert c.get("/api/v1/canvases").json()["canvases"] == []
        for path in ("/app", "/app/", "/app/deep/link"):
            assert c.get(path).text == "<p>demo shell</p>"
        assert c.get("/app/main.js").text == "void 0"
        assert c.get("/app/outside").status_code == 404
        assert c.get("/admin/health", headers=_bearer("test-only")).status_code == 200


def test_http_merge_enforces_anonymous_proof_in_cloud_server(isolated, monkeypatch):
    monkeypatch.setenv("TRIPWRIGHT_STAGING_SEED", "0")
    with TestClient(build_staging_app_from_env()) as c:
        auth = c.app.state.cloud_auth
        guest = auth.create_anonymous_session(display_name="Guest Rider")
        anon_id = guest["user"]["user_id"]
        anon_proof = guest["anon_session_token"]
        owner = auth.authenticate_identity("web_magic", "owner@example.test", display_name="Owner")
        write_tok = auth.issue_access_token(owner.user_id, provider="web_magic", scopes=("trip:read", "trip:write"))
        # Missing or forged proof must be rejected with 403
        assert c.post("/api/v1/auth/merge", headers=_bearer(write_tok), json={"anon_user_id": anon_id}).status_code == 403
        assert c.post(
            "/api/v1/auth/merge",
            headers=_bearer(write_tok),
            json={"anon_user_id": anon_id, "anon_session_token": "forged.token"},
        ).status_code == 403
        # Valid proof succeeds
        ok = c.post(
            "/api/v1/auth/merge",
            headers=_bearer(write_tok),
            json={"anon_user_id": anon_id, "anon_session_token": anon_proof},
        )
        assert ok.status_code == 200 and ok.json()["merged"] is True
        assert ok.json()["target_user_id"] == owner.user_id
