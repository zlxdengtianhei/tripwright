"""The 12-29 11:05 phone-test fixes: dates on phones, honest planning load, short map links, combined free uses,
version switching, soft-deleted trips, the signed-in home, inline guides, example route views and login/account clarity."""
from __future__ import annotations

import re
from urllib.parse import unquote

import pytest
from plan_fakes import chart, planning  # noqa: F401
from test_guides import until
from test_erasure import press as press_page
from test_planner import Traveler, adopt, ended, left, one_change, press, ready, stops, trip, boot  # noqa: F401

from tripwright.platform import pages
from tripwright.platform.pages import layout
from tripwright.platform.pages import trips as trip_pages
from tripwright.platform.pages.example import example_trip
from tripwright.platform.planner.places import clean_area, clean_place_name

HTML = {"Accept-Language": "en"}
ZH = {"Accept-Language": "zh"}


def page(who: Traveler, address: str, lang: str = "en") -> str:
    answer = who.browser.get(address, headers={"Accept-Language": lang})
    assert answer.status_code == 200, (address, answer.status_code, answer.text[:300])
    return answer.text


def detail_with(plan: dict, *, version: int = 1) -> dict:
    return {"trip_id": "sea", "title": plan["title"], "version": version, "plan": plan,
            "items": [], "usages": [], "pending_checks": [], "canvases": []}


# --- block 3: date inputs on phones -----------------------------------------------------------------------------------


def test_date_fields_and_narrow_form_pairs_cannot_overflow_a_phone_card():
    css = layout.stylesheet()
    assert 'input[type="date"]' in css
    date_rule = next(rule for rule in css.split("}") if 'input[type="date"]' in rule)
    for wanted in ("max-width:100%", "min-width:0", "box-sizing:border-box", "-webkit-appearance:none", "appearance:none", "display:block"):
        assert wanted in date_rule, (wanted, date_rule)
    assert "@media(max-width:600px)" in css and ".fields .pair{grid-template-columns:minmax(0,1fr)}" in css


# --- block 7: honest planning load and only finished days -------------------------------------------------------------


def test_planning_page_while_working_shows_four_steps_progress_elapsed_stop_and_no_empty_days():
    view = pages.Frame(lang="en", user_name="Nora", can_sign_in=True, apps=True)
    plan = {"title": "Sea", "start": "2030-05-01", "end": "2030-05-03", "areas": ["Example Bay"], "places": [], "people": [],
            "days": [{"date": day, "title": day, "area": "Example Bay", "plans": [{"tracks": [{"subject": [], "blocks": []}]}]}
                     for day in ("2030-05-01", "2030-05-02", "2030-05-03")]}
    status = {"state": "working", "step": "places", "started": "2030-05-01T10:00:00+00:00", "detail": None}
    body = pages.render_trip(view, detail_with(plan), planning=status, allowance={"total_left": 4, "total": 5, "unlimited": False})
    assert 'data-plan-section' in body and 'data-plan-progress' in body and 'data-plan-elapsed' in body
    assert body.count('data-plan-step="') == 4
    assert 'aria-current="step"' in body and 'data-plan-stop' in body
    assert 'class="day-block"' not in body and "Nothing planned yet." not in body and 'id="2030-05-02"' not in body
    assert "<h2>Day by day</h2>" not in body  # no orphaned heading while no day has finished


def test_only_days_with_arrangements_are_rendered_until_the_trip_is_planned():
    view = pages.Frame(lang="en", user_name="Nora", can_sign_in=True, apps=True)
    filled = {"title": "Sea", "start": "2030-05-01", "end": "2030-05-03", "areas": ["Example Bay"], "places": [], "people": [],
              "days": [{"date": "2030-05-01", "title": "Day 1", "area": "Example Bay", "plans": [{"tracks": [{"subject": [], "blocks": [
                  {"id": "b1", "start": "10:00", "end": "11:00", "kind": "visit", "text": "Walk"}]}]}]},
                       {"date": "2030-05-02", "title": "2030-05-02", "area": "Example Bay", "plans": [{"tracks": [{"subject": [], "blocks": []}]}]}]}
    body = pages.render_trip(view, detail_with(filled), planning={"state": "idle"}, allowance={"total_left": 5, "total": 5, "unlimited": False})
    assert 'id="2030-05-01"' in body and 'id="2030-05-02"' not in body and "Nothing planned yet." not in body


# --- block 8: maps never search a long sentence -----------------------------------------------------------------------


def test_ski_long_sentence_becomes_a_short_place_or_no_link_at_all():
    plan = {"title": "Alps", "areas": ["滑雪、攀岩、徒步"], "places": []}
    day = {"area": "滑雪、攀岩、徒步"}
    sentence = "在哈尔施塔特滑雪、攀岩、徒步挑战并沐浴湖景"
    maps = trip_pages._in_maps(plan, day, {"kind": "visit", "text": sentence})
    assert maps and len(maps) == 1
    url = unquote(maps[0][1])
    assert "哈尔施塔特" in url
    for bad in ("滑雪", "攀岩", "徒步", "挑战", "沐浴"):
        assert bad not in url
    assert trip_pages._in_maps(plan, day, {"kind": "visit", "text": "滑雪、攀岩、徒步"}) == ()
    assert clean_place_name(sentence) == "哈尔施塔特" and clean_place_name("滑雪、攀岩、徒步") == ""
    assert clean_area("滑雪、攀岩、徒步") == "" and clean_area("维也纳、滑雪") == "维也纳"
    known = {"title": "X", "places": [{"id": "p1", "name": "Wien Hauptbahnhof", "coords": [48.1851, 16.3765]}]}
    linked = trip_pages._in_maps(known, day, {"kind": "visit", "text": "Train", "place": "p1"})
    assert "48.1851" in unquote(linked[0][1]) and "16.3765" in unquote(linked[0][1])
    # The planner is also told to keep place short and put the activity in text.
    from tripwright.platform.planner import asking
    assert "Never put a sentence" in asking.PLAN and "short local name" in asking.PLAN


# --- block 4: combined 5 free uses and plain wording ------------------------------------------------------------------


def test_creating_and_changing_share_five_uses_and_the_page_says_so(boot, planning, chart, one_change):  # noqa: F811
    with boot() as client:
        nora = ready(Traveler(client, "nora"))
        assert left(nora)["total_left"] == 5 and left(nora)["plans_left"] == 5 and left(nora)["changes_left"] == 5
        assert adopt(nora).status_code == 200
        assert left(nora)["used_changes"] == 1 and left(nora)["total_left"] == 4
        press(nora)
        assert ended(nora)["state"] == "done"
        got = left(nora)
        assert (got["used_plans"], got["used_changes"], got["total_left"], got["total"]) == (1, 1, 3, 5)
        for lang, words in (
            ("en", ("3 of 5 free uses left (creating and changing combined)",)),
            ("zh", ("免费次数还剩 3 / 5 次（建立与修改合计）",)),
        ):
            text = page(nora, "/trips/sea", lang)
            assert all(word in text for word in words), (lang, words)
        en, zh = page(nora, "/account", "en"), page(nora, "/account", "zh")
        assert "3 of 5 free uses left (creating and changing combined)" in en
        assert "免费次数还剩 3 / 5 次（建立与修改合计）" in zh


def test_unlimited_account_says_owner_and_test_accounts_on_every_page(boot, planning, chart, monkeypatch):  # noqa: F811
    monkeypatch.setenv("TRIPWRIGHT_UNLIMITED_ACCOUNTS", "dev_local:local:nora")
    with boot() as client:
        nora = ready(Traveler(client, "nora"))
        assert "No limit on this account (owner and test accounts)" in page(nora, "/account", "en")
        assert "本账号不限次数（本人与测试账号）" in page(nora, "/account", "zh")
        assert "no limit on this account: owner and test accounts" in page(nora, "/", "en")
        assert "本账号不限次数（本人与测试账号）" in page(nora, "/trips/sea", "zh")


# --- blocks 2, 5, 11: signed-in home, quick defaults and inline guides ------------------------------------------------


def test_signed_in_home_has_home_title_trip_status_example_card_and_new_trip_defaults(boot, planning, chart):  # noqa: F811
    with boot() as client:
        nora = Traveler(client, "nora")
        home_en, home_zh = page(nora, "/", "en"), page(nora, "/", "zh")
        assert "<h1>Home</h1>" in home_en and "<h1>主页</h1>" in home_zh
        assert re.search(r'<a href="/"[^>]*>Home</a>', home_en) and re.search(r'<a href="/"[^>]*>主页</a>', home_zh)
        assert "No trips yet" in home_en and "Create one below" in home_en  # zero trips is not a bare page
        assert 'id="new-trip"' in home_en and 'data-create-trip-form="1"' in home_en
        assert 'name="areas" value="" placeholder="Prague, Berlin" required' in home_en
        assert re.search(r'<input type="date" name="start"[^>]*required', home_en)
        assert re.search(r'<input type="date" name="end"[^>]*required', home_en)
        for marker in ('data-quick-days="3"', 'data-quick-days="5"', 'data-quick-days="7"', 'data-chip-group="travelers"',
                       'data-chip-group="pace"', 'name="guide_text"', 'name="guide_link"', 'name="guide_file"'):
            assert marker in home_en, marker
        assert 'class="route-map mini"' in home_en and 'href="/example"' in home_en
        assert 'id="recently-deleted"' in home_en and "Recently deleted trips" in home_en
        made = nora.make("sea")
        home = page(nora, "/", "en")
        assert "Sea" in home and '/trips/sea/delete' in home


def test_new_trip_form_writes_inline_text_and_file_guides_and_plans_with_them(boot, planning, chart):  # noqa: F811
    with boot() as client:
        nora = Traveler(client, "nora")
        created = nora.browser.post("/trips/new", data={
            "areas": "Example Bay", "start": "2030-05-01", "end": "2030-05-02", "travelers": "2", "pace": "relaxed",
            "requirements": "Something by the water", "guide_text": "* The old mill / Example Bay / sight\nShut on Mondays",
            "plan": "true",
        }, files={"guide_file": ("extra.txt", b"* Pier one / Example Bay / sight\nOpen late", "text/plain")},
            headers={**HTML, "Origin": "http://127.0.0.1:18791"}, follow_redirects=False)
        assert created.status_code == 303, created.text
        tid = created.headers["location"].split("/")[2].split("?")[0]
        assert tid.startswith("example-bay-2-days")
        # The text and the chosen file both went into the trip's guides library.
        listed = until(lambda: (data := nora.browser.get(f"/api/v1/trips/{tid}/guides").json()) and len(data.get("files") or []) >= 2 and data)  # noqa: E501
        def both_done():
            files = [f for f in nora.browser.get(f"/api/v1/trips/{tid}/guides").json()["files"] if f["state"] == "done"]
            return files if len(files) >= 2 else None
        files = until(both_done)
        names = {f["name"] for f in files}
        assert "extra.txt" in names and any("The old mill" in name for name in names)
        detail = nora.browser.get(f"/api/v1/trips/{tid}").json()
        assert "Something by the water" in [item["text"] for item in detail["items"]]
        assert any("2 人" in item["text"] or "2 people" in item["text"] for item in detail["items"])
        assert any("轻松" in item["text"] or "relaxed" in item["text"] for item in detail["items"])
        # Because planning was checked, it started and waited for the guides before using them.
        status = until(lambda: (s := nora.browser.get(f"/api/v1/trips/{tid}/plan").json())["state"] not in ("waiting", "working") and s)
        assert status["state"] == "done"
        assert "The old mill" in str(nora.browser.get(f"/api/v1/trips/{tid}").json()["plan"])


# --- block 6: example and trip pages have map, three views and real coordinates ---------------------------------------


def test_example_has_real_vienna_coordinates_inline_map_and_three_views():
    example = example_trip("en")
    places = {place["id"]: place for place in example["plan"]["places"]}
    assert places["hbf"]["coords"] == [48.1851, 16.3765]
    assert places["square"]["coords"] == [48.2085, 16.3731] and places["market"]["coords"] == [48.1987, 16.3637]
    for lang in ("zh", "en"):
        body = pages.render_example(pages.Frame(lang=lang, can_sign_in=True, apps=True))
        assert 'data-trip-views' in body and 'data-view-tab="day"' in body and 'data-view-tab="table"' in body and 'data-view-tab="route"' in body
        assert 'data-view-panel="day"' in body and 'data-view-panel="table"' in body and 'data-view-panel="route"' in body
        assert 'class="route-map' in body and 'data-pin="' in body and 'data-route-map' in body and 'trip-table' in body
        assert "https://www.google.com/maps/search/" in body and "https://www.google.com/maps/search/?" in body


def test_a_signed_in_trip_with_coordinates_gets_the_same_map_and_views(boot, planning, chart):  # noqa: F811
    with boot() as client:
        nora = Traveler(client, "nora")
        detail = nora.make("sea", areas=["Vienna"])
        plan = detail["plan"]
        plan["places"] = [{"id": "pl1", "name": "Stephansplatz", "name_local": "Stephansplatz", "area": "Vienna",
                           "coords": [48.2085, 16.3731]}]
        for day in plan["days"]:
            day["title"] = "Day"
            day["area"] = "Vienna"
            day["plans"][0]["tracks"][0]["blocks"] = []
        plan["days"][0]["plans"][0]["tracks"][0]["blocks"] = [
            {"id": "b1", "start": "10:00", "end": "11:00", "kind": "visit", "text": "Meet at the square", "place": "pl1"}]
        nora.save(nora.call("turn", {"text": "To Vienna"}), plan)
        text = page(nora, "/trips/sea", "en")
        assert 'data-trip-views' in text and 'class="route-map"' in text and 'data-pin="b1"' in text
        assert 'data-view-panel="table"' in text and 'data-view-panel="route"' in text
        assert unquote(text).find("48.2085") >= 0


# --- block 9: soft delete, restore, purge and updating tags -----------------------------------------------------------


def test_deleted_trip_is_restorable_and_purge_is_forever(boot, planning, chart):  # noqa: F811
    with boot() as client:
        nora = Traveler(client, "nora")
        nora.make("sea", requirements=["Something by the water"])
        nora.make("hills")
        before = nora.browser.get("/api/v1/trips/sea").json()
        done = press_page(nora.browser, "/trips/sea/delete")
        assert done.status_code == 200 and "Recently deleted trips" in done.text and "Sea" in done.text
        assert set(nora.trips()) == {"hills"}
        assert nora.browser.get("/trips/sea").status_code == 404
        restored = nora.browser.post("/trips/sea/restore", follow_redirects=True)
        assert restored.status_code == 200 and "restored" in restored.text
        assert set(nora.trips()) == {"sea", "hills"}
        assert nora.browser.get("/api/v1/trips/sea").json()["plan"] == before["plan"]
        press_page(nora.browser, "/trips/sea/delete")
        purged = nora.browser.post("/trips/sea/purge", follow_redirects=True)
        assert purged.status_code == 200 and "deleted for good" in purged.text
        assert set(nora.trips()) == {"hills"}
        assert nora.browser.get("/trips/sea").status_code == 404
        home = page(nora, "/", "en")
        assert "Recently deleted trips (0)" in home and "Sea" not in home


def test_trip_page_and_home_mark_planning_and_waiting_changes_as_updating(boot, planning, chart, one_change):  # noqa: F811
    with boot() as client:
        nora = ready(Traveler(client, "nora"))
        # A draft waiting for a decision marks the trip as updating.
        drafted = nora.browser.post("/api/v1/trips/sea/changes", json={"sentence": "Add a swim"})
        assert drafted.status_code == 200
        assert "Updating" in page(nora, "/", "en")
        assert "更新中" in page(nora, "/", "zh")
        assert "Updating" in page(nora, "/trips/sea", "en")
        # A plan under way marks both home and trip as planning now.
        nora.browser.post("/api/v1/trips/sea/changes", json={"decision": "discard", "draft": drafted.json()["draft"]["id"]})
        planning.holding = True
        assert press(nora).status_code == 202
        until(lambda: planning.held)
        assert "Planning now" in page(nora, "/", "en")
        assert "Planning now" in page(nora, "/trips/sea", "en")
        planning.holding = False


# --- block 10: version switching list, old and newer, nothing lost ----------------------------------------------------


def test_version_list_switches_to_old_and_newer_versions_without_losing_any(boot, planning, chart, one_change):  # noqa: F811
    with boot() as client:
        nora = ready(Traveler(client, "nora"))
        assert adopt(nora).status_code == 200
        v2 = nora.browser.get("/api/v1/trips/sea").json()["version"]
        assert adopt(nora).status_code == 200
        v3 = nora.browser.get("/api/v1/trips/sea").json()["version"]
        assert v3 == v2 + 1
        listed = nora.browser.get("/api/v1/trips/sea/versions").json()["versions"]
        assert [v["number"] for v in listed][:1] == [v3] and listed[0]["current"] is True
        assert any(v["number"] == 2 and not v["current"] for v in listed)
        text = page(nora, "/trips/sea", "en")
        assert 'id="versions"' in text and 'data-version="2"' in text and 'action="/trips/sea/switch"' in text
        switched = nora.browser.post("/trips/sea/switch", data={"version": "2"}, follow_redirects=False)
        assert switched.status_code == 303 and switched.headers["location"] == "/trips/sea#versions"
        back = nora.browser.get("/api/v1/trips/sea").json()
        assert back["version"] == v3 + 1
        old_plan = next(v for v in nora.browser.get("/api/v1/trips/sea/versions").json()["versions"] if v["number"] == 2)
        assert old_plan["current"] is False
        # Switching forward to the newer version works too and every version remains listed.
        newer = nora.browser.post("/trips/sea/switch", data={"version": str(v3)}, follow_redirects=False)
        assert newer.status_code == 303
        assert nora.browser.get("/api/v1/trips/sea").json()["version"] == v3 + 2
        numbers = {v["number"] for v in nora.browser.get("/api/v1/trips/sea/versions").json()["versions"]}
        assert {v2, v3, v3 + 1, v3 + 2} <= numbers
        # The existing API decision path accepts switch too, and creates yet another version without removing any.
        api_switch = nora.browser.post("/api/v1/trips/sea/changes", json={"decision": "switch", "version": 2})
        assert api_switch.status_code == 200 and api_switch.json()["trip"]["version"] == v3 + 3


# --- block 1: login first screen and account channel names -----------------------------------------------------------


def test_login_offers_google_github_and_email_code_and_account_names_bound_channels(boot, planning, chart):  # noqa: F811
    with boot() as client:
        login = pages.render_login(pages.Frame(lang="en", can_sign_in=True, apps=True),
                                   providers=[("google", "Google"), ("github", "GitHub")], next_path="/", by_email=True)
        assert "login-compact" in login and "Continue with Google" in login and "Continue with GitHub" in login
        assert "Sign in by email" in login and "Email me a code" in login
        account = page(Traveler(client, "omar"), "/account", "en")
        assert "Signed-in methods" in account and "<li>Test account on this computer</li>" in account
        zh = page(Traveler(client, "lea"), "/account", "zh")
        assert "已绑定的登录方式" in zh and "<li>本机试用账号</li>" in zh
        adding = pages.render_account(pages.Frame(lang="en", user_name="Omar", apps=True), ways=["dev_local"],
                                      more_sign_ins=[("github", "GitHub")], add_email=True, connected_apps="")
        assert "Add another way to sign in" in adding and "Add GitHub" in adding and "Add an email address" in adding


# --- 11:05 polish: clustered map pins, labels, first-screen map, phone tabs, clean copy ---------------------------------


def test_map_clusters_same_place_labels_places_and_keeps_grid_and_direction():
    body = pages.render_example(pages.Frame(lang="en", can_sign_in=True, apps=True))
    pins = re.findall(r'data-pin="([^"]+)" data-numbers="([^"]+)"', body)
    assert pins and pins[0] == ("a1 c3", "1,9")
    assert len({numbers for _, numbers in pins}) == 3  # three distinct places, not four overlapping circles
    assert 'data-numbers="1,9"' in body and ">1,9</text>" in body
    assert 'class="map-zoom"' not in body and 'class="map-grid"' in body and 'class="map-line"' in body and 'class="map-arrow"' in body
    for label in ("Vienna Central Station", "Stephansplatz", "Naschmarkt"):
        assert f'class="map-label"' in body and label in body
    zh = pages.render_example(pages.Frame(lang="zh", can_sign_in=True, apps=True))
    for label in ("维也纳中央车站", "圣斯蒂芬广场", "纳旭市场"):
        assert label in zh
    assert zh.count('class="map-label"') >= 3
    # Every pin gets an explicit text-anchor so edge labels are clipped only on the page side, never cut by the map.
    assert 'text-anchor="end"' in body and 'text-anchor="start"' in body


def test_default_day_view_has_the_interactive_map_in_the_right_column_and_pins_scroll_to_stops():
    body = pages.render_example(pages.Frame(lang="en", can_sign_in=True, apps=True))
    assert 'class="split with-map"' in body
    assert body.index('class="trip-map-panel"') < body.index('class="split-main"')
    panel = body[body.index('class="trip-map-panel"'):body.index('class="split-main"')]
    assert 'data-route-map' in panel and 'data-map-panel' in panel and 'class="route-map"' in panel
    assert 'data-pin="a1 c3"' in panel
    assert 'data-view-panel="day"' in body and 'data-view-panel="route"' in body and 'data-view-panel="table"' in body
    assert 'scrollIntoView' in body and 'data-stop-key="a1"' in body and 'data-stop-key="c3"' in body
    css = layout.stylesheet()
    assert '.split.with-map{grid-template-areas:"main map" "main aside"' in css
    assert '.split.with-map{grid-template-areas:"map" "main" "aside"}' in css
    assert '.triplist .tag{display:inline-flex;align-items:center;width:fit-content;margin-left:0}' in css
    assert '.route-stops .what small{display:block;margin-top:var(--step-1)' in css


def test_phone_view_tabs_are_short_and_stay_on_one_line():
    for lang, words in (("zh", ("按天", "一张表", "按路线")), ("en", ("By day", "Table", "Route"))):
        body = pages.render_example(pages.Frame(lang=lang, can_sign_in=True, apps=True))
        tabs = re.findall(r'<button[^>]*class="view-tab"[^>]*>([^<]+)</button>', body)
        assert tabs == list(words), (lang, tabs)
        assert "（默认）" not in body and "(default)" not in body
    css = layout.stylesheet()
    assert ".view-tabs{display:flex;flex-wrap:nowrap" in css
    assert "white-space:nowrap;min-width:0;cursor:pointer" in css
    assert ".view-tabs{gap:var(--step-1)}" in css and ".view-tab{flex:1 1 0;padding:0 var(--step-2)}" in css


def test_empty_plan_copy_points_to_the_plan_panel_only_when_planning_is_on_and_home_says_no_trips_once():
    view = pages.Frame(lang="en", user_name="Nora", can_sign_in=True, apps=True)
    plan = {"title": "Sea", "start": "2030-05-01", "end": "2030-05-02", "areas": [], "places": [], "people": [], "days": []}
    manual = pages.render_trip(view, detail_with(plan), planning=None, allowance=None)
    assert "Add a stop below yourself" in manual and "Plan this trip" not in manual and "排行程" not in manual
    with_plan = pages.render_trip(view, detail_with(plan), planning={"state": "idle"}, allowance={"total_left": 5, "total": 5, "unlimited": False})
    assert "Use the “Plan this trip” panel above" in with_plan
    zh_view = pages.Frame(lang="zh", user_name="Nora", can_sign_in=True, apps=True)
    assert "排行程”面板" in pages.render_trip(zh_view, detail_with(plan), planning={"state": "idle"}, allowance={"total_left": 5, "total": 5, "unlimited": False})
    home_en = pages.render_dashboard(view, [])
    home_zh = pages.render_dashboard(zh_view, [])
    assert "<p>No trips yet</p>" not in home_en and home_en.count("No trips yet") == 1
    assert "<p>还没有行程</p>" not in home_zh and home_zh.count("还没有行程") == 1
