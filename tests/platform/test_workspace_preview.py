from __future__ import annotations

import json
import secrets

import pytest
import yaml
from starlette.testclient import TestClient

from tripwright.genui.schema import SLUG_RE
from tripwright.platform.cloud_server import build_staging_app_from_env
from tripwright.platform.copy_bridge import CopyBridge
from tripwright.platform.hosting import ShortLinkRegistry
from tripwright.platform.workspace_preview import load_workspace_preview, sanitize_private_text
from tripwright.ports.storage import open_store
from tripwright.site.privacy import PUBLIC_BLOCKS, REDACTED_BLOCKS, Policy, scan_text


def write(root, path, data):
    dest = root / path
    dest.parent.mkdir(parents=True, exist_ok=True)
    dest.write_text(yaml.safe_dump(data, allow_unicode=True))


@pytest.fixture
def workspace(tmp_path):
    root = tmp_path / "source"
    write(root, "trip.yaml", dict(id="fiction", title="云朵岛行程", people=["a", "b"], start="2031-02-01", end="2031-02-02"))
    write(root, "plan/places.yaml", [
        dict(id="home", kind="lodging", name="云巷秘密门牌", address="星星街九号", price={"night": "999 EUR"}),
        dict(id="park", name="月光公园", kind="park", hours="10:00–16:30", hours_source={"evidence_id": "hours"},
             price={"adult": "12.30 EUR", "student": "€7.50"}, checked="2031-01-01",
             links=["https://park.example/path?affiliate=" + "a" * 64]),
        dict(id="rent", kind="rental", name="云朵租赁", price={"helmet_day": "€3"}, checked="2031-01-02"),
    ])
    write(root, "plan/bookings.yaml", [
        dict(id="bus", status="to_buy", date="2031-02-02", what="巴士 FR3655 订单号 ZZZ777",
             fares=[dict(currency="EUR", amount_per_person=4.5), dict(currency="CAD", amount_per_person=12)]),
    ])
    write(root, "plan/days/b.yaml", dict(date="2031-02-02", title="返程", anchors=[dict(text="出发 W61234")]))
    write(root, "plan/days/a.yaml", dict(date="2031-02-01", title="散步 €12.30", plans=[dict(tracks=[dict(blocks=[
        dict(id="door", place="home", text="私人标记"),
        dict(id="walk", place="park", text="公园散步 12欧元 user@fake.example", start="10:00"),
    ])])]))
    write(root, "ledger/items/one.yaml", dict(kind="constraint", text="散步后休息", status="active", block_ids=["walk"]))
    write(root, "ledger/items/two.yaml", dict(kind="rule", text="工具禁用词", status="active"))
    write(root, "ledger/items/three.yaml", dict(kind="goal", text="星星街九号等车", status="active"))
    write(root, "ledger/checks/a.yaml", dict(question="周末开放吗", status="open", block_id="walk"))
    write(root, "evidence/web/hours.yaml", dict(id="hours", place_id="park", type="opening_hours",
                                             claim="十点开放", counts_as_checked=True))
    write(root, "evidence/web/fare.yaml", dict(id="price", place_id="park", type="fare", claim="门票 €12.30",
                                            source="园方通告", counts_as_checked=True))
    write(root, "evidence/raw/skip.yaml", dict(id="raw", claim="隐私标记"))
    return root


def test_sanitize():
    sample = ("飞往云朵岛 FR3655 W61234 12:45 user@fake.example +44 7700 900123 "
              "预订号 ZZZ777 护照 P1234567 4111 1111 1111 1111 "
              "https://fake.example/tracking?key=" + "a" * 200)
    clean = sanitize_private_text(sample)
    assert "云朵岛" in clean and "12:45" in clean and "[航班已隐去]" in clean
    assert "fake.example" not in clean and "ZZZ777" not in clean
    for blocks in (PUBLIC_BLOCKS, REDACTED_BLOCKS):
        assert not scan_text(clean, Policy(blocks=blocks))


def test_contextual_preview_text(workspace):
    from tripwright.platform.workspace_source import WorkspaceSource

    assert sanitize_private_text("雪镜 AB12；机场 AB12") == "雪镜 [代号已略];机场 [航班已隐去]"
    assert sanitize_private_text("计算器: https://calc.example/path") == "计算器"
    source = WorkspaceSource(workspace)
    assert source.clean("前往 Blue Mountain Trail", 13) == "前往 Blue…"
    assert source.clean("前往公园（Blue Mountain Trail）", 14) == "前往公园…"
    assert source.clean("集合 (old (new) extended phrase)", 20) == "集合…"


def test_daily_ticket_uses_plan_and_fare_tokens(workspace, tmp_path):
    write(workspace, "plan/places.yaml", [
        dict(id="park", name="云朵公园", checked="2031-01-01",
             price={"beginner_area_student": "€5", "adult_day": "€8", "student_day": "€6", "sunset_loop": "€9"}),
    ])
    write(workspace, "plan/bookings.yaml", [])
    for i, (name, title, text) in enumerate([
        ("a", "全山日票", "携带学生证"), ("b", "新手", "初学区域"),
        ("c", "傍晚散步", "Sunset-Loop"), ("d", "全山", "常规日票"),
    ], 1):
        write(workspace, f"plan/days/{name}.yaml", dict(
            date=f"2031-02-{i:02}", title=title, blocks=[dict(place="park", text=text)]))
    store = open_store(tmp_path / "synthetic.sqlite")
    try:
        result = load_workspace_preview(workspace, store, ShortLinkRegistry(), CopyBridge())
        state = result.catalog[result.trip_id].render_ir["state"]
        fares = state["_ledger"]["fares"]
        assert [fares[d["defaultOption"]]["amountMinor"]
                for d in state["controls"]["dayOverrides"]] == [600, 500, 900, 800]
    finally:
        store.close()


def test_daily_ticket_ignores_fallback_sentences_but_keeps_later_activities(workspace):
    from tripwright.platform.workspace_preview import WorkspaceSource, _Projection

    write(workspace, "plan/places.yaml", [
        dict(id="hill", name="云朵山", price={"beginner": "€4", "adult_day": "€8", "student_day": "€6"}),
    ])
    write(workspace, "plan/bookings.yaml", [])
    for i, (name, title, text) in enumerate([
        ("a", "全山滑雪", "09:00 全山一天。还不敢上全山的那天改买初学区"),
        ("b", "初学滑雪", "09:00 初学区。熟练后改全山日票"),
        ("c", "滑雪", "出示学生证买全山日票。备选初学区"),
    ], 1):
        write(workspace, f"plan/days/{name}.yaml", dict(
            date=f"2031-02-{i:02}", title=title,
            blocks=[dict(text="乘车。晚点则等下一班"), dict(place="hill", text=text)]))
    preview = _Projection(WorkspaceSource(workspace))
    days = preview._budget("sample", 1)["blocks"][0]["daily_defaults"]
    assert [preview.fares[d["default_option"]]["amount_minor"] for d in days] == [800, 400, 600]


def test_walk_and_grouped_phone_redaction():
    assert sanitize_private_text("从家走到 云朵站（约 12 分钟；或坐车）") == "前往 云朵站(或坐车)"
    assert sanitize_private_text("到站，走回家约 12 分钟（其他班次 19:20）") == "到站,返程(其他班次 19:20)"
    assert sanitize_private_text("从家出发，攀岩（隔壁，周一 09:00）") == "出发,攀岩(周一 09:00)"
    assert sanitize_private_text("公园(隔壁)") == "公园"
    assert sanitize_private_text("从家出发，游览 30 分钟") == "出发,游览 30 分钟"
    for phone in ("01 23 45 67 70", "0800 12 34 70", "+33 1 23 45 67 70", "123 45 70"):
        assert sanitize_private_text(f"客服电话 {phone}，按 1") == "客服电话 [电话已隐去],按 1"


def test_real_compiler_ledger_graph_and_registry(workspace, tmp_path):
    before = {p: p.stat().st_mtime_ns for p in workspace.rglob("*")}
    registry = ShortLinkRegistry()
    store = open_store(tmp_path / "isolated.sqlite")
    try:
        result = load_workspace_preview(workspace, store, registry, CopyBridge())
        assert before == {p: p.stat().st_mtime_ns for p in workspace.rglob("*")}
        base = result.trip_id
        assert list(result.catalog) == [base, base + "-spots", base + "-schedule", base + "-evidence"]
        assert result.privacy_report["fares"] == 4
        assert result.summary["constraints"] == ["散步后休息"]
        snapshot = store.get("versions", result.owner, base)
        assert [x["amount_minor"] for x in snapshot["fares"].values()] == [1230, 750, 300, 450]
        assert all(f["evidence_id"] for f in snapshot["fares"].values())
        assert any(e["source"] == "园方通告" for e in snapshot["evidence"])
        ir = result.catalog[base].render_ir
        assert ir["state"]["controls"]["defaults"]["people"] == 2
        assert ir["state"]["controls"]["defaults"]["rental_days"] == 0
        assert ir["state"]["computedDefaults"]["total"] == 3360
        assert [d["day"] for d in ir["state"]["controls"]["dayOverrides"]] == ["2031-02-01", "2031-02-02"]
        graph = result.catalog[base + "-evidence"].render_ir["evidenceGraph"]
        assert graph["summary"]["satisfied_requirements"] == 1
        assert graph["summary"]["open_gaps"] == 1
        outputs = [*result.landing_html.values(), json.dumps(snapshot, ensure_ascii=False)]
        for slug, page in result.catalog.items():
            assert SLUG_RE.fullmatch(slug)
            assert "/t/" + slug in result.landing_html["zh"]
            assert not page.render_ir["degraded"]
            outputs.extend([registry.resolve(slug).html_content, json.dumps(page.render_ir, ensure_ascii=False)])
        for body in outputs:
            for private in ["私人标记", "云巷秘密门牌", "星星街九号", "ZZZ777", "工具禁用词", "隐私标记", "fake.example", "FR3655", "W61234"]:
                assert private not in body
            for blocks in (PUBLIC_BLOCKS, REDACTED_BLOCKS):
                assert not scan_text(body, Policy(blocks=blocks))
    finally:
        store.close()


def test_numeric_island_hash_keeps_version_identity_without_order_like_digits(workspace, tmp_path, monkeypatch):
    from dataclasses import replace
    import tripwright.platform.workspace_preview as preview

    compile_doc = preview.compile_pagedoc
    numeric = "a123456789b0"
    assert scan_text(numeric, Policy(blocks=REDACTED_BLOCKS))
    monkeypatch.setattr(preview, "compile_pagedoc",
                        lambda *a, **kw: replace(compile_doc(*a, **kw), spec_hash=numeric))
    registry = ShortLinkRegistry()
    store = open_store(tmp_path / "isolated.sqlite")
    try:
        result = load_workspace_preview(workspace, store, registry, CopyBridge())
        body = registry.resolve(result.trip_id).html_content
        assert 'data-spec-hash="ahijklmnopbg"' in body
        assert numeric not in body
    finally:
        store.close()


def test_reject_unsafe_source(workspace, tmp_path):
    (workspace / "plan/days/bad.yaml").symlink_to(tmp_path / "forbidden")
    with pytest.raises(ValueError):
        load_workspace_preview(workspace, None, None, None)


def test_version_meta_and_long_day_block_preserved(workspace, tmp_path):
    (workspace / "plan/versions.jsonl").write_text(
        json.dumps({"id": "V-1", "committed_at": "2031-01-31T08:00:00+00:00"}) + "\n"
        + json.dumps({"id": "V-2", "committed_at": "2031-02-01T20:11:00+00:00"}) + "\n",
        encoding="utf-8",
    )
    long_note = "早班穿梭车 08:00 到达山顶缆车站，若月票过期或在手机应用内无法预约座位，请在官方票务窗口购买当天往返车票并保留纸质回执，回程末班车 17:45。"
    write(workspace, "plan/days/a.yaml", dict(
        date="2031-02-01", title="山地日", plans=[dict(tracks=[dict(blocks=[
            dict(id="bus", place="park", text=long_note, start="08:00"),
        ])])],
    ))
    store = open_store(tmp_path / "ver.sqlite")
    try:
        result = load_workspace_preview(workspace, store, ShortLinkRegistry(), CopyBridge())
        assert result.trip_meta["version"] == 2
        assert result.trip_meta["version_label"] == "V2"
        assert "V2" in result.landing_html["zh"]
        assert "Day by day" in result.landing_html["en"] and "每日行程" not in result.landing_html["en"]
        sched_json = json.dumps(result.catalog[result.trip_id + "-schedule"].render_ir, ensure_ascii=False)
        assert "官方票务窗口购买当天往返车票" in sched_json
        assert "回程末班车 17:45" in sched_json
    finally:
        store.close()


@pytest.mark.parametrize("damage", ["landing", "render", "ir", "snapshot"])
def test_audit_before_persistence(workspace, tmp_path, monkeypatch, damage):
    import tripwright.platform.workspace_preview as preview

    leak = "blocked@fake.example"
    if damage == "landing":
        monkeypatch.setattr(preview, "_landing", lambda *_: leak)
    elif damage == "snapshot":
        monkeypatch.setattr(preview._Projection, "snapshot", lambda *_: {"title": leak})
    else:
        render = preview.render_canvas_pages

        def inject(pages, **kwargs):
            result = render(pages, **kwargs)
            if damage == "render":
                result[pages[-1].slug + ".html"] += leak
            else:
                pages[-1].render_ir["extra"] = leak
            return result
        monkeypatch.setattr(preview, "render_canvas_pages", inject)
    store = open_store(tmp_path / "cloud.sqlite")
    registry = ShortLinkRegistry()
    try:
        with pytest.raises(ValueError, match="privacy policy"):
            load_workspace_preview(workspace, store, registry, CopyBridge())
        assert not store.owners("versions") and not store.owners("canvases")
    finally:
        store.close()


def test_cloud_entry(workspace, tmp_path, monkeypatch):
    monkeypatch.setenv("TRIPWRIGHT_WORKSPACE_TRIP_DIR", str(workspace))
    monkeypatch.setenv("TRIPWRIGHT_DATA_DIR", str(tmp_path / "cloud"))
    monkeypatch.delenv("TRIPWRIGHT_SITE_PASSCODE_FILE", raising=False)
    monkeypatch.delenv("TRIPWRIGHT_SITE_PASSCODE", raising=False)
    monkeypatch.setenv("TRIPWRIGHT_ALLOW_UNPROTECTED_LOCAL", "1")
    for host in (None, "0.0.0.0", "localhost"):
        if host is None:
            monkeypatch.delenv("TRIPWRIGHT_HOST", raising=False)
        else:
            monkeypatch.setenv("TRIPWRIGHT_HOST", host)
        with pytest.raises(ValueError, match="TRIPWRIGHT_SITE_PASSCODE_FILE is required"):
            build_staging_app_from_env()
    password = secrets.token_urlsafe(24)
    code = tmp_path / "code"
    code.write_text(password)
    code.chmod(0o600)
    monkeypatch.setenv("TRIPWRIGHT_SITE_PASSCODE_FILE", str(code))
    with TestClient(build_staging_app_from_env()) as client:
        assert client.get("/healthz").json() == {"status": "ok"}
        for path in ["/readyz", "/mcp", "/app/", "/api/v1/canvases", "/"]:
            assert client.get(path).status_code == 401
        assert "云朵岛" in client.post("/_gate/unlock", data={"passcode": password}).text
        assert client.get("/readyz").status_code == 200
        listing = client.get("/api/v1/canvases").json()
        trip = listing["trip_meta"]["trip_id"]
        assert len(listing["canvases"]) == 4
        for item in listing["canvases"]:
            assert client.get(item["hosted_path"]).status_code == 200
            assert client.get("/api/v1/canvases/" + item["slug"]).json()["render_ir"]["slug"] == item["slug"]
        guest = client.post("/api/v1/auth/anonymous", json={"display_name": "Guest"}).json()
        auth = {"Authorization": "Bearer " + guest["access_token"]}
        path = f"/api/v1/copy-bridge/{trip}"
        prompt = client.post(path + "/export", headers=auth, json={}).json()["prompt_text"]
        assert "散步后休息" in prompt and "云朵岛" in prompt
        assert client.post(path + "/import", headers=auth, json={"raw_text": "记得喝水"}).is_success
        assert client.get(path + "/pending", headers=auth).json()["pending"]
    monkeypatch.delenv("TRIPWRIGHT_SITE_PASSCODE_FILE")
    monkeypatch.setenv("TRIPWRIGHT_HOST", "::1")
    with TestClient(build_staging_app_from_env()) as client:
        assert client.get("/").status_code == 200
