"""Every server-rendered page speaks the visitor's language, and one switch holds on all of them."""
from __future__ import annotations

import json
import re
import sqlite3

import pytest
from starlette.testclient import TestClient

from tripwright.platform import pages
from tripwright.platform.cloud_server import build_staging_app_from_env
from tripwright.platform.hosting import create_cloud_app
from tripwright.platform.pages.text import TEXT

BROWSERS = [("zh-CN,zh;q=0.9,en;q=0.8", "zh"), ("en-US,en;q=0.9", "en"), ("sv-SE,sv;q=0.9", "en")]
ORIGIN = "http://127.0.0.1:18790"
HAN = re.compile("[\u3400-\u9fff]")
HTML = {"Accept": "text/html"}


def speaks(response, lang: str) -> None:
    """The page says it is in ``lang``, reads that way, and tells caches what it depends on."""
    text = response.text
    assert f'<html lang="{"zh-CN" if lang == "zh" else "en"}"' in text
    vary = {name.strip().lower() for name in response.headers["vary"].split(",")}
    assert {"accept-language", "cookie"} <= vary
    title = re.search("<title>(.*?)</title>", text, re.S).group(1)
    main = re.search("<main.*</main>", text, re.S).group(0)
    shown = re.sub("<script.*?</script>|<[^>]+>", " ", main, flags=re.S)
    assert bool(HAN.search(shown)) == (lang == "zh"), shown[:400]
    if not response.url.path.startswith("/trips/"):  # titled with the traveler's own words
        assert bool(HAN.search(title)) == (lang == "zh"), title


@pytest.fixture
def app(tmp_path, monkeypatch):
    for name in ("TRIPWRIGHT_WORKSPACE_TRIP_DIR", "TRIPWRIGHT_SITE_PASSCODE_FILE", "TRIPWRIGHT_SITE_PASSCODE"):
        monkeypatch.delenv(name, raising=False)
    for name, value in {
        "HOST": "127.0.0.1", "PORT": "18790", "PUBLIC_ORIGIN": ORIGIN, "DATA_DIR": str(tmp_path),
        "UNIFIED_WORKSPACE": "1", "ENABLE_LOCAL_TEST_AUTH": "1",
    }.items():
        monkeypatch.setenv(f"TRIPWRIGHT_{name}", value)
    return build_staging_app_from_env()


def sign_in(client: TestClient) -> None:
    start = client.post("/auth/oauth/dev_local/start", data={"account_id": "lina", "display_name": "Lina", "next": "/"},
                        follow_redirects=False)
    assert client.get(start.headers["location"], follow_redirects=False).status_code == 303


@pytest.mark.parametrize("accept,lang", BROWSERS)
def test_every_page_follows_the_browser_and_one_switch_holds(app, accept, lang):
    visitor_pages = {"/": 200, "/example": 200, "/privacy": 200, "/auth/login": 200, "/no-such-page": 404}
    with TestClient(app, base_url=ORIGIN, headers={**HTML, "Origin": ORIGIN, "Accept-Language": accept}) as client:
        for path, status in visitor_pages.items():
            response = client.get(path)
            assert response.status_code == status, path
            speaks(response, lang)

        sign_in(client)
        speaks(client.get("/"), lang)
        created = client.post("/trips/new", data={"title": "Vienna", "start": "2027-02-10", "end": "2027-02-12",
                                                  "requirements": "No early starts"})
        speaks(created, lang)
        trip = created.url.path
        speaks(client.get("/trips/unknown"), lang)
        views = re.findall(r'href="(/t/[^"]+)"', created.text)
        assert len(views) == 2
        for view in views:
            assert f'<html lang="{"zh-CN" if lang == "zh" else "en"}"' in client.get(view).text

        other = "en" if lang == "zh" else "zh"
        switch = re.search(rf'<a href="([^"]+)" hreflang="{"zh-CN" if other == "zh" else "en"}"', client.get(trip).text).group(1)
        assert client.get(switch).status_code == 200
        assert client.cookies["tw_lang"] == other
        for path in ("/", trip, "/connect", "/auth/login", "/no-such-page"):
            speaks(client.get(path), other)
        for view in views:
            assert f'<html lang="{"zh-CN" if other == "zh" else "en"}"' in client.get(view).text
        client.post("/auth/logout")
        speaks(client.get("/"), other)


@pytest.mark.parametrize("accept,lang", BROWSERS)
def test_site_passcode_page_keeps_the_choice(accept, lang):
    app = create_cloud_app(site_passcode="fictional-passcode-0000", landing_html={"zh": "x", "en": "x"})
    with TestClient(app, headers={**HTML, "Accept-Language": accept}) as client:
        speaks(client.get("/_gate/unlock"), lang)
        other = "en" if lang == "zh" else "zh"
        speaks(client.get(f"/_gate/unlock?lang={other}"), other)
        speaks(client.get("/_gate/unlock"), other)


def test_switch_never_links_to_another_host(app):
    with TestClient(app, base_url=ORIGIN, headers={**HTML, "Origin": ORIGIN}) as client:
        page = client.get("//evil.example/x").text
    assert not re.search(r'href="(//|https?://)evil', page)


def test_search_engines_may_list_only_the_pages_about_the_site(app):
    with TestClient(app, base_url=ORIGIN, headers={**HTML, "Origin": ORIGIN}) as client:
        for path in ("/", "/example", "/privacy"):
            assert "x-robots-tag" not in client.get(path).headers, path
        assert "noindex" in client.get("/auth/login").headers["x-robots-tag"]
        sign_in(client)
        trip = client.post("/trips/new", data={"title": "Vienna", "start": "2027-02-10", "end": "2027-02-12"})
        views = re.findall(r'href="(/t/[^"]+)"', trip.text)
        for path in ("/", "/example", "/connect", "/privacy", trip.url.path, *views, "/no-such-page"):
            assert "noindex" in client.get(path).headers["x-robots-tag"], path


def test_the_address_for_ai_apps_is_shown_after_signing_in(app):
    with TestClient(app, base_url=ORIGIN, headers={**HTML, "Origin": ORIGIN}) as client:
        for path in ("/", "/example", "/privacy", "/auth/login"):
            page = client.get(path).text
            assert "/mcp" not in page and 'href="/connect"' not in page, path
        asked = client.get("/connect", follow_redirects=False)
        assert (asked.status_code, asked.headers["location"]) == (303, "/auth/login?next=%2Fconnect")
        sign_in(client)
        assert ORIGIN + "/mcp" in client.get("/connect").text and 'href="/connect"' in client.get("/").text


def test_visits_sign_ins_and_site_use_are_counted(app, tmp_path):
    with TestClient(app, base_url=ORIGIN, headers={**HTML, "Origin": ORIGIN}) as client:
        client.get("/?ref=share")
        client.get("/example?ref=v2ex")  # a post may link straight to the example
        client.get("/example")
        sign_in(client)
        client.get("/")
        counted = sqlite3.connect(tmp_path / "usage.sqlite").execute("SELECT action, account, times FROM usage_days").fetchall()
        user = client.get("/api/v1/auth/me", headers={"Accept": "application/json"}).json()["user"]["user_id"]
    assert sorted(counted) == [("sign_in", user, 1), ("visit", "", 2), ("visit:share", "", 1), ("visit:v2ex", "", 1), ("web", user, 1)]


def test_programs_still_get_json_errors(app):
    with TestClient(app, base_url=ORIGIN, headers={"Accept": "application/json"}) as client:
        missing = client.get("/api/v1/none")
        assert missing.status_code == 404 and "<html" not in missing.text


@pytest.mark.parametrize("lang", ["zh", "en"])
def test_consent_page(lang):
    page = pages.render_consent(lang=lang, client_name="<Claude>", redirect_host="claude.ai", scopes=("trip:read", "trip:write", "new:scope"),
                                user_display="Lina", hidden_fields={"state": '"><script>'})
    assert "&lt;Claude&gt;" in page and "<Claude>" not in page and '"><script>' not in page
    assert "claude.ai" in page and "new:scope" in page
    assert page.count('name="action"') == 2 and 'value="approve"' in page and 'value="deny"' in page
    assert 'class="notice"' not in page
    for host in ("localhost:8123", "127.0.0.1", "::1", "[::1]:9000"):  # Any program on the device can ask from there.
        assert 'class="notice"' in pages.render_consent(lang=lang, client_name="CLI", redirect_host=host, scopes=("trip:read",),
                                                        user_display="Lina", hidden_fields={})
    shown = re.sub("<style.*?</style>|<[^>]+>", " ", page, flags=re.S)
    assert bool(HAN.search(shown)) == (lang == "zh")


def test_every_sentence_exists_in_both_languages():
    for key, (zh, en) in TEXT.items():
        assert zh.strip() and en.strip(), key
        assert not HAN.search(en), key
        assert set(re.findall(r"\{(\w+)\}", zh)) == set(re.findall(r"\{(\w+)\}", en)), key
        assert sorted(re.findall(r"</?\w+", zh)) == sorted(re.findall(r"</?\w+", en)), key


def test_change_a_trip_on_its_page(app):
    with TestClient(app, base_url=ORIGIN, headers={**HTML, "Origin": ORIGIN, "Accept-Language": "en"}) as client:
        sign_in(client)
        refused = client.post("/trips/new", data={"title": "Vienna & more", "start": "2027-02-12", "end": "2027-02-10"})
        assert refused.status_code == 400
        assert 'value="Vienna &amp; more"' in refused.text and 'role="alert"' in refused.text

        trip = client.post("/trips/new", data={"title": "A title long enough to fill the address of a page",
                                               "start": "2027-02-10", "end": "2027-02-11"}).url.path
        edit = f"{trip}/ai-edit"
        page = client.post(edit, data={"day_date": "2027-02-11", "block_start": "19:30", "add_block_text": "Go to a concert"}).text
        assert "Go to a concert" in page and "19:30" in page
        page = client.post(edit, data={"add_requirement": "Dinner needs vegetarian options"}).text
        assert "Dinner needs vegetarian options" in page and "Go to a concert" in page

        late = client.post(edit, data={"day_date": "2027-02-11", "block_start": "23:59", "add_block_text": "A very late walk"})
        assert late.status_code == 400 and 'value="A very late walk"' in late.text

        block = re.search(r'<select name="remove_block".*?<option value="([^"]+)"', page, re.S).group(1)
        page = client.post(edit, data={"remove_block": block}).text
        assert 'class="stops"' not in page and "Dinner needs vegetarian options" in page


@pytest.mark.parametrize("accept,lang", BROWSERS[:2])
def test_a_trip_holds_only_what_the_traveler_wrote(app, accept, lang):
    with TestClient(app, base_url=ORIGIN, headers={**HTML, "Origin": ORIGIN, "Accept-Language": accept}) as client:
        sign_in(client)
        trip = client.post("/trips/new", data={"title": "Vienna", "start": "2027-02-10", "end": "2027-02-11",
                                               "requirements": "No early starts\n\nOne free afternoon"}).url.path
        detail = client.get(f"/api/v1{trip}").json()
        plan = detail["plan"]
        assert [day["title"] for day in plan["days"]] == ["2027-02-10", "2027-02-11"]
        assert not [block for day in plan["days"] for option in day["plans"] for track in option["tracks"] for block in track["blocks"]]
        assert bool(HAN.search(json.dumps(plan, ensure_ascii=False))) == (lang == "zh")
        for want in ("No early starts", "One free afternoon"):
            assert want in client.get(trip).text


@pytest.mark.parametrize("accept,lang", BROWSERS[:2])
def test_an_edit_keeps_the_words_and_claims_no_ai(app, accept, lang):
    with TestClient(app, base_url=ORIGIN, headers={**HTML, "Origin": ORIGIN, "Accept-Language": accept}) as client:
        sign_in(client)
        trip = client.post("/trips/new", data={"title": "Vienna", "start": "2027-02-10", "end": "2027-02-11"}).url.path
        client.post(f"{trip}/ai-edit", data={"day_date": "2027-02-11", "block_start": "10:00", "add_block_text": "Climb, then ski page"})
        detail = client.get(f"/api/v1{trip}").json()
        blocks = [block for day in detail["plan"]["days"] for option in day["plans"] for track in option["tracks"] for block in track["blocks"]]
        assert [(block["start"], block["text"]) for block in blocks] == [("10:00", "Climb, then ski page")]
        assert not re.search(r"\bAI\b", json.dumps(detail["plan"], ensure_ascii=False))
        views = re.findall(r'href="(/t/[^"]+)"', client.get(trip).text)
        assert len(views) == 2  # No page was made up from a word in the sentence.
        for view in views:
            assert "AI 调整" not in client.get(view).text and "AI 建议" not in client.get(view).text
