from __future__ import annotations

import base64
import secrets

import pytest
from starlette.testclient import TestClient

from tripwright.platform.hosting import create_cloud_app
from tripwright.platform.site_gate import SitePasscodeGateMiddleware


@pytest.fixture
def gate(tmp_path):
    password = secrets.token_urlsafe(24)
    (tmp_path / "index.html").write_text("private-shell")
    app = create_cloud_app(site_passcode=password, landing_html={"zh": "private-landing", "en": "private-landing"}, web_shell_dist=tmp_path)
    with TestClient(app, follow_redirects=False) as client:
        yield client, password


def private(response, status):
    assert response.status_code == status
    assert response.headers["cache-control"] == "private, no-store"
    assert response.headers["x-robots-tag"] == "noindex, nofollow"


def test_whole_site(gate):
    client, password = gate
    for path in ("/", "/app", "/app/assets/main.js", "/readyz", "/t/sample", "/favicon.ico",
                 "/_gate/extra", "/api/v1/canvases", "/oauth/token", "/admin/health", "/mcp", "/mcp/"):
        response = client.get(path)
        private(response, 401)
        assert password not in response.text and "private-" not in response.text
        if path.startswith(("/api/", "/mcp", "/oauth/", "/admin/")):
            assert response.json() == {"error": "site_passcode_required"}
        else:
            assert 'name="passcode"' in response.text
    private(client.head("/healthz"), 401)
    private(client.post("/healthz"), 401)
    assert client.post("/").json()["error"] == "site_passcode_required"
    assert client.get("/", headers={"Accept": "application/json"}).json()["error"] == "site_passcode_required"
    private(client.get("/_gate/unlock"), 200)
    response = client.get("/", auth=("guest", password))
    private(response, 200)
    assert response.text == "private-landing"
    private(client.get("/app/", headers={"X-Tripwright-Site-Passcode": password}), 200)
    private(client.get("/", headers={"Authorization": "Basic !bad!"}), 401)
    bad = base64.b64encode(password.encode()).decode()
    private(client.get("/", headers={"Authorization": "Basic " + bad}), 401)


def test_cookie_tamper_expiry_logout(gate, monkeypatch):
    client, password = gate
    private(client.post("/_gate/unlock", data={"passcode": "wrong"}), 401)
    res = client.post("/_gate/unlock", data={"passcode": password, "next": "/app/"})
    private(res, 303)
    assert res.headers["location"] == "/app/"
    cookie = res.headers["set-cookie"]
    assert password not in cookie and "HttpOnly" in cookie and "Max-Age=86400" in cookie
    assert "SameSite=lax" in cookie and "Path=/" in cookie
    private(client.get("/"), 200)
    original = client.cookies["tw_site_gate"]
    client.cookies.clear()
    client.cookies.set("tw_site_gate", original[:-1] + ("0" if original[-1] != "0" else "1"))
    private(client.get("/"), 401)
    client.cookies.clear()
    client.cookies.set("tw_site_gate", original)
    with monkeypatch.context() as m:
        m.setattr("tripwright.platform.site_gate.time.time", lambda: int(original.split(".")[0]) + 1)
        private(client.get("/"), 401)
    client.cookies.clear()
    client.post("/_gate/unlock", data={"passcode": password})
    private(client.post("/_gate/logout"), 303)
    private(client.get("/"), 401)


@pytest.mark.parametrize("target", ["//away", "/\\away", "https://away", "/%252faway", "/\r\naway", "/https:away"])
def test_safe_redirect_and_secure(gate, target):
    client, password = gate
    res = client.post("/_gate/unlock", data={"next": target, "passcode": password},
                      headers={"X-Forwarded-Proto": "https"})
    assert res.headers["location"] == "/" and "Secure" in res.headers["set-cookie"]


def test_window_and_ip_priority(gate, monkeypatch):
    client, password = gate
    headers = {"CF-Connecting-IP": "192.0.2.1", "X-Forwarded-For": "192.0.2.2, 192.0.2.3"}
    for i in range(7):
        private(client.get("/", auth=("u", "wrong"), headers=headers), 401)
    private(client.get("/", auth=("u", password), headers=headers), 200)
    for i in range(8):
        result = client.post("/_gate/unlock", data={"passcode": "no"}, headers=headers)
        private(result, 429 if i == 7 else 401)
    assert 0 < int(result.headers["retry-after"]) <= 900
    private(client.get("/", auth=("u", password), headers=headers), 429)
    private(client.get("/", auth=("u", password)), 200)
    import time
    future = time.monotonic() + 901
    monkeypatch.setattr("tripwright.platform.site_gate.time.monotonic", lambda: future)
    private(client.get("/", auth=("u", password), headers=headers), 200)


def test_file_policy(tmp_path):
    path = tmp_path / "code"
    path.write_text(secrets.token_hex(18))
    path.chmod(0o644)
    link = tmp_path / "link"
    link.symlink_to(path)
    for invalid in [path, tmp_path, tmp_path / "missing"]:
        with pytest.raises(ValueError):
            SitePasscodeGateMiddleware(None, passcode_file=invalid)
    path.chmod(0o600)
    SitePasscodeGateMiddleware(None, passcode_file=path)
    with pytest.raises(ValueError):
        SitePasscodeGateMiddleware(None, passcode_file=link)
    path.write_text("  \n")
    with pytest.raises(ValueError):
        SitePasscodeGateMiddleware(None, passcode_file=path)
