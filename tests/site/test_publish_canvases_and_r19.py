"""Committed public pages and home essentials, using a local bare remote and fictional data."""
import json
import subprocess
from types import SimpleNamespace

import pytest

from test_extra_links import NOW, PAGES_BASE, plan_2027, remote_files, sample_log, trip_repo_2027
from tripwright import canvases
from tripwright.genui.bridge import handle_commit, handle_state
from tripwright.genui.compiler import compile_pagedoc
from tripwright.site.publish import PublishError, connect, connection_file, publish, write_json
from tripwright.site.share import Rules, ShareBlocked, Words, _essentials_view, share_site
from tripwright.storage import Store


def canvas(slug, *, body="Walk to the lake", kind="topic", pin=True, **changes):
    trip = plan_2027()["id"]
    page = compile_pagedoc(dict(slug=slug, title=slug.title(), kind=kind, pin_nav=pin,
                                blocks=[dict(type="markdown_note", body=body)]), {}, trip_id=trip)
    rec = dict(id=f"cv:{trip}:{slug}", record_kind="live", trip_id=trip, status="active", public_share=True,
               slug=slug, title=page.title, kind=kind, pin_nav=pin, placement=page.placement,
               spec_hash=page.spec_hash, spec=page.render_ir)
    return dict(rec, **changes)


@pytest.fixture
def site(tmp_path):
    plan = plan_2027()
    links = [dict(slug="food", title_zh="重复", title_en="Duplicate", href="../other/"),
             dict(slug="duplicate", title_zh="重复", title_en="Duplicate", href="./food.html"),
             dict(slug="boats", title_zh="船期", title_en="Boats", href="../boats/#times"),
             dict(slug="invalid", title_zh="无效", title_en="Invalid", href="javascript:alert(1)")]
    root = trip_repo_2027(tmp_path / "trip", plan, share=dict(publish=True, path="lake", log=sample_log(), extra_links=links))
    bare = tmp_path / "public.git"
    subprocess.run(["git", "init", "-q", "--bare", "-b", "main", str(bare)], check=True)
    data = tmp_path / "data"
    connect(data, str(bare))
    config = connection_file(data)
    write_json(config, dict(json.loads(config.read_text()), pages_url=PAGES_BASE))
    store = Store(root / ".tripwright/state.sqlite")

    def commit(owner, draft_id, *args, **kwargs):
        canvases.save(store, owner, dict(id=draft_id), 1)  # what versions.commit does with a version's pages
        return dict(number=1)

    service = SimpleNamespace(
        store=store, versions=SimpleNamespace(current=lambda owner: dict(plan=plan, number=1)),
        current_trip=lambda owner: plan["id"], clock=lambda owner: NOW, bound=lambda owner: None,
        state=lambda *args: {},
        commit=commit,
    )
    try:
        yield service, bare, lambda: publish(root, data_dir=data, store=store, now=NOW)
    finally:
        store.close()


def assert_pending(page):
    assert page["pending_publish"] and not page["published"]
    assert page["url"] is None and not page["nav_mounted"]


def test_public_canvases_publish_and_receipts_follow_live_hash(site):
    svc, bare, publish_trip = site
    store = svc.store
    for rec in (canvas("food", record_kind="draft", id="draft-food", status="staged", draft_id="food-v1"),
                canvas("costs", kind="module"), canvas("quiet", pin=False), canvas("secret", public_share=False),
                canvas("archive", record_kind="history"), canvas("staged", record_kind="draft"),
                canvas("deleted", status="deleted"), canvas("other", trip_id="other-trip")):
        store.put("canvases", "local", rec)
    store.put("canvases", "another", canvas("unrelated"))
    store.put("pending_checks", "local", dict(id="check", status="open", resolver="agent", question="Check ferries"))
    committed = handle_commit(svc, "local", "food-v1")
    assert_pending(next(p for p in committed["page"]["subpages"] if p["slug"] == "food"))
    result = publish_trip()
    assert result["subpages"] == store.get("share", "local", svc.current_trip("local"))["subpages"]
    published = {p["slug"]: p for p in result["subpages"]}
    assert published.keys() == {"costs", "food", "quiet"}
    assert {link["slug"] for link in result["skipped_links"]} == {"food", "duplicate", "invalid"}
    for slug, page in published.items():
        assert page["published"] and page["spec_hash"]
        assert page["nav_mounted"] == (slug != "quiet")
        assert page["href"] == f"{slug}.html" and page["url"] == f"{PAGES_BASE}lake/{slug}.html"
    files = remote_files(bare)
    assert {name[5:] for name in files if name.startswith("lake/") and name.endswith(".html")} == {
        "index.html", "2027-05-14.html", "2027-05-15.html", "log.html", "food.html", "costs.html", "quiet.html",
    }
    for name in ("index", "2027-05-14", "log", "costs", "food", "quiet"):
        page = files[f"lake/{name}.html"]
        nav = page.split("<nav", 1)[1].split("</nav>", 1)[0]
        assert nav.index('href="costs.html"') < nav.index('href="food.html"') < nav.index('href="../boats/#times"')
        assert nav.count('href="food.html"') == 1
        assert all(text not in nav for text in ("quiet.html", "Duplicate", "javascript:"))
    island = files["lake/food.html"]
    assert 'data-tw-island="food"' in island and "Walk to the lake" in island
    for href in ("index.html", "index.html#days", "log.html", "index.html#pending"):
        assert f'href="{href}"' in island
    home = files["lake/index.html"]
    assert home.count('href="food.html"') == 2 and home.index('id="extra-links"') < home.index('id="pending"')

    for items in (handle_state(svc, "local", "canvases")["subpages"], handle_state(svc, "local", "sync")["page"]["subpages"],
                  handle_commit(svc, "local", "unrelated")["page"]["subpages"]):
        by_slug = {p["slug"]: p for p in items}
        assert_pending(by_slug["secret"])
        for slug, receipt in published.items():
            entry = by_slug[slug]
            assert entry["published"] and not entry["pending_publish"]
            assert entry["nav_mounted"] == receipt["nav_mounted"] and entry["url"] == receipt["url"]
    store.put("canvases", "local", canvas("food", body="New meal plan"))
    current = handle_state(svc, "local", "sync")["page"]["subpages"]
    assert_pending(next(p for p in current if p["slug"] == "food"))
    assert next(p for p in current if p["slug"] == "costs")["published"]
    publish_trip()
    assert "New meal plan" in remote_files(bare)["lake/food.html"]


def test_privacy_in_unpinned_canvas_preserves_previous_site_and_invalidates_receipt(site):
    svc, bare, publish_trip = site
    svc.store.put("canvases", "local", canvas("guide"))
    publish_trip()
    before = remote_files(bare)
    # The trip's private booking reference is known only at publication time.
    svc.store.put("canvases", "local", canvas("quiet", body="Note 7788990011", pin=False))
    with pytest.raises(ShareBlocked) as exc:
        publish_trip()
    assert "quiet.html" in str(exc.value) and "7788990011" not in str(exc.value)
    assert remote_files(bare) == before
    assert svc.store.get("share", "local", svc.current_trip("local"))["status"] == "blocked"
    for entry in handle_state(svc, "local", "canvases")["subpages"]:
        assert_pending(entry)


def test_no_public_canvas_preserves_templates_and_clears_old_receipts(site):
    svc, bare, publish_trip = site
    svc.store.put("canvases", "local", canvas("food", public_share=False))
    assert publish_trip()["subpages"] == []
    before = remote_files(bare)
    svc.store.put("canvases", "local", canvas("food"))
    assert publish_trip()["subpages"]
    svc.store.put("canvases", "local", canvas("food", status="deleted"))
    assert publish_trip()["subpages"] == []
    assert remote_files(bare) == before
    svc.store.put("canvases", "local", canvas("index"))
    with pytest.raises(PublishError):
        publish_trip()
    assert remote_files(bare) == before


def test_home_essentials_show_tasks_and_last_day_transport_only(tmp_path):
    plan = plan_2027()
    assert _essentials_view(plan, Words(Rules.of(plan), None)) == ([], [])
    plan["bookings"].extend([
        dict(what="Klara Beispiel 的船票", status="to_buy", due="2027-05-10", date="2027-05-14",
             why_now="周末限量", confirmation_number="FX20300714A", reference="FAKE1234", ticket_number="TKT56789"),
        dict(what="北站到湖城", date="2027-05-15", kind="train", departure_time="16:20", status="confirmed", pnr="AB27XZ"),
        dict(what="已购门票", status="bought"), dict(what="取消的车票", kind="train", date="2027-05-15", status="cancelled"),
    ])
    plan["days"][0]["anchors"] = [dict(time="10:00", text="去程火车")]
    plan["days"][-1]["anchors"] = [
        dict(time="09:00", text="Breakfast"), dict(time="15:40", text="回程列车", latest_departure="14:55", buffer_minutes=15),
        dict(time="18:45", kind="transport", text="Shuttle", travel_minutes=30, buffer_minutes=20),
    ]
    out = tmp_path / "site"
    link = dict(slug="boats", title_zh="船期", title_en="Boats", href="../boats/")
    share_site(plan, out, extras=dict(extra_links=[link]), redact=True, now=NOW)
    home = (out / "index.html").read_text()
    assert home.index('id="days"') < home.index('id="essentials"') < home.index('id="extra-links"')
    section = home.split('id="essentials"', 1)[1].split("</section>", 1)[0]
    for text in ("船票", "2027-05-10", "周末限量", "2027-05-15", "回程列车", "15:40", "14:55", "15", "北站到湖城",
                 "16:20", "Shuttle", "17:55", "旅伴 A"):
        assert text in section
    for text in ("Klara", "FX20300714A", "FAKE1234", "TKT56789", "AB27XZ", "已购门票", "取消的车票", "去程火车", "Breakfast"):
        assert text not in home


@pytest.mark.parametrize("key,value", [("what", "订单号 FX20300714A"), ("why_now", "Passport: Q12345678")])
def test_unsafe_essential_blocks_whole_build(tmp_path, key, value):
    plan = plan_2027()
    site = tmp_path / "site"
    share_site(plan, site, now=NOW)
    previous = (site / "index.html").read_bytes()
    item = dict(what="Museum entry", status="needed")
    item[key] = value
    plan["bookings"].append(item)
    with pytest.raises(ShareBlocked) as exc:
        share_site(plan, site, now=NOW)
    assert "index.html" in str(exc.value) and value not in str(exc.value)
    assert (site / "index.html").read_bytes() == previous
