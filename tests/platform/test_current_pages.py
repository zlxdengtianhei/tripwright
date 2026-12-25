"""The current server-rendered pages carry planning, free-use counts, guide uploads and where each stop came from.

Everything goes in through HTTP unless a test says it builds stored data directly to exercise escaping. People, trips and
places are made up.
"""
from __future__ import annotations

import base64
import hashlib
import json
import re
import shutil
import subprocess
from pathlib import Path

import pytest
from guide_fakes import gemini  # noqa: F401  (a fixture)
from guide_pictures import zipped
from plan_fakes import chart, planning  # noqa: F401  (fixtures)
from test_guides import send, settled, until
from test_planner import adopt, one_change  # noqa: F401  (one_change is a fixture)
from test_trip_space import ORIGIN, Traveler, boot, plan_of  # noqa: F401  (boot is a fixture)

from tripwright.platform import pages
from tripwright.platform.guides.routes import _metadata

HTML = {"Accept-Language": "en"}
ZH = {"Accept-Language": "zh"}
MILL = "* The old mill / Example Bay / sight\nShut on Mondays"
BAD_NAME = '<script>alert(1)</script> " onclick="alert(1)'
BAD_TEXT = '正文 <script>alert(1)</script> " onclick="alert(1)'


def page(who: Traveler, address: str, lang: str = "en") -> str:
    answer = who.browser.get(address, headers={"Accept-Language": lang})
    assert answer.status_code == 200, (address, answer.status_code, answer.text[:200])
    return answer.text


def wait_plan(who: Traveler, trip: str = "sea") -> dict:
    def look():
        answer = who.browser.get(f"/api/v1/trips/{trip}/plan")
        assert answer.status_code == 200, answer.text
        data = answer.json()
        return data if data["state"] not in ("waiting", "working") else None

    return until(look, seconds=30)


def scripts_in(html: str) -> list[tuple[str, str]]:
    found = []
    for match in re.finditer(r"<script\b([^>]*)>(.*?)</script>", html, re.IGNORECASE | re.DOTALL):
        attrs, body = match.group(1), match.group(2)
        if re.search(r"\bsrc\s*=", attrs, re.IGNORECASE) or "application/json" in attrs.lower():
            continue
        found.append((attrs, body))
    return found


# --- switches off ------------------------------------------------------------------------------------------------------


def test_switches_off_keep_guides_planning_and_dashboard_as_before(boot, monkeypatch):  # noqa: F811
    monkeypatch.setenv("TRIPWRIGHT_VERTEX_API_KEY", "test-key-of-the-site")
    monkeypatch.setenv("TRIPWRIGHT_GUIDES", "0")
    monkeypatch.setenv("TRIPWRIGHT_PLANNER", "0")
    with boot() as client:
        nora = Traveler(client, "nora")
        nora.make("sea")
        for lang in ("en", "zh"):
            text = page(nora, "/trips/sea", lang)
            assert "/trips/sea/guides" not in text
            assert 'id="plan"' not in text
            assert "Free plans left" not in text and "免费排行程还剩" not in text
            assert "Free changes left" not in text and "免费修改还剩" not in text
        assert nora.browser.get("/trips/sea/guides").status_code == 404
        assert nora.browser.post("/trips/sea/plan/start", headers={"Origin": ORIGIN}).status_code == 404
        assert nora.browser.post("/trips/sea/plan/stop", headers={"Origin": ORIGIN}).status_code == 404
        home = page(nora, "/", "en")
        assert 'name="plan"' not in home and 'id="plan"' not in home


# --- planning, allowance and sources ------------------------------------------------------------------------------------


def test_trip_page_shows_allowance_panel_sources_and_guides_entry_in_both_languages(boot, planning, chart):  # noqa: F811
    with boot() as client:
        nora = Traveler(client, "nora")
        nora.make("sea", requirements=["Something by the water"])
        assert '<input type="checkbox" name="plan" value="true">' in page(nora, "/", "en")
        for lang, words in (
            ("en", ("Plan this trip on the site", "Free plans left: 1. Free changes left: 5.", "Free changes left: 5.",
                    "The site has not planned this trip yet.", "Guides (0)", "Plan the trip")),
            ("zh", ("网站排行程", "免费排行程还剩 1 次，免费修改还剩 5 次。", "免费修改还剩 5 次。",
                    "网站还没排过这趟。", "攻略（0 页）", "排一趟行程")),
        ):
            text = page(nora, "/trips/sea", lang)
            assert all(word in text for word in words), (lang, [word for word in words if word not in text])
            assert 'id="plan"' in text and 'data-plan-section' in text
            assert 'action="/trips/sea/plan/start"' in text and 'action="/trips/sea/plan/stop"' in text
            assert 'href="/trips/sea/guides"' in text
        send(nora, zipped({"a.png": planning.draw(MILL)}), "guide.zip")
        settled(nora)
        assert "Guides (1)" in page(nora, "/trips/sea", "en")
        assert "攻略（1 页）" in page(nora, "/trips/sea", "zh")

        started = nora.browser.post("/trips/sea/plan/start", headers={**HTML, "Origin": ORIGIN}, follow_redirects=False)
        assert started.status_code == 303 and started.headers["location"] == "/trips/sea#plan"
        assert wait_plan(nora)["state"] == "done"
        en, zh = page(nora, "/trips/sea", "en"), page(nora, "/trips/sea", "zh")
        assert "The plan is ready." in en and "这趟排好了。" in zh
        assert "Source: " in en and "guide.zip" in en and "出处：" in zh and "guide.zip" in zh
        assert 'href="/trips/sea/guides">See the guide</a>' in en and 'href="/trips/sea/guides">看这张攻略</a>' in zh
        assert "Free plans left: 0. Free changes left: 5." in en and "免费排行程还剩 0 次" in zh
        assert "Your free plan is used" in en and 'href="/connect"' in en
        assert 'name="plan"' not in page(nora, "/", "en")
        assert "免费的排行程次数用完了" in zh and 'href="/connect"' in zh


def test_unlimited_account_and_used_up_without_apps_are_said_plainly(boot, planning, chart, monkeypatch):  # noqa: F811
    monkeypatch.setenv("TRIPWRIGHT_UNLIMITED_ACCOUNTS", "dev_local:local:nora")
    with boot() as client:
        nora = Traveler(client, "nora")
        nora.make("sea")
        assert '<input type="checkbox" name="plan" value="true">' in page(nora, "/", "en")
        for lang, words in (("en", ("Your account has no limit.", "Your account has no limit on changes.")),
                            ("zh", ("你的账号不限次数。", "你的账号不限修改次数。"))):
            text = page(nora, "/trips/sea", lang)
            assert all(word in text for word in words)
    monkeypatch.delenv("TRIPWRIGHT_UNLIMITED_ACCOUNTS", raising=False)
    monkeypatch.setenv("TRIPWRIGHT_AI_APP_ACCOUNTS", "dev_local:local:someone-else")
    with boot() as client:
        omar = Traveler(client, "omar")
        omar.make("sea", requirements=["Something by the water"], plan=True)
        assert wait_plan(omar)["state"] == "done"
        for lang, words in (("en", ("Your free plan is used", "edit it yourself")),
                            ("zh", ("免费的排行程次数用完了", "手动增删改不限次数"))):
            text = page(omar, "/trips/sea", lang)
            assert all(word in text for word in words)
            assert 'href="/connect"' not in text and "Claude or ChatGPT" not in text and "Claude 或 ChatGPT" not in text


def test_no_script_plan_routes_start_and_stop_and_reject_another_account(boot, planning, chart):  # noqa: F811
    with boot() as client:
        nora, omar = Traveler(client, "nora"), Traveler(client, "omar")
        nora.make("sea", requirements=["Something by the water"])
        omar.make("hills")
        for address in ("/trips/sea/plan/start", "/trips/sea/plan/stop"):
            assert omar.browser.post(address, headers={"Origin": ORIGIN}).status_code == 404
        planning.holding = True
        begun = nora.browser.post("/trips/sea/plan/start", headers={"Origin": ORIGIN}, follow_redirects=False)
        assert begun.status_code == 303 and begun.headers["location"] == "/trips/sea#plan"
        until(lambda: nora.browser.get("/api/v1/trips/sea/plan").json()["state"] == "working", seconds=15)
        assert "Planning this trip…" in page(nora, "/trips/sea", "en")
        stopped = nora.browser.post("/trips/sea/plan/stop", headers={"Origin": ORIGIN}, follow_redirects=False)
        assert stopped.status_code == 303 and stopped.headers["location"] == "/trips/sea#plan"
        planning.holding = False
        assert "Stopped. The trip is unchanged." in page(nora, "/trips/sea", "en")
        assert "Free plans left: 1. Free changes left: 5." in page(nora, "/trips/sea", "en")


def test_planner_only_keeps_planning_and_hides_guides(boot, planning, chart, monkeypatch):  # noqa: F811
    monkeypatch.setenv("TRIPWRIGHT_GUIDES", "0")
    with boot() as client:
        nora = Traveler(client, "nora")
        nora.make("sea")
        text = page(nora, "/trips/sea", "en")
        assert 'id="plan"' in text and "Free plans left: 1" in text
        assert "/trips/sea/guides" not in text
        assert nora.browser.get("/trips/sea/guides").status_code == 404


def test_zero_free_changes_are_shown_in_the_sentence_box(boot, planning, chart, one_change):  # noqa: F811
    with boot() as client:
        nora = Traveler(client, "nora")
        nora.make("sea", requirements=["Something by the water"])
        for _ in range(5):
            assert adopt(nora).status_code == 200
        for lang, words in (("en", ("Free changes are used up; editing the trip yourself has no limit.",)),
                            ("zh", ("免费修改用完了，手动改行程不限次数。",))):
            assert all(word in page(nora, "/trips/sea", lang) for word in words)


def test_guides_only_page_has_no_plan_button_and_no_plan_panel(boot, gemini, monkeypatch):  # noqa: F811
    monkeypatch.setenv("TRIPWRIGHT_PLANNER", "0")
    with boot() as client:
        nora = Traveler(client, "nora")
        nora.make("sea")
        text = page(nora, "/trips/sea/guides", "en")
        assert "data-guide-app" in text
        assert 'href="/trips/sea#plan"' not in text and "Plan this trip" not in text
        assert 'id="plan"' not in page(nora, "/trips/sea", "en")


# --- the guides page ---------------------------------------------------------------------------------------------------


def test_guides_page_shows_uploads_phone_help_files_pages_find_stops_and_actions(boot, planning, chart):  # noqa: F811
    planning.garbled = {"Page 1"}
    with boot() as client:
        nora = Traveler(client, "nora")
        plan = plan_of("sea", "Sea", text="Visit The old mill")
        nora.save(nora.call("turn", {"text": "To the sea"}), plan)
        send(nora, zipped({"ok.png": planning.draw(MILL), "bad.png": planning.draw("Page 1")}), "中文攻略.zip")
        listed = settled(nora)
        assert [file["state"] for file in listed["files"]] == ["done"]
        assert {page_["state"] for page_ in listed["pages"]} == {"done", "failed"}
        for lang, words in (
            ("en", ("Upload guide files", "Drop files here, or choose files", "Add a link", "Paste text",
                    "Sending screenshots from an iPhone or Android phone",
                    "These phone steps have not yet been checked on a real iPhone or Android phone.",
                    "iPhone", "Android", "300", "500", "中文攻略.zip", "Delete file", "The old mill",
                    "Shut on Mondays", "Used at", "Delete this page", "Try again", "Plan this trip")),
            ("zh", ("传攻略文件", "把文件拖到这里，或点这里选文件", "加一个链接", "粘贴文字",
                    "用苹果或安卓手机传截图", "以上手机步骤尚未在苹果、安卓真机核过。", "iPhone", "安卓",
                    "300", "500", "中文攻略.zip", "删除文件", "The old mill", "Shut on Mondays", "用在了",
                    "删除这一页", "重试", "去排行程")),
        ):
            response = nora.browser.get("/trips/sea/guides", headers={"Accept-Language": lang})
            assert response.status_code == 200, response.text[:200]
            text = response.text
            missing = [word for word in words if word not in text]
            assert not missing, (lang, missing)
            assert 'data-guide-app' in text and 'type="file"' in text and "multiple" in text
            assert ".pdf" in text and ".docx" in text and ".zip" in text and ".heic" in text
            assert "data-guide-drop" in text and "data-guide-link" in text and "data-guide-text" in text
            assert 'name="url"' in text and 'name="text"' in text
            assert 'href="/trips/sea"' in text and 'href="/trips/sea#plan"' in text
            assert "data-guide-file-delete" in text and "data-guide-page-delete" in text
            assert "data-guide-page-retry" in text and "data-guide-edit" in text
            assert '<img class="guide-thumb" src="/api/v1/guides/pages/' in text
            assert "2030-06-01" in text and "Visit The old mill" in text
            assert "data-guide-limits" in text
        omar = Traveler(client, "omar")
        omar.make("hills")
        assert omar.browser.get("/trips/sea/guides").status_code == 404
        assert omar.browser.post("/trips/sea/plan/start", headers={"Origin": ORIGIN}).status_code == 404


# --- escaping, stylesheet and CSP --------------------------------------------------------------------------------------


def test_malicious_file_page_find_and_source_are_escaped_and_scripts_are_hashed(boot, planning, chart):  # noqa: F811
    with boot() as client:
        nora = Traveler(client, "nora")
        nora.make("sea")
        guide = client.app.state.guides
        ledger = client.app.state.trip_workspace.require_trip(nora.user_id, "sea").ledger_key
        file = guide.store.open_file(ledger, BAD_NAME, 3, guide.limits, [ledger])
        made = guide.store.add_page(file, guide.limits, [ledger], n=1, name="<img src=x onerror=alert(1)>",
                                    unit="text", text=BAD_TEXT)
        assert made is not None
        guide.store.end_page(made, text=BAD_TEXT, finds=[{"name": BAD_NAME, "city": '" onclick="alert(1)',
                                                          "kind": "tip", "text": BAD_TEXT}])
        guide.store.end_file(file)
        response = nora.browser.get("/trips/sea/guides", headers=HTML)
        assert response.status_code == 200
        text = response.text
        assert "<script>alert(1)</script>" not in text
        assert '" onclick="alert(1)' not in text
        assert "<img src=x onerror=alert(1)>" not in text
        assert "&lt;script&gt;alert(1)&lt;/script&gt;" in text
        assert "&quot; onclick=&quot;alert(1)" in text
        assert "&lt;img src=x onerror=alert(1)&gt;" in text
        csp = response.headers["content-security-policy"]
        scripts = scripts_in(text)
        assert scripts
        for _, body in scripts:
            digest = base64.b64encode(hashlib.sha256(body.encode("utf-8")).digest()).decode("ascii")
            assert f"'sha256-{digest}'" in csp
        assert pages.layout.stylesheet()

        # The source line of a stop goes through html.escape in both languages, with and without the guides link.
        detail = {"trip_id": "sea", "title": "Sea", "version": 1, "items": [], "usages": [], "pending_checks": [],
                  "canvases": [], "plan": plan_of("sea", "Sea")}
        detail["plan"]["days"][0]["plans"][0]["tracks"][0]["blocks"][0]["source"] = BAD_NAME
        for lang, prefix in (("en", "Source: "), ("zh", "出处：")):
            view = pages.Frame(lang=lang, user_name="Nora", can_sign_in=True, apps=True)
            rendered = pages.render_trip(view, detail, guides_count=1)
            assert prefix in rendered
            assert "<script>alert(1)</script>" not in rendered
            assert '" onclick="alert(1)' not in rendered
            assert "&lt;script&gt;alert(1)&lt;/script&gt;" in rendered
            assert 'href="/trips/sea/guides"' in rendered
            off = pages.render_trip(view, detail, guides_count=None)
            assert prefix in off and "See the guide" not in off and "看这张攻略" not in off
            detail["plan"]["days"][0]["plans"][0]["tracks"][0]["blocks"][0]["source"] = ""
            plain = pages.render_trip(view, detail, guides_count=1)
            assert prefix not in plain and "See the guide" not in plain and "看这张攻略" not in plain
            detail["plan"]["days"][0]["plans"][0]["tracks"][0]["blocks"][0]["source"] = BAD_NAME
        # A plan page with the planning script also gets a matching hash.
        trip_page = nora.browser.get("/trips/sea", headers=HTML)
        planning_scripts = scripts_in(trip_page.text)
        assert planning_scripts
        trip_csp = trip_page.headers["content-security-policy"]
        for _, body in planning_scripts:
            digest = base64.b64encode(hashlib.sha256(body.encode("utf-8")).digest()).decode("ascii")
            assert f"'sha256-{digest}'" in trip_csp


# --- front-end JavaScript under Node ----------------------------------------------------------------------------------


def test_frontend_tus_metadata_matches_server_parser_and_inline_scripts_parse(boot, gemini, tmp_path):  # noqa: F811
    node = shutil.which("node") or ("/root/.local/bin/node" if Path("/root/.local/bin/node").is_file() else None)
    if not node:
        pytest.skip("node is not installed")
    with boot() as client:
        nora = Traveler(client, "nora")
        nora.make("sea")
        guides_page = page(nora, "/trips/sea/guides", "en")
        trip_page = page(nora, "/trips/sea", "en")
    scripts = scripts_in(guides_page)
    utf8 = next(body for _, body in scripts if "twUtf8Base64" in body)
    name = "中文 攻略 (1).PNG"
    code = utf8 + "\nprocess.stdout.write(twUtf8Base64(" + json.dumps(name) + "));\n"
    result = subprocess.run([node, "-e", code], capture_output=True, text=True, check=True)
    encoded = result.stdout
    assert encoded == base64.b64encode(name.encode("utf-8")).decode("ascii")
    assert _metadata("filename " + encoded) == {"filename": name}
    every = [body for _, body in scripts_in(guides_page) + scripts_in(trip_page)]
    assert len(every) >= 3
    for number, body in enumerate(every):
        path = tmp_path / f"inline-{number}.js"
        path.write_text(body, encoding="utf-8")
        checked = subprocess.run([node, "--check", str(path)], capture_output=True, text=True)
        assert checked.returncode == 0, (number, checked.stderr)
