"""D4 v2 visual and interaction upgrades: day/night appearance, per-day map highlighting, compact map links, flight links."""
from __future__ import annotations

import pytest

import re
from html import unescape
from urllib.parse import parse_qs, unquote, unquote_plus, urlsplit

from starlette.applications import Starlette
from starlette.middleware import Middleware
from starlette.requests import Request
from starlette.responses import HTMLResponse
from starlette.routing import Route
from starlette.testclient import TestClient

from tripwright.platform import appearance, pages
from tripwright.platform.pages import layout
from tripwright.platform.pages import trips as trip_pages
from tripwright.platform.pages.example import example_trip


def _html_tag(page: str) -> str:
    return re.search(r"<html\b[^>]*>", page).group(0)


def _detail(plan: dict, *, title: str = "") -> dict:
    return {"trip_id": "t1", "title": title or plan["title"], "version": 1, "plan": plan,
            "items": [], "usages": [], "pending_checks": [], "canvases": []}


# --- V2-1: day/night appearance, zero-script toggle, compact straight corners --------------------------------

def test_v2_1_stylesheet_has_dark_palette_filters_straight_radii_and_type_scale():
    css = layout.stylesheet()
    assert ':root[data-theme="dark"]' in css
    assert '@media (prefers-color-scheme: dark){:root:not([data-theme="light"])' in css
    for value in ("--ground:#10161e", "--surface:#17202b", "--surface-active:#1d2c3d", "--rule:#283546",
                  "--ink:#eef2f6", "--ink-2:#a6b4c3", "--muted:#7d8d9e", "--accent:#5c9ce6",
                  "--accent-hover:#78b1f0", "--warn:#e6b34c", "--warn-bg:#2a2213", "--ok:#7ab8d9",
                  "--paper:#10161e", "--water:#1d2c3d", "--line:#283546", "--pin:#5c9ce6",
                  "--struck:#e6b34c", "--added:#2a2213"):
        assert value in css, value
    assert "color-scheme:dark" in css and "color-scheme:light" in css
    assert ".map-tiles{" in css and "filter:saturate(1.13) contrast(1.035)" in css
    assert "filter:grayscale(1) invert(0.92) sepia(0.32) hue-rotate(185deg) saturate(1.45) brightness(0.84) contrast(1.08)" in css
    assert "--r-control:0px" in css and "--r-panel:2px" in css and "--r-pin:50%" in css
    assert "--body-size:15px" in css and "--body-lh:1.45" in css
    assert "--stop-title-size:15px" in css and "--heading-3-size:15px" in css and "--time-size:15px" in css
    assert ".theme-toggle{" in css and "width:44px;height:44px" in css
    # only the documented 16px form exception remains outside the 6-step scale
    assert "font-size:16px" in css and "DESIGN_trip_d4.md line 201" in css


def test_v2_1_document_theme_attribute_toggle_mark_and_zero_script_home():
    zh = pages.Frame(lang="zh", can_sign_in=True, apps=True)
    home = pages.render_home(zh, one_sentence=True)
    assert "<script" not in home
    assert 'data-theme-toggle="dark"' in home and 'aria-label="切换到暗色"' in home and 'title="切换到暗色"' in home
    assert 'fill="var(--accent)"' in home and 'stroke="var(--ground)"' in home
    for theme, expected in (("dark", 'data-theme="dark"'), ("light", 'data-theme="light"')):
        frame = pages.Frame(lang="zh", theme=theme, theme_mode=theme, theme_switch=f"/example?theme={'light' if theme == 'dark' else 'dark'}")
        body = layout.document(frame, "t", "<p>x</p>")
        assert expected in _html_tag(body) and 'data-theme-toggle=' in body
    auto = layout.document(pages.Frame(lang="en"), "t", "<p>x</p>")
    assert 'data-theme=' not in _html_tag(auto)
    assert 'data-theme-toggle="dark"' in auto and 'aria-label="Switch to dark"' in auto
    # English interface has no Chinese text; privacy names the appearance cookie in both languages
    for lang, words in (("zh", "亮暗外观选择"), ("en", "light/dark appearance choice")):
        privacy = pages.render_privacy(pages.Frame(lang=lang, can_sign_in=True, apps=True))
        assert words in privacy
    assert not re.search("[\u3400-\u9fff]", pages.render_privacy(pages.Frame(lang="en", can_sign_in=True, apps=True)))


def test_v2_1_theme_cookie_and_query_precedence_with_middleware():
    async def one(request: Request) -> HTMLResponse:
        mode = appearance.from_request(request)
        frame = pages.Frame(lang="zh", can_sign_in=True, apps=True, theme=appearance.negotiate(request),
                            theme_mode=mode, theme_switch=appearance.cycle_link(request, mode))
        return HTMLResponse(layout.document(frame, "t", "<p>x</p>"))

    app = Starlette(routes=[Route("/", one)], middleware=[Middleware(appearance.ThemeMiddleware)])
    with TestClient(app, base_url="http://testserver") as client:
        dark = client.get("/?theme=dark")
        assert 'data-theme="dark"' in _html_tag(dark.text)
        assert client.cookies["tw_theme"] == "dark"
        cookie = dark.headers["set-cookie"]
        for part in ("tw_theme=dark", "Max-Age=31536000", "Path=/", "SameSite=Lax"):
            assert part in cookie, cookie
        assert "Secure" not in cookie
        kept = client.get("/")
        assert 'data-theme="dark"' in _html_tag(kept.text) and 'data-theme-toggle="light"' in kept.text
        assert 'href="/?theme=light"' in kept.text
        light = client.get("/?theme=light")
        assert 'data-theme="light"' in _html_tag(light.text) and 'data-theme-toggle="auto"' in light.text
        auto = client.get("/?theme=auto")
        assert 'data-theme=' not in _html_tag(auto.text)
        assert client.cookies["tw_theme"] == "auto"
        kept_auto = client.get("/")
        assert 'data-theme=' not in _html_tag(kept_auto.text)
        ignored = client.get("/?theme=neon")
        assert 'data-theme=' not in _html_tag(ignored.text)
    with TestClient(app, base_url="https://testserver") as secure_client:
        secure = secure_client.get("/?theme=dark")
        assert "; Secure" in secure.headers["set-cookie"]


# --- V2-2: day-segmented map legs, three tones, shared-stop days and day filter bar --------------------------

def test_v2_2_example_map_has_three_day_tones_dates_shared_pin_days_and_filter_bar():
    for lang, label in (("zh", "全部"), ("en", "All")):
        frame = pages.Frame(lang=lang, can_sign_in=True, apps=True)
        day = pages.render_example(frame, view="day")
        assert day.count('class="map-day-leg day-tone-0" data-day-date="2027-02-10" data-day-index="0"') == 1
        assert day.count('class="map-day-leg day-tone-1" data-day-date="2027-02-11" data-day-index="1"') == 1
        assert day.count('class="map-day-leg day-tone-2" data-day-date="2027-02-12" data-day-index="2"') == 1
        assert day.count('class="map-day-bridge"') == 2
        assert 'data-pin="a1 c3" data-numbers="1·9" data-days="2027-02-10 2027-02-12"' in day
        assert 'data-pin="a2" data-numbers="2" data-days="2027-02-10"' in day
        assert 'class="map-label" data-days="2027-02-11"' in day
        assert 'class="map-daybar"' in day and f'>{label}</button>' in day
        for date in ("2027-02-10", "2027-02-11", "2027-02-12"):
            assert f'data-day-filter="{date}" aria-pressed="false"' in day
        assert 'data-day-filter="all" aria-pressed="true"' in day
        assert 'class="day-swatch day-tone-0"' in day and 'class="day-swatch day-tone-1"' in day and 'class="day-swatch day-tone-2"' in day
        assert 'data-day-date="2027-02-11"' in day  # stop rows also carry their day date
        route = pages.render_example(frame, view="route")
        assert route.count('class="map-day-leg day-tone-') == 3 and 'class="map-daybar"' in route
    css = layout.stylesheet()
    for wanted in (
        ".map-day-leg.day-tone-0 .map-line{stroke:var(--accent);opacity:1;stroke-width:3.2}",
        ".map-day-leg.day-tone-1 .map-line{stroke:var(--accent);opacity:0.68;stroke-width:2.8;stroke-dasharray:8 4}",
        ".map-day-leg.day-tone-2 .map-line{stroke:var(--ink-2);opacity:0.82;stroke-width:2.4;stroke-dasharray:3 4}",
        ".day-off{opacity:0.14}",
        ".map-day-bridge{fill:none;stroke:var(--muted);stroke-width:1.5;stroke-dasharray:4 5;opacity:0.55}",
    ):
        assert wanted in css, wanted
    script = trip_pages.TRIP_VIEW_SCRIPT
    assert "function applyDay(root,day)" in script and 'dataset.activeDay' in script
    assert 'map-day-bridge' in script and 'day-off' in script and '.day-nav a[href^=' in script
    assert 'data-day-filter' in script


def test_v2_2_synthetic_multi_day_svg_groups_legs_cycles_tones_and_keeps_single_day_return():
    visitor = pages.Frame(lang="en")
    stops = [
        trip_pages.Stop(1, "a", "10:00", False, "A", "", coords=(48.0, 16.0), day_index=0, day_date="2027-02-10"),
        trip_pages.Stop(2, "b", "11:00", False, "B", "", coords=(48.1, 16.1), day_index=0, day_date="2027-02-10"),
        trip_pages.Stop(3, "c", "12:00", False, "C", "", coords=(48.2, 16.2), day_index=1, day_date="2027-02-11"),
        trip_pages.Stop(4, "d", "13:00", False, "D", "", coords=(48.3, 16.3), day_index=2, day_date="2027-02-12"),
        trip_pages.Stop(5, "e", "14:00", False, "E", "", coords=(48.4, 16.4), day_index=3, day_date="2027-02-13"),
    ]
    svg = trip_pages._map_svg(visitor.say, stops)
    assert re.findall(r'class="map-day-leg day-tone-(\d)" data-day-date="([^"]+)" data-day-index="(\d)"', svg) == [
        ("0", "2027-02-10", "0"), ("1", "2027-02-11", "1"), ("2", "2027-02-12", "2"), ("0", "2027-02-13", "3")]
    assert svg.count('class="map-day-bridge"') == 3
    assert 'data-day-filter="2027-02-13"' in svg
    single = [trip_pages.Stop(i, f"k{i}", "12:00", False, "x", "", coords=pair)
              for i, pair in enumerate([(48.0, 16.0), (48.1, 16.1), (48.0, 16.0)], 1)]
    one = trip_pages._map_svg(visitor.say, single)
    assert one.count('class="map-day-leg day-tone-0"') == 1
    route = re.search(r'class="map-line" points="([^"]+)"', one).group(1).split()
    assert len(route) == 3 and route[0] == route[-1]
    assert 'class="map-day-bridge"' not in one and 'class="map-daybar"' not in one


# --- V2-3: compact per-stop map links -----------------------------------------------------------------------

def test_v2_3_single_map_link_sits_in_right_grid_column_and_multi_links_stay_compact():
    frame = pages.Frame(lang="en", can_sign_in=True, apps=True)
    ex = pages.render_example(frame)
    rows = re.findall(r'<li id="stop-([^"]+)"[^>]*>(.*?)</li>', ex)
    assert rows
    for key, inner in rows:
        if 'class="map-links"' in inner:
            # single-map stops place the link as the fourth grid child, outside the .what cell
            assert re.search(r'</span><span class="map-links"><a [^>]+>', inner), (key, inner[-240:])
    css = layout.stylesheet()
    assert ".stops li{position:relative;display:grid;grid-template-columns:28px 3.6em minmax(0,1fr) auto;" in css
    assert ".stops li{grid-template-columns:28px 4em minmax(0,1fr) auto;" in css
    assert ".route-stop{display:grid;grid-template-columns:28px 3.6em minmax(0,1fr) auto;" in css
    assert ".stops li>.map-links,.route-stop>.map-links{grid-column:4;" in css
    assert ".map-links a{display:inline-flex;align-items:center;justify-content:center;min-width:44px;min-height:44px;" in css
    assert ".trip-table .map-links{margin-top:0}" in css
    assert ".day-block{padding:var(--step-3);" in css
    assert ".stops li{position:relative;display:grid;grid-template-columns:28px 3.6em minmax(0,1fr) auto;column-gap:var(--step-3);align-items:start;scroll-margin-top:84px;background:var(--surface);border:0;border-left:4px solid transparent;border-radius:var(--r-control);padding:var(--step-2) var(--step-3);" in css
    multi = trip_pages.Stop(1, "m", "10:00", False, "Two places", "", coords=(48.0, 16.0),
                            maps=(("A", "https://www.google.com/maps/search/?api=1&query=A"),
                                  ("B", "https://www.google.com/maps/search/?api=1&query=B")))
    row = trip_pages.stop_list(frame.say, [multi])
    assert row.count('class="map-links"') == 1
    assert re.search(r'<span class="what">.*<span class="map-links">.*</span></span></li>', row)
    route = trip_pages._route_panel(frame.say, [multi, trip_pages.Stop(
        2, "s", "11:00", False, "One place", "", coords=(48.1, 16.1), maps=(("A", "https://www.google.com/maps/search/?api=1&query=A"),))])
    assert re.search(r'<li id="stop-s" class="route-stop"[^>]*>.*<span class="what">.*</span><span class="map-links">', route)


# --- V2-4: plain HTML flight comparison form, single Python guard and POST /flights/go -------------------------

def test_v2_4_example_flight_section_is_a_plain_html_form_prefilled_from_the_trip():
    zh = pages.render_example(pages.Frame(lang="zh", can_sign_in=True, apps=True))
    assert 'class="flight"' in zh and "查机票比价" in zh
    assert '<form class="flight-form" method="post" action="/flights/go" target="_blank" rel="noopener noreferrer">' in zh
    assert 'name="origin" value=""' in zh and 'placeholder="如 ARN / 北京"' in zh
    assert 'name="dest" value="维也纳" placeholder="城市或三字码"' in zh
    assert 'name="depart" value="2027-02-10"' in zh
    assert 'name="return" value="2027-02-12"' in zh
    assert '<button type="submit" name="provider" value="google" class="btn">Google Flights ↗</button>' in zh
    assert '<button type="submit" name="provider" value="skyscanner" class="btn">Skyscanner ↗</button>' in zh
    assert "免登录打开外部比价页" in zh and "拖进攻略页" in zh
    assert "data-flight-google" not in zh and "data-flight-skyscanner" not in zh
    en = pages.render_example(pages.Frame(lang="en", can_sign_in=True, apps=True))
    assert 'name="dest" value="Vienna"' in en
    assert "Compare flights" in en and "without signing in" in en
    assert not re.search("[\u3400-\u9fff]", en)
    assert "cleanFlightPlace" not in en and "flightUrls" not in en and "updateFlights" not in en


def test_v2_4_flight_compare_url_single_source_iata_paths_and_hardcoded_hosts():
    url = trip_pages.flight_compare_url
    assert url("google", "ARN", "VIE", "2027-02-10", "2027-02-12") == (
        "https://www.google.com/travel/flights?q=Flights+from+ARN+to+VIE+on+2027-02-10+through+2027-02-12")
    assert url("skyscanner", "ARN", "VIE", "2027-02-10", "2027-02-12") == (
        "https://www.skyscanner.net/transport/flights/ARN/VIE/270210/270212/")
    assert "through" not in url("google", "arn", "vie", "2027-02-10", "2027-02-10")
    assert url("skyscanner", "arn", "vie", "2027-02-10", "2027-02-10") == "https://www.skyscanner.net/"
    assert unquote_plus(url("google", "北京", "维也纳", "2027-02-10", "")) == (
        "https://www.google.com/travel/flights?q=Flights from 北京 to 维也纳 on 2027-02-10")
    assert url("skyscanner", "北京", "维也纳", "2027-02-10", "2027-02-12") == "https://www.skyscanner.net/"
    assert url("google", "", "", "2027-02-10", "") == "https://www.google.com/travel/flights"
    assert url("skyscanner", "", "", "2027-02-10", "") == "https://www.skyscanner.net/"
    # Invalid providers fall back to Google; bad or non-ASCII dates never open redirects or paths.
    assert url("https://evil.example", "ARN", "VIE", "2027-02-10", "2027-02-12").startswith(
        "https://www.google.com/travel/flights?q=")
    assert url("google", "ARN", "VIE", "２０２７-０２-１０", "2027-02-12") == (
        "https://www.google.com/travel/flights?q=Flights+from+ARN+to+VIE")
    assert url("skyscanner", "ARN", "VIE", "2027-02-10\r\nX", "2027-02-12") == "https://www.skyscanner.net/"
    plan = {"title": "One day", "start": "2027-02-10", "end": "2027-02-10", "areas": ["Vienna"], "days": []}
    body = trip_pages._flight_section(pages.Frame(lang="en"), plan)
    assert 'name="return" value=""' in body and "through" not in body


def test_v2_4_dirty_title_or_area_with_private_data_never_reaches_flight_form():
    secret_cases = [
        ("Flat door code 4711", "4711"),
        ("公寓门禁码 5842", "5842"),
        ("Trip for lina@example.test", "lina@example.test"),
        ("Call +43 1 234 567890 about trip", "234 567890"),
        ("This is a very long trip title with a full sentence that should never go into a flight query string", "full sentence"),
    ]
    for title, marker in secret_cases:
        for areas in ([], [title], ["Vienna"] if "Vienna" not in title else []):
            plan = {"title": title, "start": "2027-02-10", "end": "2027-02-12", "areas": areas, "days": []}
            detail = _detail(plan, title=title)
            body = pages.render_trip(pages.Frame(lang="en", user_name="Nora", can_sign_in=True, apps=True), detail)
            flight = body[body.index('class="flight"'):]
            assert marker not in unquote(flight), (title, areas)
            assert 'class="flight-form" method="post" action="/flights/go"' in flight
            if areas and areas[0] != "Vienna":
                assert trip_pages._flight_destination(plan) == ""
                assert 'name="dest" value=""' in body
    private = ["Flat door code 4711", "公寓门禁码 5842", "公寓门禁码 58-42", "58-42", "lina@example.test",
               "+43 1 234 567890", "+46 70 123 4567", "+４６ ７０ １２３ ４５６７", "+٤٦ ٧٠ ١٢٣ ٤٥٦٧",
               "５８４２", "A" * 41, "a sentence. another", "hello\nworld", "Oslo, Bergen",
               "wifi code", "lockbox 9", "otp 1234", "https://evil.example/x", "Booking code QXZLKP",
               "确认码 ABC123", "PIN 123", "房间号 802", "公寓门禁码 5842", "这是带句号超长整句，不要带出去。"]
    for dirty in private:
        assert trip_pages._safe_flight_place(dirty) == "", dirty
    for good in ("St. Louis", "Mt. Fuji", "Ste. Marie", "Oslo", "München", "北京", "ARN", "VIE", "Vienna"):
        assert trip_pages._safe_flight_place(good) == good, good
    for area in ("公寓门禁码 58-42", "+４６ ７０ １２３ ４５６７", "+٤٦ ٧٠ ١٢٣ ٤٥٦٧"):
        for title in (area, "January"):
            plan = {"title": title, "start": "2027-01-11", "end": "2027-01-14", "areas": [area], "days": []}
            body = pages.render_trip(pages.Frame(lang="en", user_name="Nora", can_sign_in=True, apps=True), _detail(plan))
            flight = body[body.index('class="flight"'):]
            assert area not in unquote(flight), (area, title)
            if title == area:
                assert 'name="dest" value=""' in body
            else:
                assert 'name="dest" value="January"' in body
    st = pages.render_trip(pages.Frame(lang="en", user_name="Nora", can_sign_in=True, apps=True),
                           _detail({"title": "January", "start": "2027-01-11", "end": "2027-01-14", "areas": ["St. Louis"], "days": []}))
    assert 'name="dest" value="St. Louis"' in st
    # A clean title still gives a safe prefill, and a safe day area beats the title.
    assert trip_pages._flight_destination({"title": "维也纳三日", "areas": [], "days": []}) == "维也纳"
    assert trip_pages._flight_destination({"title": "Three days in Vienna", "areas": [], "days": []}) == "Vienna"
    area_plan = {"title": "Flat door code 4711", "start": "2027-02-10", "end": "", "areas": [],
                 "days": [{"date": "2027-02-10", "area": "Vienna"}]}
    assert trip_pages._flight_destination(area_plan) == "Vienna"


def test_v2_4_post_flights_go_returns_303_headers_and_blocks_cross_site_and_private(tmp_path, monkeypatch):
    from tripwright.platform.cloud_server import build_staging_app_from_env
    from tripwright.platform.hosting import create_cloud_app

    for name in ("TRIPWRIGHT_WORKSPACE_TRIP_DIR", "TRIPWRIGHT_SITE_PASSCODE_FILE", "TRIPWRIGHT_SITE_PASSCODE", "TRIPWRIGHT_DATABASE_URL"):
        monkeypatch.delenv(name, raising=False)
    origin = "http://127.0.0.1:18794"
    for name, value in {"HOST": "127.0.0.1", "PORT": "18794", "PUBLIC_ORIGIN": origin, "DATA_DIR": str(tmp_path / "data"),
                        "UNIFIED_WORKSPACE": "1", "ENABLE_LOCAL_TEST_AUTH": "1"}.items():
        monkeypatch.setenv(f"TRIPWRIGHT_{name}", value)
    app = build_staging_app_from_env()
    with TestClient(app, base_url=origin, headers={"Accept": "text/html", "Origin": origin}) as client:
        google = client.post("/flights/go", data={"provider": "google", "origin": "ARN", "dest": "VIE",
                                                  "depart": "2027-02-10", "return": "2027-02-12"}, follow_redirects=False)
        assert google.status_code == 303, google.text
        assert google.headers["location"] == (
            "https://www.google.com/travel/flights?q=Flights+from+ARN+to+VIE+on+2027-02-10+through+2027-02-12")
        assert google.headers["referrer-policy"] == "no-referrer"
        assert google.headers["cache-control"] == "no-store"
        assert google.headers["x-robots-tag"] == "noindex, nofollow"
        sky = client.post("/flights/go", data={"provider": "skyscanner", "origin": "ARN", "dest": "VIE",
                                               "depart": "2027-02-10", "return": "2027-02-12"}, follow_redirects=False)
        assert sky.status_code == 303
        assert sky.headers["location"] == "https://www.skyscanner.net/transport/flights/ARN/VIE/270210/270212/"
        # Signed-in same-origin browser POST is allowed too.
        start = client.post("/auth/oauth/dev_local/start", data={"account_id": "lina", "display_name": "Lina", "next": "/"},
                            follow_redirects=False)
        assert client.get(start.headers["location"], follow_redirects=False).status_code == 303
        made = client.post("/api/v1/trips", json={"title": "January", "trip_id": "jan-post",
                                                  "start": "2027-01-11", "end": "2027-01-14", "areas": ["Vienna"]})
        assert made.status_code == 201, made.text
        signed = client.post("/flights/go", data={"provider": "google", "origin": "ARN", "dest": "Vienna",
                                                  "depart": "2027-01-11", "return": "2027-01-14"}, follow_redirects=False)
        assert signed.status_code == 303 and signed.headers["referrer-policy"] == "no-referrer"
        # Cross-site POST is refused with 403.
        cross_origin = client.post("/flights/go", data={"provider": "google", "dest": "Vienna"},
                                   headers={"Origin": "https://evil.example"}, follow_redirects=False)
        assert cross_origin.status_code == 403
        cross_site = client.post("/flights/go", data={"provider": "google", "dest": "Vienna"},
                                 headers={"Sec-Fetch-Site": "cross-site"}, follow_redirects=False)
        assert cross_site.status_code == 403
        # The full 12 private samples never enter Location, and open redirects are impossible.
        private = ["公寓门禁码 5842", "公寓门禁码 58-42", "+46 70 123 4567", "+４６ ７０ １２３ ４５６７",
                   "+٤٦ ٧٠ ١٢٣ ٤٥٦٧", "Booking code QXZLKP", "确认码 ABC123", "PIN 123", "房间号 802",
                   "alice@example.com", "https://evil.example", "这是带句号超长整句，不要带出去。"]
        import unicodedata
        for secret in private:
            resp = client.post("/flights/go", data={"provider": "google", "origin": "ARN", "dest": secret,
                                                    "depart": "2027-01-11", "return": "2027-01-14"}, follow_redirects=False)
            assert resp.status_code == 303
            loc = unquote_plus(resp.headers["location"])
            assert secret not in loc and unicodedata.normalize("NFKC", secret) not in loc, (secret, loc)
            assert "evil.example" not in resp.headers["location"]
        for provider in ("https://evil.example", "javascript:alert(1)", ""):
            resp = client.post("/flights/go", data={"provider": provider, "origin": "ARN", "dest": "VIE",
                                                    "depart": "2027-02-10", "return": "2027-02-12"}, follow_redirects=False)
            assert resp.status_code == 303
            assert resp.headers["location"].startswith("https://www.google.com/travel/flights")
        bad_date = client.post("/flights/go", data={"provider": "skyscanner", "origin": "ARN", "dest": "VIE",
                                                    "depart": "２０２７-０２-１０", "return": "2027-02-12"}, follow_redirects=False)
        assert bad_date.headers["location"] == "https://www.skyscanner.net/"

    # Independent/non-OAuth mount without oauth_login still serves the same hardcoded redirect.
    with TestClient(create_cloud_app(), base_url="http://testserver") as standalone:
        resp = standalone.post("/flights/go", data={"provider": "google", "origin": "Stockholm", "dest": "St. Louis",
                                                    "depart": "2027-02-10", "return": "2027-02-12"}, follow_redirects=False)
        assert resp.status_code == 303
        assert unquote_plus(resp.headers["location"]) == (
            "https://www.google.com/travel/flights?q=Flights from Stockholm to St. Louis on 2027-02-10 through 2027-02-12")
        assert resp.headers["referrer-policy"] == "no-referrer" and resp.headers["cache-control"] == "no-store"
        for headers in ({"Origin": "https://else.example", "Sec-Fetch-Site": "cross-site"},
                        {"Sec-Fetch-Site": "cross-site"}, {"Origin": "https://else.example"}):
            refused = standalone.post("/flights/go", data={"provider": "google", "dest": "Vienna"},
                                      headers=headers, follow_redirects=False)
            assert refused.status_code == 403, (headers, refused.status_code, refused.text)
        same = standalone.post("/flights/go", data={"provider": "google", "dest": "Vienna"},
                               headers={"Origin": "http://testserver"}, follow_redirects=False)
        assert same.status_code == 303 and same.headers["location"].startswith("https://www.google.com/travel/flights")


def test_v2_5_strict_zero_radius_roles_and_900_breakpoint_alignment():
    from pathlib import Path
    css = layout.stylesheet()
    site_css = Path(layout.__file__).with_name("site.css").read_text(encoding="utf-8")
    theme_css = (Path(layout.__file__).parents[2] / "site" / "themes" / "fieldguide" / "theme.css").read_text(encoding="utf-8")

    def rule_in(text: str, selector: str) -> str:
        match = re.search(r"(?:^|\n)" + re.escape(selector) + r"\{[^}]*\}", text)
        assert match, selector
        return match.group(0)

    for file_text, selector in ((theme_css, ".btn"), (theme_css, ".lang"),
                                (site_css, ".view-tabs"), (site_css, ".theme-toggle"),
                                (site_css, ".day-nav a"), (site_css, ".map-day-btn"),
                                (site_css, ".stops li"), (site_css, ".route-stop"),
                                (site_css, ".chip")):
        assert "border-radius:var(--r-control)" in rule_in(file_text, selector), selector
    assert "border-radius:var(--r-control)" in rule_in(site_css, "input,select,textarea")
    for selector in (".map-frame", ".trip-map-panel", ".map-credit"):
        assert "border-radius:var(--r-panel)" in rule_in(site_css, selector), selector
    assert "@media(min-width:901px){" in site_css and "@media(max-width:900px){" in site_css
    assert "@media(min-width:900px){" not in site_css


def test_v2_5_no_client_flight_copy_stop_numbers_and_mobile_table_css():
    script = trip_pages.TRIP_VIEW_SCRIPT
    for forbidden in ("cleanFlightPlace", "flightUrls", "updateFlights", "data-flight"):
        assert forbidden not in script, forbidden
    assert "selectedNumbers" in script and "dataset.stopNumber" in script
    assert "selectedTemplateMany" in script
    frame = pages.Frame(lang="en", can_sign_in=True, apps=True)
    ex = pages.render_example(frame)
    assert re.search(r'<li id="stop-a1" data-stop-key="a1" data-stop-number="1"', ex)
    assert 'data-selected-template-many="Selected: stops {n}"' in ex
    route = pages.render_example(frame, view="route")
    assert re.search(r'<li id="stop-a1" class="route-stop" data-route-stop="a1" data-number="1" data-stop-number="1"', route)
    table_ex = pages.render_example(frame, view="table")
    table_rows = re.findall(r'<tr id="stop-[^"]+"[^>]*>', table_ex)
    assert table_rows and all("data-stop-number=" in row for row in table_rows)
    assert re.search(r'<tr id="stop-a1" data-stop="a1" data-stop-number="1" data-day-date="2027-02-10"', table_ex)
    own_plan = {"title": "Vienna", "start": "2027-02-10", "end": "2027-02-12", "areas": ["Vienna"],
                "places": [{"id": "p", "name": "Vienna", "coords": [48.2, 16.3]}], "people": [],
                "days": [{"date": "2027-02-10", "title": "Day", "area": "Vienna",
                          "plans": [{"tracks": [{"subject": [], "blocks": [
                              {"id": "own1", "start": "10:00", "kind": "visit", "text": "Walk", "place": "p"}]}]}]}]}
    own_table = pages.render_trip(frame, _detail(own_plan), view="table")
    assert re.search(r'<tr id="stop-own1"[^>]*data-stop-number="1"', own_table)
    css = layout.stylesheet()
    assert ".table-scroll table{min-width:520px}" in css
    assert "@media(max-width:760px){" in css and ".table-scroll table,.trip-table{min-width:0}" in css
    assert ".trip-table{min-width:520px}" not in css
    # A trip without stops still carries the plain flight form (no client flight script needed).
    plan = {"title": "Vienna", "start": "2027-02-10", "end": "2027-02-12", "areas": ["Vienna"], "places": [], "people": [], "days": []}
    body = pages.render_trip(pages.Frame(lang="en", user_name="Nora", can_sign_in=True, apps=True), _detail(plan))
    assert 'class="flight-form" method="post" action="/flights/go"' in body


# --- Round 4: 7 groups from judge 2 (layout, appearance links, day state, readability, wrap, flight guard) ----------

def test_r4_route_page_and_home_excerpt_have_left_list_right_map_structure_and_desktop_css():
    css = layout.stylesheet()
    route = pages.render_example(pages.Frame(lang="zh", can_sign_in=True, apps=True), view="route")
    assert route.count('class="route-map') == 1 and 'data-map-panel' not in route
    assert 'class="split route-split"' in route and 'class="split with-map"' not in route
    assert 'class="route-inner route-full"' in route and 'class="route-side"' in route and 'class="map-wrap"' in route
    assert route.index('class="route-side"') < route.index('class="map-wrap"')
    home = pages.render_home(pages.Frame(lang="zh", can_sign_in=True, apps=True), one_sentence=True)
    assert "<script" not in home
    flow_start = home.index('class="excerpt-flow"')
    assert 'class="preview home-preview"' in home[flow_start:home.index('</section>', flow_start)]
    assert ".hero{grid-template-columns:minmax(0,1fr);align-items:start;gap:var(--step-5);padding:var(--step-6) 0}" in css
    assert ".excerpt-body{grid-template-columns:minmax(0,44fr) minmax(0,56fr);grid-template-areas:\"flow map\";align-items:start;column-gap:var(--step-5);row-gap:var(--step-4)}" in css
    assert ".route-full{grid-template-columns:minmax(0,44fr) minmax(0,56fr);grid-template-areas:\"list map\";gap:var(--step-5);align-items:start}" in css
    assert ".split.route-split{grid-template-columns:minmax(0,1fr);row-gap:var(--step-5)}" in css
    assert ".route-full .map-wrap{position:sticky;top:84px}" in css


def test_r4_login_and_owned_trip_appearance_and_language_links_keep_next_and_view(tmp_path, monkeypatch):
    from tripwright.platform.cloud_server import build_staging_app_from_env
    for name in ("TRIPWRIGHT_WORKSPACE_TRIP_DIR", "TRIPWRIGHT_SITE_PASSCODE_FILE", "TRIPWRIGHT_SITE_PASSCODE", "TRIPWRIGHT_DATABASE_URL"):
        monkeypatch.delenv(name, raising=False)
    origin = "http://127.0.0.1:18790"
    for name, value in {"HOST": "127.0.0.1", "PORT": "18790", "PUBLIC_ORIGIN": origin, "DATA_DIR": str(tmp_path),
                        "UNIFIED_WORKSPACE": "1", "ENABLE_LOCAL_TEST_AUTH": "1"}.items():
        monkeypatch.setenv(f"TRIPWRIGHT_{name}", value)
    app = build_staging_app_from_env()
    with TestClient(app, base_url=origin, headers={"Accept": "text/html", "Origin": origin}) as client:
        login = client.get("/auth/login?lang=en&next=%2Faccount&theme=dark")
        assert 'data-theme="dark"' in _html_tag(login.text)
        href = unescape(re.search(r'class="theme-toggle" href="([^"]+)"', login.text).group(1))
        parts = urlsplit(href)
        assert parts.path == "/auth/login"
        qs = parse_qs(parts.query)
        assert qs["next"] == ["/account"] and qs["lang"] == ["en"] and qs["theme"] == ["light"]
        start = client.post("/auth/oauth/dev_local/start", data={"account_id": "lina", "display_name": "Lina", "next": "/"},
                            follow_redirects=False)
        assert client.get(start.headers["location"], follow_redirects=False).status_code == 303
        made = client.post("/api/v1/trips", json={"title": "Vienna", "trip_id": "vienna-r4",
                                                  "start": "2027-02-10", "end": "2027-02-12", "areas": ["Vienna"]})
        assert made.status_code == 201, made.text
        added = client.post("/api/v1/trips/vienna-r4/ai-edit",
                            json={"day_date": "2027-02-10", "block_start": "10:00", "add_block_text": "Walk", "add_block_place": "Vienna"})
        assert added.status_code == 200, added.text
        for view, suffix in (("table", "/table"), ("route", "/route")):
            page_html = client.get(f"/trips/vienna-r4{suffix}?lang=en&theme=dark").text
            href = unescape(re.search(r'class="theme-toggle" href="([^"]+)"', page_html).group(1))
            parts = urlsplit(href)
            assert parts.path == f"/trips/vienna-r4{suffix}", (view, href)
            qs = parse_qs(parts.query)
            assert qs["lang"] == ["en"] and qs["theme"] == ["light"], (view, qs)
            lang_href = unescape(re.search(r'<a href="([^"]+)" hreflang="zh-CN"', page_html).group(1))
            assert urlsplit(lang_href).path == f"/trips/vienna-r4{suffix}", (view, lang_href)
            assert f'data-view-panel="{view}"' in page_html


def test_r4_day_state_script_scroll_margins_and_route_list_not_dimmed():
    script = trip_pages.TRIP_VIEW_SCRIPT
    assert "function mapScope(root)" in script and 'root.querySelector(".map-frame")' in script
    assert 'scope.querySelectorAll("[data-day-date]")' in script
    assert "function matchingStops(keys,day)" in script and "findStop(keys,active)" in script
    assert "days.length===1" in script and "cur===day?\"\":day" in script
    assert "scrollToDayHeading(day)" in script and "topBarBottom()" in script
    css = layout.stylesheet()
    assert ".route-stops .route-stop.day-off{opacity:1}" in css
    assert "scroll-margin-top:84px" in css and "scroll-margin-top:128px" in css
    assert ".day-block,.stops li,.route-stop{scroll-margin-top:128px}" in css


def test_r4_multi_place_links_wrap_inside_touch_targets_and_table():
    css = layout.stylesheet()
    assert ".map-links a{display:inline-flex;align-items:center;justify-content:center;min-width:44px;min-height:44px;" in css
    assert "white-space:nowrap" in css
    assert ".stops .what>.map-links a,.route-stop .what>.map-links a,.trip-table .map-links a{white-space:normal;overflow-wrap:anywhere;word-break:break-word;max-width:100%;justify-content:flex-start;text-align:left}" in css
    assert ".stops .what>.map-links,.route-stop .what>.map-links,.trip-table .map-links{max-width:100%;min-width:0}" in css
    frame = pages.Frame(lang="en", can_sign_in=True, apps=True)
    long_a = "Berlin Brandenburg Airport Terminal One Railway Station"
    long_b = "Berlin Hauptbahnhof"
    stop = trip_pages.Stop(1, "a", "10:00", False, "Arrive", "", coords=(52.36, 13.50),
                           maps=((long_a, "https://www.google.com/maps/search/?api=1&query=a"),
                                 (long_b, "https://www.google.com/maps/search/?api=1&query=b")))
    row = trip_pages.stop_list(frame.say, [stop])
    assert f'<span class="map-links">{frame.say("trip.map.several")}' in row
    assert long_a in row and long_b in row
