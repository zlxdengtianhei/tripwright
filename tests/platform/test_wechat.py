"""Signing in from the WeChat mini program, and its built pages against a real server."""
from __future__ import annotations

import json
import os
import shutil
import subprocess
from pathlib import Path

import httpx
import pytest
from oauth_fakes import CLIENT_SECRET, Browser, FakeVendor, FakeWeChat, configure_site, free_port, serve
from starlette.testclient import TestClient

from tripwright.platform.cloud_server import build_staging_app_from_env
from tripwright.platform.hosting import create_cloud_app

SHELL = Path(__file__).parents[2] / "apps/weapp-shell"

# The built pages, with WeChat replaced by real HTTP. Each line on stdin opens a page or presses something.
RUN_PAGES = """
import { createRequire } from 'node:module'
import { createInterface } from 'node:readline'
const require = createRequire(process.cwd() + '/')
let page
globalThis.App = () => {}
globalThis.Page = options => { page = { ...options, setData(update) { Object.assign(this.data, update) } } }
globalThis.wx = {
  getAppBaseInfo: () => ({ language: 'en' }), setNavigationBarTitle() {}, navigateBack() {},
  login: ({ success }) => success({ code: 'code-phone' }),
  setClipboardData: async ({ data }) => { globalThis.clipboard = data },
  request: ({ url, method, data, header, success, fail }) => fetch(process.env.SITE + url.slice('https://demo.example.invalid'.length), {
    method, headers: { 'Content-Type': 'application/json', ...header }, body: data && JSON.stringify(data),
  }).then(async reply => success({ statusCode: reply.status, data: await reply.json().catch(() => '') }), fail),
}
const open = async (name, query) => {
  delete require.cache[require.resolve('./dist/pages/' + name + '/index.js')]
  require('./dist/pages/' + name + '/index.js')
  page.onLoad?.(query)
  page.onShow?.()
  while (page.data.state === 'loading') await new Promise(done => setTimeout(done, 10))
}
for await (const line of createInterface({ input: process.stdin })) {
  const reply = await new Function('open', 'type', 'return (async () => {' + line + '})()')(
    (name, query) => open(name, query).then(() => page), value => ({ detail: { value } }))
  console.log(JSON.stringify(reply ?? page.data))
}
"""


@pytest.fixture
def wechat(monkeypatch):
    fake = FakeWeChat()
    with serve(fake.app, free_port()) as base:
        fake.install(monkeypatch, base)
        yield fake


def test_a_wx_login_code_opens_the_same_account_each_time(tmp_path, monkeypatch, wechat, caplog):
    caplog.set_level("DEBUG")
    wechat.people |= {"code-2": "oFakeOpenId_1", "code-3": "oFakeOpenId_3"}
    configure_site(monkeypatch, tmp_path / "data", "http://127.0.0.1:18790")
    with TestClient(build_staging_app_from_env(), base_url="http://127.0.0.1:18790") as client:
        def sign_in(code: str):
            return client.post("/api/v1/auth/wechat", json={"code": code})

        first, again, other = (sign_in(code) for code in ("code-1", "code-2", "code-3"))
        assert first.json()["user"]["user_id"] == again.json()["user"]["user_id"] != other.json()["user"]["user_id"]
        assert "session_key" not in first.text and "oFakeOpenId" not in first.text and not client.cookies
        bearer = {"Authorization": f"Bearer {first.json()['access_token']}"}
        made = client.post("/api/v1/trips", headers=bearer, json={"title": "Lake", "start": "2027-02-10", "end": "2027-02-11"})
        assert made.status_code == 201
        assert client.get("/api/v1/trips", headers={"Authorization": f"Bearer {other.json()['access_token']}"}).json()["trips"] == []

        for code, error in (("code-1", "provider_rejected"), ("", "provider_rejected"), ("never-issued", "provider_rejected")):
            assert (sign_in(code).status_code, sign_in(code).json()["error"]) == (400, error)
        for wechat.problem in (-1, 45011, 40013):
            assert (sign_in("code-9").status_code, sign_in("code-9").json()["error"]) == (502, "provider_unavailable")
        assert "errcode 40013" in caplog.text, "the operator has to find out that the app id is wrong"
        assert CLIENT_SECRET not in caplog.text


def test_sign_in_is_off_without_credentials_and_half_of_them_stop_the_start(tmp_path, monkeypatch):
    assert TestClient(create_cloud_app()).post("/api/v1/auth/wechat", json={"code": "x"}).status_code == 503
    configure_site(monkeypatch, tmp_path / "data", "http://127.0.0.1:18790")
    monkeypatch.setenv("TRIPWRIGHT_WECHAT_APP_ID", "wx0123456789abcdef")
    monkeypatch.delenv("TRIPWRIGHT_WECHAT_APP_SECRET", raising=False)
    with pytest.raises(ValueError, match="TRIPWRIGHT_WECHAT_APP_SECRET"):
        build_staging_app_from_env()


@pytest.mark.skipif(not (shutil.which("node") and (SHELL / "dist/pages/trip/index.js").is_file()
                         and "https://demo.example.invalid" in "".join(p.read_text() for p in (SHELL / "dist").glob("*.js"))),
                    reason="needs Node and apps/weapp-shell built with VITE_API_BASE=https://demo.example.invalid")
def test_built_pages_sign_in_read_change_and_connect(tmp_path, monkeypatch, wechat):
    vendor = FakeVendor()
    with serve(vendor.app, free_port()) as vendor_base:
        vendor.install(monkeypatch, vendor_base)
        port = free_port()
        configure_site(monkeypatch, tmp_path / "data", f"http://127.0.0.1:{port}")
        with serve(build_staging_app_from_env(), port) as base:
            web = Browser(base)
            web.sign_in("github")
            web.post("/trips/new", data={"title": "Lake weekend", "start": "2027-02-10", "end": "2027-02-11"})
            (tmp_path / "pages.mjs").write_text(RUN_PAGES)
            wechat.people["code-phone"] = "oFakeOpenId_phone"
            listing = "return (await open('trips')).data"
            connect = "const page = await open('link'); page.onCode(type('CODE')); await page.look(); await page.agree(); return page.data"
            phone = subprocess.Popen(["node", str(tmp_path / "pages.mjs")], cwd=SHELL, env={**os.environ, "SITE": base},
                                     stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True)

            def do(step: str) -> dict:
                phone.stdin.write(step + "\n")
                phone.stdin.flush()
                return json.loads(phone.stdout.readline())

            try:
                before = do(listing)
                assert (before["state"], before["trips"]) == ("ready", []), before
                code = str(httpx.URL(str(web.post("/auth/link/new", data={"to": "wechat"}).url)).params["code"])
                asked = do(connect.replace("CODE", code))
                assert asked["step"] == "waiting" and "Nora Example" in asked["about"], asked
                assert do(listing)["trips"] == [], "the website has not agreed yet"
                assert "WeChat account" in web.get("/auth/link", params={"code": code}).text
                web.post("/auth/link", data={"code": code, "act": "confirm"})
                trips = do(listing)["trips"]
                assert [trip["title"] for trip in trips] == ["Lake weekend"]
                changed = do(f"const page = await open('trip', {{ id: '{trips[0]['id']}' }}); page.onDay(type('1')); page.onTime(type('10:00')); "
                             "page.onText(type('Row across the lake')); await page.save(); return page.data")
                assert [line["what"] for line in changed["days"][1]["lines"]] == ["Row across the lake"], changed
                assert changed["note"] == "Saved as version 2."
                assert "Row across the lake" in web.get(f"/trips/{trips[0]['id']}").text
                copied = do(f"const page = await open('bridge', {{ id: '{trips[0]['id']}' }}); await page.copyTrip(); return {{ text: globalThis.clipboard }}")
                assert "Lake weekend" in copied["text"]
                paste = f"const page = await open('bridge', {{ id: '{trips[0]['id']}' }}); page.onReply(type('REPLY')); await page.submit(); return page.data"
                kept = do(paste.replace("REPLY", "订单号 FX20300714A"))
                assert kept["failed"] and kept["reply"] and kept["message"].startswith("Not saved"), kept
                sent = do(paste.replace("REPLY", "Take the early boat on the second day"))
                assert not sent["failed"] and sent["reply"] == "", sent
                waiting = web.get(f"/api/v1/copy-bridge/{trips[0]['id']}/pending").json()["pending"]
                assert len(waiting) == 1, "the answer waits for the person on the website; the trip has not changed"
                assert "early boat" not in web.get(f"/trips/{trips[0]['id']}").text
            finally:
                phone.kill()
                phone.wait(10)
