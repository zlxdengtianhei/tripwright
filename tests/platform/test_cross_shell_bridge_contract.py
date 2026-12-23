"""Zero-mock cross-language contract tests connecting real apps/web-shell and
apps/weapp-shell bundles to a live TripWright Cloud staging server on loopback.

Verifies the real HTTP paths, auth bootstrap (Telegram HMAC & anonymous guest),
request/response payloads, reply markers, privacy interception, and review queue
without mocking HTTP responses.
"""
from __future__ import annotations

from contextlib import contextmanager
import hashlib
import hmac
import json
import os
import shutil
import socket
import subprocess
import sys
import textwrap
import time
from pathlib import Path
from urllib.parse import urlencode
from urllib.request import urlopen

import httpx
import pytest
from starlette.testclient import TestClient

from tripwright.platform.hosting import create_cloud_app

REPO_ROOT = Path(__file__).resolve().parents[2]
WEB_SHELL = REPO_ROOT / "apps" / "web-shell"
WEAPP_SHELL = REPO_ROOT / "apps" / "weapp-shell"
DEMO_TG_TOKEN = "123456:fictional-contract-test-bot-token"


def _free_port() -> int:
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])


def _signed_init_data(bot_token: str) -> str:
    auth_date = str(int(time.time()))
    user_json = json.dumps({"id": 77882027, "first_name": "Lina", "username": "lina_contract"}, separators=(",", ":"))
    fields = {"auth_date": auth_date, "query_id": "AAE_contract", "user": user_json}
    data_check = "\n".join(f"{k}={fields[k]}" for k in sorted(fields))
    secret_key = hmac.new(b"WebAppData", bot_token.encode("utf-8"), hashlib.sha256).digest()
    sig = hmac.new(secret_key, data_check.encode("utf-8"), hashlib.sha256).hexdigest()
    return urlencode({**fields, "hash": sig})


@contextmanager
def _cloud_server(tmp_path: Path, port: int):
    env = {k: v for k, v in os.environ.items() if not k.startswith("TRIPWRIGHT_")}
    env.update(
        PYTHONPATH=str(REPO_ROOT / "src"),
        TRIPWRIGHT_HOST="127.0.0.1",
        TRIPWRIGHT_PORT=str(port),
        TRIPWRIGHT_DATA_DIR=str(tmp_path / "cloud_data"),
        TRIPWRIGHT_TG_BOT_TOKEN=DEMO_TG_TOKEN,
        TRIPWRIGHT_STAGING_SEED="1",
    )
    proc = subprocess.Popen(
        [sys.executable, "-m", "tripwright.platform.cloud_server"],
        env=env,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
    )
    base = f"http://127.0.0.1:{port}"
    try:
        for _ in range(400):  # up to a minute: a busy machine takes long to import everything
            if proc.poll() is not None:
                out = proc.stdout.read().decode("utf-8", errors="replace") if proc.stdout else ""
                raise RuntimeError(f"cloud_server failed to start:\n{out}")
            try:
                if urlopen(f"{base}/readyz", timeout=1).status == 200:
                    break
            except OSError:
                time.sleep(0.15)
        else:
            raise RuntimeError("cloud_server did not become ready in time")
        yield base
    finally:
        proc.terminate()
        try:
            proc.communicate(timeout=10)
        except subprocess.TimeoutExpired:
            proc.kill()
            proc.communicate(timeout=5)


@pytest.fixture()
def live_cloud_server(tmp_path: Path):
    with _cloud_server(tmp_path, _free_port()) as base:
        yield base


def test_default_merge_requires_guest_proof():
    app = create_cloud_app()
    auth = app.state.cloud_auth
    user = auth.authenticate_identity("web_magic", "guest-target")
    token = auth.issue_access_token(user.user_id, scopes=("trip:write",))
    with TestClient(app) as client:
        guest = client.post("/api/v1/auth/anonymous").json()
        headers = {"Authorization": f"Bearer {token}"}
        body = {"anon_user_id": guest["user"]["user_id"]}
        denied = client.post("/api/v1/auth/merge", headers=headers, json=body)
        assert denied.status_code == 403 and denied.json()["error"] == "invalid_anonymous_proof"
        body["anon_session_token"] = guest["anon_session_token"]
        assert client.post("/api/v1/auth/merge", headers=headers, json=body).status_code == 200
        assert client.get("/api/v1/copy-bridge/demo/history", headers=headers).status_code == 403


def test_cloud_bridge_survives_process_restart(tmp_path):
    port = _free_port()
    path = "/api/v1/copy-bridge/vienna-alps-demo"
    with _cloud_server(tmp_path, port) as base, httpx.Client(base_url=base) as client:
        guest = client.post("/api/v1/auth/anonymous").json()
        headers = {"Authorization": "Bearer " + guest["access_token"]}
        imported = client.post(path + "/import", headers=headers, json={"raw_text": "Check train"})
        assert imported.status_code == 201
        key = imported.json()["import_id"]
        assert (tmp_path / "cloud_data/signing_secret").stat().st_mode & 0o777 == 0o600

    with _cloud_server(tmp_path, port) as base, httpx.Client(base_url=base, headers=headers) as client:
        assert client.get(path + "/pending").json()["pending"][0]["import_id"] == key
        review = path + f"/pending/{key}/review"
        assert client.post(review, json={"decision": "approve"}).status_code == 200
        assert client.post(review, json={"decision": "reject"}).status_code == 404
        assert client.get(path + "/history?status=pending_review").status_code == 400
        assert client.get(path + "/history?status=rejected").json()["history"] == []
        history = client.get(path + "/history?status=approved").json()["history"]
        assert len(history) == 1 and history[0]["status"] == "approved" and history[0]["import_id"] == key
        telegram = client.post("/api/v1/auth/telegram", json={"init_data": _signed_init_data(DEMO_TG_TOKEN)}).json()
        account = {"Authorization": "Bearer " + telegram["access_token"]}
        assert client.get(path + "/history", headers=account).json()["history"] == []
        merged = client.post("/api/v1/auth/merge", headers=account, json={
            "anon_user_id": guest["user"]["user_id"], "anon_session_token": guest["anon_session_token"],
        })
        assert merged.status_code == 200 and merged.json()["migrated_resources"] == 1

    with _cloud_server(tmp_path, port) as base, httpx.Client(base_url=base) as client:
        assert client.get(path + "/history", headers=headers).status_code == 401
        assert client.get(path + "/history", headers=account).json()["history"][0]["import_id"] == key
        login = client.post("/api/v1/auth/telegram", json={"init_data": _signed_init_data(DEMO_TG_TOKEN)})
        assert login.json()["user"]["user_id"] == telegram["user"]["user_id"]


def test_web_shell_live_copy_bridge_contract(live_cloud_server: str):
    if shutil.which("node") is None or not (WEB_SHELL / "node_modules" / "vite").exists():
        pytest.skip("node or apps/web-shell/node_modules not installed")

    init_data = _signed_init_data(DEMO_TG_TOKEN)
    script = textwrap.dedent(
        """
        import assert from 'node:assert/strict'
        import { createServer } from 'vite'

        const BASE = process.env.CONTRACT_BASE
        const INIT_DATA = process.env.CONTRACT_INIT_DATA
        const realFetch = globalThis.fetch
        globalThis.fetch = (input, init) => {
          const url = typeof input === 'string' && input.startsWith('/') ? BASE + input : input
          return realFetch(url, init)
        }
        globalThis.window = Object.assign(new EventTarget(), {
          location: { search: '' },
          Telegram: { WebApp: { initData: INIT_DATA, ready() {}, expand() {} } },
        })

        const server = await createServer({
          root: process.cwd(),
          configFile: false,
          server: { middlewareMode: true, hmr: false, watch: null },
        })
        try {
          const api = await server.ssrLoadModule('/src/api.ts')
          const uid = await api.authTelegram(INIT_DATA)
          assert(uid && uid.startsWith('usr_'), 'Expected Telegram unified user_id, got: ' + uid)

          const list = await api.loadCanvases()
          assert.equal(list.source, 'live')
          assert(list.data.length >= 3)

          const canvas = await api.loadCanvas('vienna-alps-demo')
          assert.equal(canvas.source, 'live')
          assert(canvas.data && canvas.data.elements && canvas.data.state, 'Expected unwrapped render_ir')

          const pack = await api.bridgePack('检查周四换乘余量')
          assert.equal(pack.source, 'live', 'bridgePack must hit live backend, not demo fallback')
          assert(pack.data.promptText.includes('---TRIPWRIGHT-REPLY-BEGIN---'))
          assert(pack.data.promptText.includes('---TRIPWRIGHT-REPLY-END---'))

          const sampleReply = [
            '---TRIPWRIGHT-REPLY-BEGIN---',
            JSON.stringify({
              trip_id: 'vienna-alps-demo',
              summary: '周四建议预留 25 分钟换乘',
              requirements: ['周四不坐早于 08:00 的列车'],
              todos: ['官网核实冬季接驳时刻'],
            }),
            '---TRIPWRIGHT-REPLY-END---',
          ].join('\\n')

          const imported = await api.bridgeIngest(sampleReply)
          assert.equal(imported.source, 'live', 'bridgeIngest must succeed against live backend')
          assert.equal(imported.data.status, 'pending_review')
          assert(imported.data.id && !imported.data.id.startsWith('local-'))
          assert(!imported.data.warnings.includes('empty_reply'), 'raw_text must not be dropped empty')
          assert(imported.data.items.length >= 2, 'Expected parsed requirement + todo items')

          const pending = await api.bridgePending()
          assert.equal(pending.source, 'live')
          assert(pending.data.some((p) => p.id === imported.data.id && p.status === 'pending_review'))

          const reviewed = await api.bridgeReview(imported.data.id, 'accept')
          assert.equal(reviewed.source, 'live')

          const after = await api.bridgePending()
          assert.equal(after.source, 'live')
          assert(!after.data.some((p) => p.id === imported.data.id))

          const blocked = await api.bridgeIngest('确认订单号 FX20300714A')
          assert.equal(blocked.source, 'live')
          assert.equal(blocked.data.status, 'blocked_privacy')

          const blockedPack = await api.bridgePack('请核对订单号 FX20300714A')
          assert.equal(blockedPack.source, 'live', 'Export 422 must never fall back to local demo pack')
          assert.equal(blockedPack.status, 422)
          assert.equal(blockedPack.data.blocked, true)
          assert.equal(blockedPack.data.promptText, '')
          console.log('WEB_SHELL_LIVE_CONTRACT_OK')
        } finally {
          await server.close()
        }
        """
    )
    res = subprocess.run(
        ["node", "--input-type=module", "-e", script],
        cwd=str(WEB_SHELL),
        env={**os.environ, "CONTRACT_BASE": live_cloud_server, "CONTRACT_INIT_DATA": init_data},
        capture_output=True,
        text=True,
        timeout=45,
    )
    assert res.returncode == 0, f"STDOUT:\n{res.stdout}\nSTDERR:\n{res.stderr}"
    assert "WEB_SHELL_LIVE_CONTRACT_OK" in res.stdout


def test_weapp_shell_dist_live_copy_bridge_contract(live_cloud_server: str):
    if shutil.which("node") is None or not (WEAPP_SHELL / "dist" / "pages" / "bridge" / "index.js").exists():
        pytest.skip("node or apps/weapp-shell/dist not built")

    script = textwrap.dedent(
        """
        import assert from 'node:assert/strict'
        import { createRequire } from 'node:module'

        const BASE = process.env.CONTRACT_BASE
        const require = createRequire(import.meta.url)
        let app, page, clipboard
        const pendingPromises = []
        globalThis.App = (opts) => { app = opts }
        globalThis.getApp = () => app
        globalThis.Page = (opts) => {
          page = { ...opts, setData(u) { Object.assign(this.data, u) } }
        }
        globalThis.wx = {
          setClipboardData(opts) { clipboard = opts.data; opts.success?.() },
          request(opts) {
            const p = fetch(opts.url, {
              method: opts.method || 'GET',
              headers: { 'Content-Type': 'application/json', ...(opts.header || {}) },
              body: opts.data ? JSON.stringify(opts.data) : undefined,
            }).then(async (r) => {
              let data = null
              try { data = await r.json() } catch {}
              opts.success?.({ statusCode: r.status, data })
            }).catch((err) => {
              opts.fail?.(err)
            }).finally(() => {
              opts.complete?.()
            })
            pendingPromises.push(p)
          },
        }

        require('./dist/app.js')
        app.globalData.apiBase = BASE
        app.globalData.authToken = ''
        require('./dist/pages/bridge/index.js')

        page.copyTrip()
        assert(clipboard.includes('---TRIPWRIGHT-REPLY-BEGIN---'))
        assert(clipboard.includes('"trip_id":"vienna-alps-demo"'))

        const validReply = [
          '---TRIPWRIGHT-REPLY-BEGIN---',
          JSON.stringify({ trip_id: 'vienna-alps-demo', summary: '周三下午换抱石', todos: ['确认岩馆租鞋费'] }),
          '---TRIPWRIGHT-REPLY-END---',
        ].join('\\n')
        page.onReply({ detail: { value: validReply } })
        page.submit()
        // Wait for chained /api/v1/auth/anonymous -> /api/v1/copy-bridge/vienna-alps-demo/import
        while (pendingPromises.length > 0) {
          const batch = pendingPromises.splice(0, pendingPromises.length)
          await Promise.all(batch)
        }
        assert.equal(page.data.busy, false)
        assert.equal(page.data.reply, '', 'Successful submit must clear reply; message was: ' + page.data.message)
        assert.match(page.data.message, /已进入待审/)
        assert(app.globalData.authToken, 'Expected cached anonymous Bearer token')

        // Verify pending item really persisted in live backend under that anonymous session
        const pendingRes = await fetch(`${BASE}/api/v1/copy-bridge/vienna-alps-demo/pending`, {
          headers: { Authorization: `Bearer ${app.globalData.authToken}` },
        })
        assert.equal(pendingRes.status, 200)
        const pendingBody = await pendingRes.json()
        assert(Array.isArray(pendingBody.pending) && pendingBody.pending.length === 1)
        assert.equal(pendingBody.pending[0].parsed.status, 'pending_review')
        assert(pendingBody.pending[0].parsed.items.length >= 1)

        // Verify privacy-blocked reply returns 422 and preserves text
        page.onReply({ detail: { value: '订单号 FX20300714A' } })
        page.submit()
        while (pendingPromises.length > 0) {
          const batch = pendingPromises.splice(0, pendingPromises.length)
          await Promise.all(batch)
        }
        assert.equal(page.data.reply, '订单号 FX20300714A')
        assert.match(page.data.message, /敏感信息/)
        console.log('WEAPP_SHELL_LIVE_CONTRACT_OK')
        """
    )
    res = subprocess.run(
        ["node", "--input-type=module", "-e", script],
        cwd=str(WEAPP_SHELL),
        env={**os.environ, "CONTRACT_BASE": live_cloud_server},
        capture_output=True,
        text=True,
        timeout=45,
    )
    assert res.returncode == 0, f"STDOUT:\n{res.stdout}\nSTDERR:\n{res.stderr}"
    assert "WEAPP_SHELL_LIVE_CONTRACT_OK" in res.stdout
