"""The 12-29 11:05 phone-test fixes: dates on phones, honest planning load, short map links, combined free uses,
version switching, soft-deleted trips, the signed-in home, inline guides, example route views and login/account clarity."""
from __future__ import annotations

import re
import threading
from urllib.parse import unquote, urlsplit

import pytest
from plan_fakes import chart, planning, stop  # noqa: F401
from test_guides import until
from test_erasure import holding, press as press_page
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


def map_queries(who: Traveler, trip_id: str) -> dict[str, list[str]]:
    found = {}
    for suffix in ("", "/table", "/route"):
        body = page(who, f"/trips/{trip_id}{suffix}", "en")
        found[suffix] = [unquote(q) for q in re.findall(r'google\.com/maps/search/[^"]*?query=([^"]+)', body)]
    return found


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
    plan = {"title": "Alps", "areas": ["Alps"], "places": []}
    day = {"area": "Alps"}
    sentence = "在哈尔施塔特滑雪、攀岩、徒步挑战并沐浴湖景"
    assert trip_pages._in_maps(plan, day, {"kind": "visit", "text": sentence}) == ()
    assert trip_pages._in_maps(plan, day, {"kind": "visit", "text": "滑雪、攀岩、徒步"}) == ()
    assert clean_place_name(sentence) == "" and clean_place_name("滑雪、攀岩、徒步") == ""
    assert clean_area("滑雪、攀岩、徒步") == "" and clean_area("维也纳、滑雪") == "" and clean_area("维也纳") == "维也纳"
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
    assert places["wrenkh"]["coords"] == [48.2089, 16.3709]
    assert places["boulderbar"]["coords"] == [48.1840, 16.3826]
    assert places["musikverein"]["coords"] == [48.2006, 16.3728]
    assert places["khm"]["coords"] == [48.2038, 16.3618]
    for lang in ("zh", "en"):
        frame = pages.Frame(lang=lang, can_sign_in=True, apps=True)
        day, table, route = (pages.render_example(frame, view=view) for view in ("day", "table", "route"))
        for body, active in ((day, "day"), (table, "table"), (route, "route")):
            assert 'data-trip-views' in body and f'data-view-tab="{active}"' in body
            assert 'href="/example"' in body and 'href="/example/table"' in body and 'href="/example/route"' in body
            tabs = body[body.index('class="view-tabs"'):body.index('</nav>', body.index('class="view-tabs"'))]
            assert tabs.count('aria-current="page"') == 1
            assert f'data-view-panel="{active}"' in body
        assert 'class="compare trip-table"' not in day and 'data-view-panel="table"' not in day and 'data-view-panel="route"' not in day
        assert 'class="compare trip-table"' in table and 'class="route-map' in table and 'data-map-panel' in table
        assert 'data-route-map' in route and 'data-pin="' in route and route.count('class="route-map') == 1
        assert 'data-map-panel' not in route
        assert "https://www.google.com/maps/search/" in day and "https://www.google.com/maps/search/?" in table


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
        day, table, route = page(nora, "/trips/sea", "en"), page(nora, "/trips/sea/table", "en"), page(nora, "/trips/sea/route", "en")
        assert 'data-trip-views' in day and 'class="route-map"' in day and 'data-pin="b1"' in day
        assert 'href="/trips/sea/table"' in day and 'href="/trips/sea/route"' in day
        assert 'data-view-panel="day"' in day and 'data-view-panel="table"' not in day and 'data-view-panel="route"' not in day
        assert 'data-view-panel="table"' in table and 'class="compare trip-table"' in table and 'data-stop="b1"' in table and 'data-map-panel' in table
        assert 'data-view-panel="route"' in route and route.count('class="route-map') == 1 and 'data-map-panel' not in route
        assert unquote(day).find("48.2085") >= 0 and unquote(table).find("48.2085") >= 0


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


def test_map_clusters_same_place_labels_places_and_uses_real_basemap_tiles():
    body = pages.render_example(pages.Frame(lang="en", can_sign_in=True, apps=True))
    pins = re.findall(r'data-pin="([^"]+)" data-numbers="([^"]+)"', body)
    assert pins and pins[0] == ("a1 c3", "1·9")
    assert len({numbers for _, numbers in pins}) == 7  # seven distinct real Vienna places
    assert 'data-numbers="1·9"' in body and ">1·9</text>" in body
    assert 'class="map-zoom"' not in body and 'class="map-grid"' not in body
    assert 'class="map-tile"' in body and 'class="map-line"' in body and 'class="map-line-shadow"' in body and 'class="map-arrow"' in body
    assert "https://tile.openstreetmap.de/" in body and "cartocdn" not in body and "© CARTO" not in body
    assert "data-fallback" not in body and "data-carto" not in body
    assert '<meta name="referrer" content="strict-origin-when-cross-origin">' in body
    assert '<img class="map-tile"' not in body and "background-image:url('https://tile.openstreetmap.de/" in body
    assert "https://www.openstreetmap.org/copyright" in body and "© OpenStreetMap" in body
    for label in ("Vienna Central Station", "Stephansplatz", "Wrenkh", "Boulderbar Hauptbahnhof", "Musikverein",
                  "Kunsthistorisches Museum", "Naschmarkt"):
        assert 'class="map-label"' in body and label in body
    zh = pages.render_example(pages.Frame(lang="zh", can_sign_in=True, apps=True))
    for label in ("维也纳中央车站", "圣斯蒂芬广场", "Wrenkh 素食餐馆", "Boulderbar 抱石馆", "维也纳金色大厅",
                  "维也纳艺术史博物馆", "纳旭市场"):
        assert label in zh
    assert zh.count('class="map-label"') >= 7
    # Every pin gets an explicit text-anchor so edge labels are clipped only on the page side, never cut by the map.
    assert 'text-anchor="end"' in body and 'text-anchor="start"' in body


def test_home_example_excerpt_maps_only_thursdays_stops_with_real_tiles_and_credit():
    home = pages.render_home(pages.Frame(lang="en", can_sign_in=True, apps=True), one_sentence=True)
    pins = re.findall(r'data-pin="([^"]+)" data-numbers="([^"]+)"', home)
    assert sorted(pins) == [("b1", "4"), ("b3", "6")]  # Thursday 11 Feb shows only stops 4 and 6
    for other in ("a1", "a2", "a3", "c1", "c2", "c3"):
        assert f'data-pin="{other}' not in home
    assert 'class="map-tile"' in home and "https://tile.openstreetmap.de/" in home and "cartocdn" not in home
    assert "https://www.openstreetmap.org/copyright" in home and "© OpenStreetMap" in home and "© CARTO" not in home
    assert 'class="map-grid"' not in home

def test_default_day_view_has_the_interactive_map_in_the_right_column_and_pins_scroll_to_stops():
    frame = pages.Frame(lang="en", can_sign_in=True, apps=True)
    body = pages.render_example(frame)
    table = pages.render_example(frame, view="table")
    route = pages.render_example(frame, view="route")
    assert 'class="split with-map"' in body
    assert body.index('class="trip-map-panel"') < body.index('class="split-main"')
    panel = body[body.index('class="trip-map-panel"'):body.index('class="split-main"')]
    assert 'data-route-map' in panel and 'data-map-panel' in panel and 'class="route-map"' in panel
    assert 'data-pin="a1 c3"' in panel
    assert 'data-view-panel="day"' in body and 'data-view-panel="route"' not in body and 'data-view-panel="table"' not in body
    assert 'class="split with-map"' in table and 'data-map-panel' in table and 'data-stop="a1"' in table
    assert 'class="split with-map"' not in route and 'data-map-panel' not in route and route.count('class="route-map') == 1
    assert 'scrollIntoView' in body and 'data-stop-key="a1"' in body and 'data-stop-key="c3"' in body
    assert "[data-stop]" in body
    css = layout.stylesheet()
    # DOM keeps the phone order (map before list); desktop CSS v2 puts the list on the left 44% and the map on the right 56%.
    assert '.split.with-map{grid-template-areas:"map" "main" "aside"}' in css
    assert '.split.with-map{grid-template-columns:minmax(0,44fr) minmax(0,56fr);grid-template-areas:"main map" "aside map"' in css
    assert '.split.with-map{grid-template-columns:minmax(0,56fr) minmax(0,44fr)' not in css
    assert '.triplist .tag{display:inline-flex;align-items:center;width:fit-content;margin-left:0}' in css
    assert '.route-stops .what small{display:block;margin-top:var(--step-1)' in css
    assert 'box-shadow:inset' not in css and '.trip-table tr.active td:first-child{border-left:4px solid var(--accent)}' in css


def test_phone_view_tabs_are_short_and_stay_on_one_line():
    for lang, words in (("zh", ("按天", "一张表", "按路线")), ("en", ("By day", "One table", "Route"))):
        body = pages.render_example(pages.Frame(lang=lang, can_sign_in=True, apps=True))
        tabs = re.findall(r'<a[^>]*class="view-tab"[^>]*>([^<]+)</a>', body)
        assert tabs == list(words), (lang, tabs)
        assert 'href="/example/table"' in body and 'href="/example/route"' in body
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


# --- 12-29 review round 1: regressions for all nine blocking items ------------------------------------------------------


def test_1105_1_empty_plan_start_stop_sync_and_honest_note():
    from tripwright.platform.pages.planning import PLANNING_SCRIPT
    view = pages.Frame(lang="en", user_name="Nora", can_sign_in=True, apps=True)
    plan = {"title": "Sea", "start": "2030-05-01", "end": "2030-05-02", "areas": ["Example Bay"], "places": [], "people": [],
            "days": [{"date": "2030-05-01", "title": "2030-05-01", "area": "Example Bay",
                      "plans": [{"tracks": [{"subject": [], "blocks": []}]}]}]}
    allowance = {"total_left": 5, "total": 5, "unlimited": False}
    idle = pages.render_trip(view, detail_with(plan), planning={"state": "idle"}, allowance=allowance)
    working = pages.render_trip(view, detail_with(plan), planning={"state": "working", "step": "requests"}, allowance=allowance)
    stopped = pages.render_trip(view, detail_with(plan), planning={"state": "stopped"}, allowance=allowance)
    assert "The page reloads when the plan is ready; you can stop any time without changing the trip." in idle
    assert "Finished days appear" not in idle and "排好一天显示一天" not in idle
    assert re.search(r'<div class="plan-progress-box"[^>]*hidden', idle)
    assert "Planning now" not in idle and "Planning now" in working
    assert re.search(r'<div class="plan-progress-box"[^>]*hidden', stopped)
    assert "Planning now" not in stopped and "Nothing planned yet." not in working
    assert "progressBox.hidden=!nowOpen" in PLANNING_SCRIPT and "location.reload" in PLANNING_SCRIPT


def test_1105_2_map_filter_blocks_activity_sentences_but_keeps_real_landmarks(boot):
    plan = {"title": "Trip", "areas": ["Oslo"], "places": []}
    day = {"area": "Oslo"}
    for bad in ("Hiking", "Skiing", "Swim", "Swimming", "Ski down the slopes and enjoy the sunshine",
                "Hiking, kayaking and skiing", "Walk along the old town to the river", "从码头出发沿海岸线漫步欣赏落日"):
        assert trip_pages._in_maps(plan, day, {"kind": "visit", "text": bad}) == (), bad
    for garbage in ("Hiking, kayaking and skiing",
                    "在哈尔施塔特滑雪、攀岩、徒步挑战并沐浴湖景"):
        assert clean_place_name(garbage) == "", garbage
    for good in ("St. Stephen’s Cathedral", "Wien Hauptbahnhof", "Naschmarkt", "海港博物馆"):
        assert clean_place_name(good) == good
    landmark = trip_pages._in_maps(plan, day, {"kind": "visit", "text": "See the church", "place": "St. Stephen’s Cathedral"})
    assert landmark and "St. Stephen’s Cathedral" in unquote(landmark[0][1])
    museum = trip_pages._in_maps(plan, day, {"kind": "visit", "text": "Look around", "place": "海港博物馆"})
    assert museum and "海港博物馆" in unquote(museum[0][1])
    with boot() as client:
        nora = Traveler(client, "mapcase")
        saved = nora.make("shore", areas=["Oslo"])["plan"]
        saved["places"] = [{"id": "sp0", "name": "St. Stephen’s Cathedral", "name_local": "St. Stephen’s Cathedral", "area": "Oslo"},
                           {"id": "sp1", "name": "海港博物馆", "name_local": "海港博物馆", "area": "Oslo"}]
        samples = [("Ski down the slopes and enjoy the sunshine", None), ("Hiking, kayaking and skiing", None),
                   ("从码头出发沿海岸线漫步欣赏落日", None), ("See the church", "sp0"), ("Look around", "sp1")]
        saved["days"][0]["plans"][0]["tracks"][0]["blocks"] = [
            dict(id="k" + str(i), kind="visit", start=f"{10 + i}:00", end=f"{10 + i}:40", text=t,
                 **({"place": place} if place else {})) for i, (t, place) in enumerate(samples)]
        nora.save(nora.call("turn", {"text": "Explore"}), saved)
        body = page(nora, "/trips/shore", "en")
        urls = list(dict.fromkeys(unquote(q) for q in re.findall(r'google\.com/maps/search/[^"]*?query=([^"]+)', body)))
        assert not any("sunshine" in q or "Hiking" in q or "出发" in q for q in urls), urls
        assert urls == ["St. Stephen’s Cathedral", "海港博物馆"], urls


def test_1105_3_exhausted_copy_uses_combined_five_and_home_shows_zero(boot, planning, chart, one_change):  # noqa: F811
    with boot() as client:
        nora = ready(Traveler(client, "nora"))
        press(nora)
        assert ended(nora)["state"] == "done"
        for _ in range(4):
            assert adopt(nora).status_code == 200
        assert left(nora)["total_left"] == 0
        en, zh = page(nora, "/", "en"), page(nora, "/", "zh")
        assert "0 of 5 free uses left (creating and changing combined)" in en and 'name="plan"' not in en
        assert "免费次数还剩 0 / 5 次（建立与修改合计）" in zh and 'name="plan"' not in zh
        refused_en = nora.browser.post("/trips/sea/plan/start", headers={**HTML, "Origin": "http://127.0.0.1:18791"})
        refused_zh = nora.browser.post("/trips/sea/plan/start", headers={**ZH, "Origin": "http://127.0.0.1:18791"})
        assert refused_en.status_code == 409 and refused_zh.status_code == 409
        assert "All 5 free uses (creating and changing combined) have been used" in refused_en.text
        assert "5 次免费额度已用完（建立与修改合计）" in refused_zh.text
        for text in (refused_en.text, refused_zh.text):
            assert "免费帮你排的那一趟" not in text and "Your free plan has been used" not in text


def test_1105_4_no_undo_button_or_wording_on_pages_and_home(boot, planning, chart, one_change):  # noqa: F811
    with boot() as client:
        nora = ready(Traveler(client, "nora"))
        assert adopt(nora).status_code == 200
        for lang in ("zh", "en"):
            body = page(nora, "/trips/sea", lang)
            assert 'id="versions"' in body and 'name="decision" value="undo"' not in body
            assert "撤回" not in body and "Take this change back" not in body
            home = page(nora, "/", lang)
            assert "撤回" not in home and "take it back" not in home.lower()
        zh_home = pages.render_home(pages.Frame(lang="zh", can_sign_in=True, apps=True), one_sentence=True)
        assert "撤回" not in zh_home and "存了可撤回" not in zh_home
        assert "版本" in zh_home


def test_1105_5_soft_deleted_trip_id_conflict_keeps_and_restores_data(boot, tmp_path):
    with boot() as client:
        nora = Traveler(client, "return")
        marker = "SeaGlassReference"
        nora.make("sea", requirements=[marker])
        press_page(nora.browser, "/trips/sea/delete")
        made = nora.browser.post("/api/v1/trips", json={"title": "New Sea", "trip_id": "sea", "start": "2030-05-01",
                                                       "end": "2030-05-02", "areas": ["Example Bay"]})
        assert made.status_code == 409 and made.json()["error"] == "trip_in_trash"
        client.app.state.erasure.expire()
        assert holding(tmp_path / "site", marker)
        assert nora.browser.post("/trips/sea/restore", follow_redirects=False).status_code in (302, 303)
        assert marker in str(nora.browser.get("/api/v1/trips/sea").json())


def test_1105_5_new_trip_slug_avoids_ids_in_recently_deleted(boot, monkeypatch):
    from tripwright.platform import trip_workspace as workspace
    codes = iter(["sea-fix", "sea-fix", "sea-next"])
    monkeypatch.setattr(workspace, "_safe_slug", lambda text, fallback="trip": next(codes))
    with boot() as client:
        nora = Traveler(client, "slug")
        form = {"title": "Sea", "areas": "Prague", "start": "2030-05-01", "end": "2030-05-02"}
        first = nora.browser.post("/trips/new", data=form, headers=HTML, follow_redirects=False)
        assert first.status_code == 303 and first.headers["location"] == "/trips/sea-fix"
        press_page(nora.browser, "/trips/sea-fix/delete")
        second = nora.browser.post("/trips/new", data=form, headers=HTML, follow_redirects=False)
        assert second.status_code == 303 and second.headers["location"] == "/trips/sea-next"
        assert set(nora.trips()) == {"sea-next"}


def test_1105_6_privacy_and_account_delete_list_soft_deleted_trips(boot):
    with boot() as client:
        nora = Traveler(client, "privacy")
        nora.make("harbor", title="QuietPierMarker", requirements=["QuietPierMarker"])
        press_page(nora.browser, "/trips/harbor/delete")
        zh = nora.browser.get("/account/delete", headers=ZH)
        en = nora.browser.get("/account/delete", headers=HTML)
        assert zh.status_code == 200 and "QuietPierMarker" in zh.text and "最近删除" in zh.text
        assert en.status_code == 200 and "QuietPierMarker" in en.text and "Recently deleted" in en.text
        zh_privacy = page(nora, "/privacy", "zh")
        en_privacy = page(nora, "/privacy", "en")
        assert "最近删除" in zh_privacy and "彻底删除" in zh_privacy and "都是当场删" not in zh_privacy
        assert "Recently deleted" in en_privacy and "Delete forever" in en_privacy and "Both happen at once" not in en_privacy


def test_1105_7_multipart_partial_guides_banner_and_validation_refill(boot, planning, chart, monkeypatch):  # noqa: F811
    with boot() as client:
        nora = Traveler(client, "form")
        home = page(nora, "/", "en")
        assert 'enctype="multipart/form-data"' in home
        created = nora.browser.post("/trips/new", data={
            "areas": "Example Bay", "start": "2030-05-01", "end": "2030-05-02", "requirements": "By the water",
            "guide_text": "* The old mill / Example Bay / sight\nShut on Mondays",
            "guide_link": "https://www.instagram.com/p/example/", "plan": "true",
        }, files={"guide_file": ("evening.txt", b"* Pier one / Example Bay / sight\nOpen late", "text/plain")},
            headers=HTML, follow_redirects=False)
        assert created.status_code == 303
        location = created.headers["location"]
        assert "guide_errors=link_needs_sign_in" in location
        tid = location.split("/")[2].split("?")[0]
        landed = nora.browser.get(location, headers=HTML)
        assert "These guides were not added" in landed.text and "signed in" in landed.text
        files = until(lambda: (data := nora.browser.get(f"/api/v1/trips/{tid}/guides").json()) and len([f for f in data["files"] if f["state"] == "done"]) >= 2 and data)
        names = {f["name"] for f in files["files"]}
        assert "evening.txt" in names and len(names) >= 2
        assert until(lambda: (s := nora.browser.get(f"/api/v1/trips/{tid}/plan").json())["state"] not in ("waiting", "working") and s)["state"] == "done"
        all_failed = nora.browser.post("/trips/new", data={
            "areas": "Example Bay", "start": "2030-05-01", "end": "2030-05-02",
            "guide_link": "https://www.instagram.com/p/example/", "plan": "true",
        }, headers=HTML, follow_redirects=False)
        assert all_failed.status_code == 303
        failed_location = all_failed.headers["location"]
        assert "guide_errors=link_needs_sign_in" in failed_location and "plan_error" not in failed_location
        failed_tid = failed_location.split("/")[2].split("?")[0]
        assert nora.browser.get(f"/api/v1/trips/{failed_tid}/plan").json()["state"] == "idle"
        assert left(nora)["total_left"] == 4
        bad = nora.browser.post("/trips/new", data={
            "title": "Ian & Renée", "areas": "Prague", "start": "2030-05-04", "end": "2030-05-03",
            "guide_text": "quiet mornings", "guide_link": "https://example.test/guide",
        }, headers=HTML)
        assert bad.status_code == 400 and "Ian &amp; Renée" in bad.text
        assert "quiet mornings" in bad.text and 'value="https://example.test/guide"' in bad.text
    monkeypatch.setenv("TRIPWRIGHT_GUIDES", "0")
    with boot() as client:
        off = page(Traveler(client, "noguides"), "/", "en")
        assert 'name="guide_text"' not in off and 'name="guide_link"' not in off and 'name="guide_file"' not in off


def test_1105_8_independent_view_pages_single_route_map_table_rows_and_home_anchor(boot, planning, chart):  # noqa: F811
    with boot() as client:
        nora = Traveler(client, "views")
        for path in ("/example", "/example/table", "/example/route"):
            assert nora.browser.get(path, headers=HTML).status_code == 200
        day = page(nora, "/example", "en")
        table = page(nora, "/example/table", "en")
        route = page(nora, "/example/route", "en")
        assert 'data-view-panel="day"' in day and 'data-view-panel="table"' not in day and 'class="compare trip-table"' not in day
        assert 'href="/example/table"' in day and 'href="/example/route"' in day
        assert 'data-view-panel="table"' in table and 'class="compare trip-table"' in table and 'data-stop="' in table
        assert 'data-map-panel' in table and 'data-pin="' in table
        assert 'data-view-panel="route"' in route and route.count('class="route-map') == 1 and 'data-map-panel' not in route
        assert "scrollIntoView" in table and "[data-stop]" in table
        detail = nora.make("sea", areas=["Vienna"])
        plan = detail["plan"]
        plan["places"] = [{"id": "pl1", "name": "Stephansplatz", "name_local": "Stephansplatz", "area": "Vienna", "coords": [48.2085, 16.3731]}]
        for d in plan["days"]:
            d["title"] = "Day"
            d["area"] = "Vienna"
            d["plans"][0]["tracks"][0]["blocks"] = []
        plan["days"][0]["plans"][0]["tracks"][0]["blocks"] = [
            {"id": "b1", "start": "10:00", "end": "11:00", "kind": "visit", "text": "Meet at the square", "place": "pl1"}]
        nora.save(nora.call("turn", {"text": "To Vienna"}), plan)
        for path in ("/trips/sea", "/trips/sea/table", "/trips/sea/route"):
            assert nora.browser.get(path, headers=HTML).status_code == 200
        assert 'data-view-panel="table"' in page(nora, "/trips/sea/table", "en")
        assert page(nora, "/trips/sea/route", "en").count('class="route-map') == 1
        zh_home = pages.render_home(pages.Frame(lang="zh", can_sign_in=True, apps=True), one_sentence=True)
        zh_example = pages.render_example(pages.Frame(lang="zh", can_sign_in=True, apps=True))
        assert 'href="/example#2027-02-11"' in zh_home and 'id="2027-02-11"' in zh_example


# --- 12-29 review round 2: the last four blockers and the account-merge soft-delete clash ------------------------------


D22_ACTIVITIES = ("乘坐缆车前往山顶观景台", "徒步穿越森林公园", "自由活动", "午餐", "Brunch",
                  "Board the ferry and admire the fjord views", "Snorkeling",
                  "在哈尔施塔特滑雪、攀岩、徒步挑战并沐浴湖景", "滑雪、攀岩、徒步",
                  "从码头出发沿海岸线漫步欣赏落日", "Walk along the old town to the river",
                  "在雪场挑战经典雪道并沐浴阳光", "Hiking", "Skiing", "Swim", "Swimming",
                  "Ski down the slopes and enjoy the sunshine", "今天上午先去博物馆参观然后去附近餐厅吃午饭")
D22_PLACES = ("Tower of London", "The British Museum", "St. Stephen’s Cathedral", "Ski Museum", "Walk of Fame",
              "Wien Hauptbahnhof", "Naschmarkt", "Seebrücke & Co", "Anna's", "海港博物馆", "哈尔施塔特",
              "大观园", "望京SOHO", "Museum of the City of New York",
              "北京首都国际机场三号航站楼", "上海浦东国际机场二号航站楼", "北京南站", "故宫博物院")
D22_GARBAGE = ("在哈尔施塔特滑雪、攀岩、徒步挑战并沐浴湖景",
               "滑雪、攀岩、徒步",
               "在雪场挑战经典雪道并沐浴阳光。",
               "在什么什么滑雪场挑战经典雪道，并沐浴阳光、雪景、滑雪、攀岩、徒步",
               "这是非常非常长的地名用来验证二十四个汉字以上的误填会被拒绝掉",
               "This is a very long place name that has way too many words",
               "A" * 81)


def test_d22_a3_free_text_activities_and_generics_get_no_map_links(boot):
    with boot() as client:
        nora = Traveler(client, "d22a3free")
        plan = nora.make("hill", areas=["Oslo"])["plan"]
        def slot(index):
            minutes = 7 * 60 + 30 * index
            return f"{minutes // 60:02}:{minutes % 60:02}"
        plan["days"][0]["plans"][0]["tracks"][0]["blocks"] = [
            dict(id=f"s{i}", kind="meal" if text in ("午餐", "Brunch") else "visit",
                 start=slot(i), end=slot(i + 1), text=text)
            for i, text in enumerate(D22_ACTIVITIES)]
        nora.save(nora.call("turn", {"text": "Add the morning stops"}), plan)
        for suffix, queries in map_queries(nora, "hill").items():
            assert queries == [], (suffix, queries)


def test_d22_a3_structured_place_names_survive_cleanly(boot):
    for text in D22_PLACES:
        assert clean_place_name(text) == text, text
    plan = {"title": "Trip", "areas": ["Oslo"], "places": []}
    day = {"area": "Oslo"}
    for text in D22_PLACES:
        maps = trip_pages._in_maps(plan, day, {"kind": "visit", "text": "Stop", "place": text})
        assert maps and unquote(maps[0][1]).split("query=", 1)[1] == f"{text} Oslo", text
    with boot() as client:
        nora = Traveler(client, "d22a3names")
        indexed = nora.make("indexed", areas=["Oslo"])["plan"]
        indexed["places"] = [{"id": f"p{i}", "name": text, "name_local": text, "area": "Oslo"}
                             for i, text in enumerate(D22_PLACES)]
        indexed["days"][0]["plans"][0]["tracks"][0]["blocks"] = [
            dict(id=f"b{i}", kind="visit", start=f"{8 + i // 2:02}:{30 * (i % 2):02}",
                 end=f"{8 + (i + 1) // 2:02}:{30 * ((i + 1) % 2):02}", text="Stop", place=f"p{i}")
            for i in range(len(D22_PLACES))]
        nora.save(nora.call("turn", {"text": "Add the indexed stops"}), indexed)
        expected = [text for text in D22_PLACES]
        for suffix, queries in map_queries(nora, "indexed").items():
            assert queries == expected, (suffix, queries)


def test_d22_a3_sentence_or_list_in_place_is_blocked_and_never_searches_place_id(boot):
    for text in D22_GARBAGE:
        assert clean_place_name(text) == "", text
    plan = {"title": "Oslo", "areas": ["Oslo"], "places": []}
    day = {"area": "Oslo"}
    for text in D22_GARBAGE:
        assert trip_pages._in_maps(plan, day, {"kind": "visit", "text": "Do the activity", "place": text}) == (), text
    with boot() as client:
        nora = Traveler(client, "d22a3garbage")
        bad_places = nora.make("badids", areas=["Oslo"])["plan"]
        bad_places["places"] = [{"id": f"p{i}", "name": text, "name_local": text, "area": "Oslo"}
                                for i, text in enumerate(D22_GARBAGE)]
        bad_places["days"][0]["plans"][0]["tracks"][0]["blocks"] = [
            dict(id=f"x{i}", kind="visit", start=f"{9 + i:02}:00", end=f"{9 + i:02}:30", text="Look", place=f"p{i}")
            for i in range(len(D22_GARBAGE))]
        nora.save(nora.call("turn", {"text": "Add the stops"}), bad_places)
        for suffix, queries in map_queries(nora, "badids").items():
            assert queries == [], (suffix, queries)
            assert not any(f"p{i}" in q for i in range(len(D22_GARBAGE)) for q in queries), (suffix, queries)


def test_d22_a3_manual_add_place_field_makes_a_map_link_and_privacy_is_checked(boot):
    with boot() as client:
        nora = Traveler(client, "d22a3manual")
        detail = nora.make("manual", areas=["Example Bay"])
        day = detail["plan"]["days"][0]["date"]
        en, zh = page(nora, "/trips/manual", "en"), page(nora, "/trips/manual", "zh")
        assert 'name="add_block_place"' in en and "Place (optional, for Maps)" in en
        assert "地点（选填，用于地图打开）" in zh
        added = nora.browser.post("/trips/manual/ai-edit", data={
            "day_date": day, "block_start": "14:00", "add_block_text": "Look around the market",
            "add_block_place": "Naschmarkt"}, follow_redirects=False)
        assert added.status_code == 303, added.text
        api = nora.browser.post("/api/v1/trips/manual/ai-edit", json={
            "day_date": day, "block_start": "16:00", "add_block_text": "Dinner somewhere nice", "add_block_place": "Anna's"})
        assert api.status_code == 200, api.text
        plain = nora.browser.post("/api/v1/trips/manual/ai-edit", json={
            "day_date": day, "block_start": "18:00", "add_block_text": "Free walk after dinner"})
        assert plain.status_code == 200, plain.text
        detail = nora.browser.get("/api/v1/trips/manual").json()
        blocks = {block["text"]: block for block in detail["plan"]["days"][0]["plans"][0]["tracks"][0]["blocks"]}
        places = {place["id"]: place for place in detail["plan"]["places"]}
        assert blocks["Look around the market"]["place"] == "Naschmarkt"
        assert blocks["Dinner somewhere nice"]["place"] == "Anna's"
        assert places[blocks["Look around the market"]["place"]]["name_local"] == "Naschmarkt"
        assert places[blocks["Dinner somewhere nice"]["place"]]["name_local"] == "Anna's"
        assert not blocks["Free walk after dinner"].get("place")
        for suffix, queries in map_queries(nora, "manual").items():
            assert queries == ["Naschmarkt", "Anna's"], (suffix, queries)
        blocked = nora.browser.post("/api/v1/trips/manual/ai-edit", json={
            "day_date": day, "block_start": "19:00", "add_block_text": "Stop", "add_block_place": "password: hunter3333"})
        assert blocked.status_code == 422 and blocked.json()["error"] == "privacy_blocked"


def test_d24_manual_add_long_venue_names_persist_and_make_map_links(boot):
    names = ("北京首都国际机场三号航站楼", "上海浦东国际机场二号航站楼", "北京南站", "故宫博物院")
    with boot() as client:
        nora = Traveler(client, "d24venues")
        detail = nora.make("venues", areas=["Beijing"])
        day = detail["plan"]["days"][0]["date"]
        for index, name in enumerate(names):
            added = nora.browser.post("/trips/venues/ai-edit", data={
                "day_date": day, "block_start": f"{8 + 2 * index:02}:00",
                "add_block_text": f"Stop {index}", "add_block_place": name}, follow_redirects=False)
            assert added.status_code == 303, added.text
        saved = nora.browser.get("/api/v1/trips/venues").json()["plan"]
        places = {place["id"]: place for place in saved["places"]}
        blocks = {block["text"]: block for block in saved["days"][0]["plans"][0]["tracks"][0]["blocks"]}
        assert [places[blocks[f"Stop {index}"]["place"]]["name_local"] for index in range(len(names))] == list(names)
        for suffix, queries in map_queries(nora, "venues").items():
            assert queries == list(names), (suffix, queries)


@pytest.mark.parametrize("name,content", [("empty.txt", b""), ("notes.txt", b"    "), ("memo.md", b"\n\t\n")])
def test_1105_round2_sync_empty_or_blank_guide_never_starts_plan_or_uses_free_turn(boot, planning, chart, name, content):  # noqa: F811
    with boot() as client:
        nora = Traveler(client, "blankguide")
        response = nora.browser.post("/trips/new", data={"areas": "Example Bay", "start": "2030-05-01", "end": "2030-05-02", "plan": "true"},
                                     files={"guide_file": (name, content, "text/plain")}, follow_redirects=False)
        assert response.status_code == 303
        location = response.headers["location"]
        tid = location.split("/")[2].split("?")[0]
        assert "guide_errors=empty" in location
        run = nora.browser.get(f"/api/v1/trips/{tid}/plan").json()
        assert run["state"] == "idle" and left(nora)["total_left"] == 5
        landed = nora.browser.get(location, headers=HTML)
        assert "data-guide-errors" in landed.text and "These guides were not added" in landed.text
        assert nora.browser.get(f"/api/v1/trips/{tid}/guides").json()["files"] == []
        assert planning.asked == []


def test_1105_round2_async_all_guides_failed_stops_plan_without_charging(boot, planning, chart):  # noqa: F811
    from guide_pictures import zipped
    from test_planner import ended, left, status
    with boot() as client:
        nora = Traveler(client, "asyncfail")
        response = nora.browser.post(
            "/trips/new",
            data={"areas": "Example Bay", "start": "2030-05-01", "end": "2030-05-02", "plan": "true"},
            files={"guide_file": ("broken.zip", zipped({"only.exe": b"MZ\0\0"}), "application/zip")},
            follow_redirects=False)
        assert response.status_code == 303
        location = response.headers["location"]
        tid = location.split("/")[2].split("?")[0]
        run = ended(nora, tid)
        assert run["state"] == "failed" and run["error"] == "guides_failed", run
        assert left(nora)["total_left"] == 5 and planning.asked == []
        files = nora.browser.get(f"/api/v1/trips/{tid}/guides").json()["files"]
        assert files and all(item["state"] == "failed" for item in files)
        landed = nora.browser.get(f"/trips/{tid}", headers=HTML)
        assert "data-plan-detail" in landed.text and "no free use was taken" in landed.text
        assert nora.browser.get(f"/api/v1/trips/{tid}/plan").json()["error"] == "guides_failed"


@pytest.mark.parametrize("case", ["single", "duplicate_zip"])
def test_d22_a8_blurred_picture_or_duplicate_zip_never_plans_or_charges(boot, planning, chart, case):  # noqa: F811
    from guide_pictures import zipped
    from test_planner import ended
    with boot() as client:
        nora = Traveler(client, "d22pic" + case)
        image = planning.draw("blurred")
        upload = ("photo.png", image, "image/png")
        if case == "duplicate_zip":
            upload = ("album.zip", zipped({"one.png": image, "two.png": image}), "application/zip")
        response = nora.browser.post(
            "/trips/new", data={"areas": "Example Bay", "start": "2030-05-01", "end": "2030-05-02", "plan": "true"},
            files={"guide_file": upload}, follow_redirects=False)
        assert response.status_code == 303, response.text
        tid = response.headers["location"].split("/")[2].split("?")[0]
        result = ended(nora, tid)
        assert result["state"] == "failed" and result["error"] == "guides_failed", result
        assert left(nora)["total_left"] == 5 and planning.asked == []
        report = nora.browser.get(f"/api/v1/trips/{tid}/guides").json()
        assert report["pages"] and all(page["state"] == "failed" for page in report["pages"])
        assert report["files"] and report["files"][0]["state"] == "failed"
        if case == "duplicate_zip":
            assert report["files"][0]["repeated"] == 1 and report["files"][0]["pages_done"] == 0


def test_d22_a8_waiting_over_600s_without_a_done_page_never_plans_or_charges(boot, planning, chart):  # noqa: F811
    from test_planner import ended, status
    from tripwright.platform.planner.worker import GUIDES_S
    with boot() as client:
        nora = Traveler(client, "d22delay")
        planning.hold.clear()
        try:
            response = nora.browser.post(
                "/trips/new", data={"areas": "Example Bay", "start": "2030-05-01", "end": "2030-05-02", "plan": "true"},
                files={"guide_file": ("photo.png", planning.draw("blurred"), "image/png")}, follow_redirects=False)
            assert response.status_code == 303, response.text
            tid = response.headers["location"].split("/")[2].split("?")[0]
            until(lambda: planning.waiting > 0)
            assert status(nora, tid)["state"] == "waiting"
            runs = client.app.state.planner.runs
            run, = runs.open_runs()
            runs.change(run, asked_at=run.asked_at - GUIDES_S - 1)
            result = ended(nora, tid)
        finally:
            planning.hold.set()
        assert result["state"] == "failed" and result["error"] == "guides_failed", result
        assert left(nora)["total_left"] == 5 and planning.asked == []


@pytest.mark.parametrize("error", ["budget_spent", "your_day_spent"])
def test_d22_a8_budget_paused_waiting_guides_never_plan_or_charge(boot, planning, chart, error):  # noqa: F811
    from test_planner import ended
    with boot() as client:
        nora = Traveler(client, "d22budget" + error)
        planning.hold.clear()
        try:
            response = nora.browser.post(
                "/trips/new", data={"areas": "Example Bay", "start": "2030-05-01", "end": "2030-05-02", "plan": "true"},
                files={"guide_file": ("guide.txt", b"* The old mill / Example Bay / sight\nShut on Mondays", "text/plain")},
                follow_redirects=False)
            assert response.status_code == 303, response.text
            tid = response.headers["location"].split("/")[2].split("?")[0]
            until(lambda: planning.waiting > 0)
            guides = client.app.state.guides
            ledger = client.app.state.trip_workspace.index.get(nora.user_id, tid).ledger_key
            pages = guides.store.pages(ledger)
            assert pages
            for guide_page in pages:
                assert guides.store.change_page(guide_page, state="waiting", error=error, not_before=1e12)
            assert guides.unread(ledger) == 0
            result = ended(nora, tid)
        finally:
            planning.hold.set()
        assert result["state"] == "failed" and result["error"] == "guides_failed", result
        assert left(nora)["total_left"] == 5 and planning.asked == []


def test_d22_a8_deleting_all_guides_while_waiting_never_plans_or_charges(boot, planning, chart):  # noqa: F811
    from test_planner import ended
    with boot() as client:
        nora = Traveler(client, "d22gone")
        planning.hold.clear()
        try:
            response = nora.browser.post(
                "/trips/new", data={"areas": "Example Bay", "start": "2030-05-01", "end": "2030-05-02", "plan": "true"},
                files={"guide_file": ("guide.txt", b"* The old mill / Example Bay / sight\nShut on Mondays", "text/plain")},
                follow_redirects=False)
            assert response.status_code == 303, response.text
            tid = response.headers["location"].split("/")[2].split("?")[0]
            until(lambda: planning.waiting > 0)
            files = nora.browser.get(f"/api/v1/trips/{tid}/guides").json()["files"]
            assert files
            for file in files:
                assert nora.browser.delete(f"/api/v1/guides/files/{file['id']}").status_code == 204
            ledger = client.app.state.trip_workspace.index.get(nora.user_id, tid).ledger_key
            assert client.app.state.guides.store.pages(ledger) == [] and client.app.state.guides.unread(ledger) == 0
            result = ended(nora, tid)
        finally:
            planning.hold.set()
        assert result["state"] == "failed" and result["error"] == "guides_failed", result
        assert left(nora)["total_left"] == 5 and planning.asked == []


@pytest.mark.parametrize("with_guide", [True, False])
def test_d22_a8_valid_guide_or_no_guide_still_plans_and_charges_once(boot, planning, chart, with_guide):  # noqa: F811
    from test_planner import ended
    with boot() as client:
        nora = Traveler(client, "d22ok" + str(with_guide))
        data = {"areas": "Example Bay", "start": "2030-05-01", "end": "2030-05-02", "plan": "true"}
        extra = {"files": {"guide_file": ("guide.txt", b"* The old mill / Example Bay / sight\nShut on Mondays", "text/plain")}} if with_guide else {}
        response = nora.browser.post("/trips/new", data=data, follow_redirects=False, **extra)
        assert response.status_code == 303, response.text
        tid = response.headers["location"].split("/")[2].split("?")[0]
        if with_guide:
            until(lambda: any(page["state"] == "done" for page in nora.browser.get(f"/api/v1/trips/{tid}/guides").json()["pages"]))
        result = ended(nora, tid)
        assert result["state"] == "done" and result["error"] is None, result
        assert left(nora)["total_left"] == 4 and "plan" in planning.asked and "check" in planning.asked


def test_1105_round2_table_and_route_stop_anchors_have_real_unique_targets(boot, planning, chart, one_change):  # noqa: F811
    with boot() as client:
        for path in ("/example", "/example/table", "/example/route"):
            body = client.get(path, headers=ZH).text
            links = re.findall(r'href="#(stop-[^"]+)"', body)
            ids = re.findall(r'id="(stop-[^"]+)"', body)
            assert links and len(ids) == len(set(ids))
            for anchor in links:
                assert ids.count(anchor) == 1, (path, anchor, ids)
        nora = Traveler(client, "anchors")
        detail = nora.make("sea", areas=["Vienna"])
        plan = detail["plan"]
        plan["days"][0]["plans"][0]["tracks"][0]["blocks"] = [
            {"id": "b1", "start": "10:00", "end": "11:00", "kind": "visit", "text": "City Hall"},
            {"id": "b2", "start": "14:00", "end": "15:00", "kind": "visit", "text": "Museum"}]
        nora.save(nora.call("turn", {"text": "To Vienna"}), plan)
        for path in ("/trips/sea", "/trips/sea/table", "/trips/sea/route"):
            body = page(nora, path, "zh")
            links = re.findall(r'href="#(stop-[^"]+)"', body)
            for anchor in links:
                assert f'id="{anchor}"' in body, (path, anchor)
                assert body.count(f'id="{anchor}"') == 1, (path, anchor)
            assert 'id="stop-b1"' in body and 'id="stop-b2"' in body


@pytest.mark.parametrize("tid", ["coast", "route", "table"])
def test_1105_round2_trip_id_matching_view_name_still_opens_day_by_default(boot, planning, chart, tid):  # noqa: F811
    with boot() as client:
        nora = Traveler(client, f"idview{tid}")
        plan = nora.make(tid, areas=["Oslo"])["plan"]
        plan["days"][0]["plans"][0]["tracks"][0]["blocks"] = [
            {"id": "k", "kind": "visit", "start": "10:00", "end": "11:00", "text": "City Hall"}]
        nora.save(nora.call("turn", {"text": "Explore"}), plan)
        views = []
        for suffix in ("", "/table", "/route"):
            body = page(nora, f"/trips/{tid}{suffix}", "en")
            views += re.findall(r'data-view-panel="([^"]+)"', body)
        assert views == ["day", "table", "route"], (tid, views)


@pytest.mark.parametrize("which", ["source", "destination"])
def test_1105_round2_merging_accounts_survives_soft_deleted_same_id_clash(boot, which):
    with boot() as client:
        owner = Traveler(client, "mergeowner" + which)
        source = Traveler(client, "mergesource" + which)
        owner.make("sea", title="Bergen")
        source.make("sea", title="Lofoten")
        victim = source if which == "source" else owner
        press_page(victim.browser, "/trips/sea/delete")
        response = source.join(owner)
        assert response.status_code == 303, response.text
        home = owner.browser.get("/", headers=HTML).text
        assert "Bergen" in home and "Lofoten" in home
        active = {item["title"] for item in owner.browser.get("/api/v1/trips").json()["trips"]}
        deleted = {item["title"] for item in owner.browser.app.state.trip_workspace.list_deleted_trips(owner.user_id)}
        assert active | deleted == {"Bergen", "Lofoten"}

# --- 12-29 judge round 4: map place privacy, waiting-delete race and place guard calibration --------------------------


JUDGE4_NAMES = (
    "Tower of London", "The British Museum", "St. Stephen’s Cathedral", "Ski Museum", "Walk of Fame",
    "大观园", "望京SOHO", "海港博物馆", "哈尔施塔特", "Naschmarkt", "British Museum", "Westminster Abbey",
    "St. Paul’s Cathedral", "Museum of the City of New York",
    "Beijing", "Nanjing", "Reading", "北京大兴国际机场航站楼", "从化温泉度假区",
    "北京首都国际机场三号航站楼", "上海浦东国际机场二号航站楼", "北京南站", "故宫博物院",
)
JUDGE4_BAD = (
    "滑雪、攀岩、徒步",
    "在雪场挑战经典雪道并沐浴阳光。", "在什么什么滑雪场挑战经典雪道，并沐浴阳光、雪景、滑雪、攀岩、徒步",
    "Hiking, kayaking and skiing",
    "在哈尔施塔特滑雪、攀岩、徒步挑战并沐浴湖景",
    "这是非常非常长的地名用来验证二十四个汉字以上的误填会被拒绝掉",
    "This is a very long place name that has way too many words",
    "A" * 81,
)


def test_judge4_a3_structured_names_survive_and_misplaced_activities_get_no_map_links_in_both_paths(boot, planning, chart):  # noqa: F811
    for text in JUDGE4_NAMES:
        assert clean_place_name(text) == text, text
    plan, day = {"title": "Trip", "areas": [], "places": []}, {"area": ""}
    for text in JUDGE4_NAMES:
        maps = trip_pages._in_maps(plan, day, {"kind": "visit", "text": "Stop", "place": text})
        assert maps and unquote(maps[0][1]).split("query=", 1)[1] == text, text
    for text in JUDGE4_BAD:
        assert clean_place_name(text) == "", text
        assert trip_pages._in_maps(plan, day, {"kind": "visit", "text": "Do the activity", "place": text}) == (), text
    with boot() as client:
        nora = Traveler(client, "judge4places")
        indexed = nora.make("indexed", areas=["Oslo"])["plan"]
        indexed["places"] = [{"id": f"p{i}", "name": text, "name_local": text, "area": "Oslo"}
                             for i, text in enumerate(JUDGE4_BAD)]
        indexed["days"][0]["plans"][0]["tracks"][0]["blocks"] = [
            dict(id=f"x{i}", kind="visit", start=f"{8 + i:02}:00", end=f"{8 + i:02}:30", text="Look", place=f"p{i}")
            for i in range(len(JUDGE4_BAD))]
        nora.save(nora.call("turn", {"text": "Add the stops"}), indexed)
        assert all(queries == [] for queries in map_queries(nora, "indexed").values())
        who = Traveler(client, "judge4agent")
        who.make("land")
        def respond(body):
            made = planning.plan_of(body)
            for entry in made["days"]:
                entry["stops"] = [stop(f"{8 + i:02}:00", f"{8 + i:02}:30", text, text="Look around")
                                  for i, text in enumerate(JUDGE4_BAD)]
            return made
        for text in JUDGE4_BAD:
            chart.nowhere.add(text)
        planning.plans = [respond] * 6
        assert press(who, "land").status_code == 202
        assert ended(who, "land")["state"] == "done"
        assert all(queries == [] for queries in map_queries(who, "land").values())


def test_judge4_manual_place_privacy_blocks_door_code_map_links_on_all_three_pages(boot):
    cases = (("Flat door code 4711", "4711"), ("公寓门禁码 5842", "5842"))
    with boot() as client:
        for index, (name, marker) in enumerate(cases):
            for mode in ("form", "api"):
                who = Traveler(client, f"judge4private{index}{mode}")
                plan = who.make("stay" + mode)["plan"]
                day = plan["days"][0]["date"]
                payload = dict(day_date=day, add_block_text="Check in", add_block_place=name, block_start="15:00")
                if mode == "form":
                    response = who.browser.post(f"/trips/stay{mode}/ai-edit", data=payload, follow_redirects=False)
                    assert response.status_code == 303, response.text
                else:
                    response = who.browser.post(f"/api/v1/trips/stay{mode}/ai-edit", json=payload)
                    assert response.status_code == 200, response.text
                saved = who.browser.get(f"/api/v1/trips/stay{mode}").json()["plan"]
                assert any(place.get("name_local") == name or place.get("name") == name for place in saved["places"])
                for suffix, queries in map_queries(who, f"stay{mode}").items():
                    assert queries == [] and not any(marker in unquote(q) for q in queries), (name, mode, suffix, queries)
                for suffix in ("", "/table", "/route"):
                    body = page(who, f"/trips/stay{mode}{suffix}", "en")
                    assert marker not in unquote(" ".join(re.findall(r'google\.com/maps/search/[^"]*', body))), (name, mode, suffix)


def test_judge4_waiting_delete_before_working_transition_fails_closed_without_charging(boot, planning, chart, monkeypatch):  # noqa: F811
    guide = "* Royal Garden / Example Bay / sight\nNo cars allowed"
    form = dict(areas="Example Bay", start="2030-07-12", end="2030-07-13", plan="true")
    with boot() as client:
        who = Traveler(client, "judge4race")
        runs = client.app.state.planner.runs
        original = runs.change
        before, resume = threading.Event(), threading.Event()

        def pause_transition(run, **fields):
            if run.state == "waiting" and fields.get("state") == "working":
                before.set()
                resume.wait(8)
            return original(run, **fields)

        monkeypatch.setattr(runs, "change", pause_transition)
        try:
            response = who.browser.post("/trips/new", data={**form, "guide_text": guide}, follow_redirects=False)
            path = urlsplit(response.headers["location"]).path
            tid = path.split("/")[-1]
            assert before.wait(6)
            overview = who.browser.get("/api/v1" + path + "/guides").json()
            file, = overview["files"]
            assert file["pages_done"] == 1 and left(who)["total_left"] == 5
            deletion = who.browser.delete("/api/v1/guides/files/" + file["id"])
            assert deletion.status_code == 204
            assert who.browser.get("/api/v1" + path + "/guides").json()["pages"] == []
            assert planning.asked == []
        finally:
            resume.set()
        result = ended(who, tid)
        assert result["state"] == "failed" and result["error"] == "guides_failed", result
        assert planning.asked == [] and left(who)["total_left"] == 5


# --- 12-29 judge round 1 (D4): map pin hits, stop focus, return leg, cross-ocean zoom, offline tiles and home link ----


def test_judge1_route_keeps_return_leg_for_shared_stations_and_non_adjacent_revisits():
    frame = pages.Frame(lang="en", can_sign_in=True, apps=True)
    for view in ("day", "table", "route"):
        body = pages.render_example(frame, view=view)
        legs = re.findall(r'class="map-day-leg day-tone-(\d)" data-day-date="([^"]+)" data-day-index="(\d)">'
                          r'<polyline class="map-line-shadow" points="([^"]+)"></polyline>'
                          r'<polyline class="map-line" points="([^"]+)"></polyline>', body)
        assert [leg[1] for leg in legs] == ["2027-02-10", "2027-02-11", "2027-02-12"], (view, legs)
        assert [leg[0] for leg in legs] == ["0", "1", "2"], (view, legs)
        points = [point for leg in legs for point in leg[4].split()]
        assert len(points) == 8 and points[0] == points[-1], (view, points)
        assert body.count('class="map-day-bridge"') == 2
        assert 'class="map-arrow"' in body
    visitor = pages.Frame(lang="en")
    stops = [trip_pages.Stop(i, f"k{i}", "12:00", False, "x", "", coords=pair)
             for i, pair in enumerate([(48.0, 16.0), (48.1, 16.1), (48.0, 16.0)], 1)]
    svg = trip_pages._map_svg(visitor.say, stops)
    points = re.search(r'class="map-line" points="([^"]+)"', svg).group(1).split()
    assert len(points) == 3 and points[0] == points[-1], points
    assert 'class="map-arrow"' in svg


def test_judge1_cross_ocean_zoom_reaches_world_scale_and_tiles_stay_in_range():
    coords = [(35.68, 139.76), (37.77, -122.42)]
    for width, height, margin in ((640, 560, 64.0), (640, 420, 64.0)):
        zoom, cx, cy = trip_pages._map_fit(coords, width, height, vertical_margin=margin)
        assert 0 <= zoom <= 1, (width, height, zoom)
        for lat, lon in coords:
            wx, wy = trip_pages._mercator_xy(lat, lon, zoom)
            x, y = wx - cx + width / 2.0, wy - cy + height / 2.0
            assert margin <= x <= width - margin and margin <= y <= height - margin, (width, height, x, y)
    visitor = pages.Frame(lang="en")
    stops = [trip_pages.Stop(i, f"k{i}", "12:00", False, "x", "", coords=pair) for i, pair in enumerate(coords, 1)]
    svg = trip_pages._map_svg(visitor.say, stops)
    for z, tx, ty in re.findall(r'tile\.openstreetmap\.de/(\d+)/(\d+)/(\d+)\.png', svg):
        z, tx, ty = int(z), int(tx), int(ty)
        assert 0 <= z <= 1 and 0 <= tx < (1 << z) and 0 <= ty < (1 << z), (z, tx, ty)
    centers = [(float(x), float(y)) for x, y in
               re.findall(r'<circle class="pin-dot [^"]*" cx="([^"]+)" cy="([^"]+)"', svg)]
    assert len(centers) == 2
    assert all(20.0 <= x <= 620.0 and 20.0 <= y <= 540.0 for x, y in centers), centers


def test_judge1_visitor_home_tiles_are_css_backgrounds_with_zero_script_and_map_link():
    home = pages.render_home(pages.Frame(lang="en", can_sign_in=True, apps=True), one_sentence=True)
    assert "<script" not in home
    assert 'class="map-tile"' in home and '<img class="map-tile"' not in home
    assert "background-image:url('https://tile.openstreetmap.de/" in home
    assert '<a class="map-cover-link" href="/example"' in home
    credit = re.search(r'<span class="map-credit">(.*?)</span>', home).group(1)
    assert 'href="https://www.openstreetmap.org/copyright"' in credit and credit.count("<a ") == 1
    assert home.count('<span class="map-credit">') == 1
    for group in re.findall(r'<g class="route-pin[^>]*>', home):
        assert 'role="button"' not in group and 'tabindex="0"' not in group, group
    dashboard = pages.render_dashboard(pages.Frame(lang="en", user_name="Nora", can_sign_in=True, apps=True), [])
    mini_groups = re.findall(r'<g class="route-pin[^>]*>', dashboard)
    assert mini_groups and all('role="button"' not in group and 'tabindex="0"' not in group for group in mini_groups)


def test_judge1_privacy_names_openstreetmap_germany_tiles_and_network_facts_without_carto():
    for lang, marker in (("zh", "来源页面"), ("en", "referring page")):
        body = pages.render_privacy(pages.Frame(lang=lang, can_sign_in=True, apps=True))
        assert "tile.openstreetmap.de" in body and marker in body and "IP" in body
        assert "CARTO" not in body and "cartocdn" not in body


def test_judge1_site_browser_tile_whitelist_is_strict_node_regex():
    import shutil
    import subprocess
    from pathlib import Path
    script_path = Path(__file__).with_name("site_browser.mjs")
    source = script_path.read_text(encoding="utf-8")
    match = re.search(r"const EXTERNAL_TILE = (/[^\n]+/)\n", source)
    assert match, "site_browser.mjs must keep the named EXTERNAL_TILE regex"
    pattern = match.group(1)
    if not shutil.which("node"):
        pytest.skip("node is needed to evaluate the browser whitelist")
    script = (
        f"const re = {pattern};"
        "if (!re.test('https://tile.openstreetmap.de/14/8936/5682.png')) process.exit(1);"
        "if (re.test('https://tile.openstreetmap.de/unrelated.svg')) process.exit(1);"
        "if (re.test('http://tile.openstreetmap.de/14/8936/5682.png')) process.exit(1);"
    )
    subprocess.run(["node", "-e", script], check=True, capture_output=True, text=True)
