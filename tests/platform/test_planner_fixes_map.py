"""Map queries hold only clean, short place names and cities."""
from __future__ import annotations

import sqlite3

from plan_fakes import chart, planning  # noqa: F401
from test_guides import settled, until
from test_planner import Traveler, ended, press, ready, trip, boot  # noqa: F401

from tripwright.platform.planner.places import PlaceBook


def test_map_queries_hold_only_clean_short_places(boot, planning, chart, tmp_path):  # noqa: F811
    long_name = "A very long place name " + "x" * 90
    sentence = "We walked to the old mill yesterday and it was nice."
    with boot() as client:
        who = Traveler(client, "lea")
        who.make("sea")
        text = "* The old mill / Example Bay, door code 4711 / sight\n* " + long_name + " / Example Bay / sight\n* " + sentence + " / Example Bay / sight"
        assert who.browser.post("/api/v1/trips/sea/guides/text", json={"text": text}).status_code == 201
        settled(who)
        until(lambda: not client.app.state.planner.places.next(), seconds=5)
        assert not any("4711" in asked for asked in chart.asked)
        assert not any("very long" in asked for asked in chart.asked)
        assert not any("yesterday" in asked for asked in chart.asked)
        press(who)
        assert ended(who)["state"] == "done"
        checks = [check["question"] for check in trip(who)["pending_checks"]]
        assert any("4711" in line or "map" in line for line in checks)
    with sqlite3.connect(tmp_path / "site" / "places.sqlite") as db:
        assert not db.execute("SELECT 1 FROM places WHERE city LIKE '%4711%' OR name LIKE '%very long%' OR name LIKE '%yesterday%'").fetchone()
        db.execute("INSERT INTO places (name, city, state, changed_at) VALUES ('', 'example bay, door code 4711', 'found', 1)")
        db.execute("INSERT INTO places (name, city, state, changed_at) VALUES ('old mill', 'example bay', 'found', 1)")
        db.commit()
    book = PlaceBook(tmp_path / "site")
    book.close()
    with sqlite3.connect(tmp_path / "site" / "places.sqlite") as db:
        kept = db.execute("SELECT name, city FROM places").fetchall()
    assert ("", "example bay, door code 4711") not in kept and ("old mill", "example bay") in kept


def test_making_a_trip_checks_the_time_zone_only_for_an_allowed_area(boot, planning, chart):  # noqa: F811
    with boot() as client:
        who = Traveler(client, "lea")
        who.make("sea", areas=["Example Bay, door code 4711", "Example Bay"])
        assert not any("4711" in asked for asked in chart.asked)
        assert "Example Bay" in chart.asked


def test_loose_door_codes_in_an_area_or_place_never_reach_the_map(boot, planning, chart):  # noqa: F811
    with boot() as client:
        who = Traveler(client, "lea")
        who.make("sea", areas=["海湾民宿 门禁 4711#", "Example Bay portkod 4711"])
        assert not any("4711" in asked for asked in chart.asked)
    chart.asked.clear()
    with boot() as client:
        who = Traveler(client, "tom")
        who.make("sea")
        text = "* 海湾民宿 门禁 4711# / Example Bay / sight\n* Example Bay portkod 4711 / Example Bay / sight"
        assert who.browser.post("/api/v1/trips/sea/guides/text", json={"text": text}).status_code == 201
        settled(who)
        until(lambda: not client.app.state.planner.places.next(), seconds=5)
        assert not any("4711" in asked for asked in chart.asked)
