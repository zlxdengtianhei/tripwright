"""Dual-entry tests for Format C (Markdown Directives) + Format B2 (YAML) + prose bare-price guard + hosting E2E."""
from __future__ import annotations

import pytest
from starlette.testclient import TestClient

from tripwright.genui import CanvasGuardError, compile_canvas_any
from tripwright.genui.guard import LedgerFare, PriceLedger
from tripwright.platform.auth import MemoryIdentityStore, UnifiedAuthService
from tripwright.platform.hosting import ShortLinkRegistry, create_cloud_app
from tripwright.site.islands import render_canvas_pages


def _fictional_bouldering_ledger() -> PriceLedger:
    return PriceLedger(
        fares={
            "fare_nw_entry": LedgerFare(id="fare_nw_entry", amount_minor=1490, currency="EUR", label="Nordwand Bloc Day Pass", evidence_id="ev_nw"),
            "fare_nw_shoe": LedgerFare(id="fare_nw_shoe", amount_minor=450, currency="EUR", label="Nordwand Shoe Rental", evidence_id="ev_nw"),
            "fare_dn_entry": LedgerFare(id="fare_dn_entry", amount_minor=1350, currency="EUR", label="Donau Boulder Day Pass", evidence_id="ev_dn"),
            "fare_dn_shoe": LedgerFare(id="fare_dn_shoe", amount_minor=400, currency="EUR", label="Donau Shoe Rental", evidence_id="ev_dn"),
        },
        evidence={
            "ev_nw": {"id": "ev_nw", "title": "Nordwand Bloc Official Hours", "url": "https://nordwand-bloc.example/hours", "quote": "Open daily 09:00-23:00"},
            "ev_dn": {"id": "ev_dn", "title": "Donau Boulder Official Hours", "url": "https://donau-boulder.example/hours", "quote": "Open daily 08:00-22:00"},
        },
    )


FORMAT_C_BOULDERING = """---
slug: vienna-bouldering-md
kind: topic
title: 维也纳抱石攀岩 2 馆比对（虚构示例）
summary: 晚间抱石优先 Nordwand Bloc，引用已核票价 :fare[fare_nw_entry]
pin_nav: true
---

根据你在行程里多次提到抱石攀岩，已为你汇总两家地铁直达场馆（单次票见 :fare[fare_nw_entry] 与 :fare[fare_dn_entry]）。

:::spot_card{name="Nordwand Bloc" district="20. Brigittenau" transit="U6 步行 5 分钟" badge="夜场开至23:00" recommended="true" entry="fare_nw_entry" shoe="fare_nw_shoe" hours="ev_nw"}
- 1800㎡ 竞赛级岩壁 + MoonBoard
- 晚间交通便利
:::

:::spot_card{name="Donau Boulder" district="2. Leopoldstadt" transit="U1 步行 4 分钟" entry="fare_dn_entry" shoe="fare_dn_shoe" hours="ev_dn"}
- 含桑拿区与安静拉伸区
:::

:::budget_calc{title="抱石费用动态试算" currency="EUR"}
controls:
  climbers: stepper(同行人数, default=2, min=1, max=6)
  sessions: slider(场次, default=3, min=1, max=8)
  rent_shoes: toggle(租岩鞋, default=true)
assumptions:
  chalk_minor: 300 # 镁粉袋估算
formulas:
  visits = climbers * sessions
  nw_total = visits * fare_nw_entry + if_else(rent_shoes, visits * fare_nw_shoe, 0) + visits * chalk_minor
  dn_total = visits * fare_dn_entry + if_else(rent_shoes, visits * fare_dn_shoe, 0) + visits * chalk_minor
options:
  - Nordwand Bloc 总计 | nw_total | 夜场首选
  - Donau Boulder 总计 | dn_total | 单次更省
:::
"""


def test_format_c_markdown_directives_compiles_exact_cents_and_renders_hosted_island():
    ledger = _fictional_bouldering_ledger()
    compiled, fmt, skipped = compile_canvas_any(FORMAT_C_BOULDERING, ledger, trip_id="vienna-demo")
    assert fmt == "markdown_directives"
    assert skipped == []
    assert compiled.degraded is False
    assert compiled.contains_assumption is True
    # 2 climbers * 3 sessions = 6 visits:
    # Nordwand: 6 * (1490 + 450 + 300) = 6 * 2240 = 13440 cents
    # Donau:    6 * (1350 + 400 + 300) = 6 * 2050 = 12300 cents
    defaults = compiled.render_ir["state"]["computedDefaults"]
    assert defaults["visits"] == 6
    assert defaults["nw_total"] == 13440
    assert defaults["dn_total"] == 12300

    # End-to-end bridge with S2-B4 hosting (/t/{slug})
    pages = render_canvas_pages(
        [compiled],
        trip_meta={"trip_id": "vienna-demo", "title": {"zh": "维也纳示例行程", "en": "Vienna Demo Trip"}},
    )
    html_key = next(k for k in pages if k.endswith(".html"))
    html = pages[html_key]
    assert "eval(" not in html and "new Function" not in html

    auth = UnifiedAuthService(MemoryIdentityStore())
    registry = ShortLinkRegistry()
    link = registry.register(
        trip_id="vienna-demo",
        owner_user_id="usr_demo",
        html_content=html,
        title="Vienna Bouldering Demo",
        prefix="vienna-climb",
        visibility="public",
    )
    app = create_cloud_app(auth=auth, registry=registry)
    client = TestClient(app)
    resp = client.get(f"/t/{link.slug}")
    assert resp.status_code == 200
    assert "Nordwand Bloc" in resp.text
    assert "unsafe-eval" not in resp.headers.get("content-security-policy", "")


def test_format_b2_yaml_compiles_cleanly():
    yaml_doc = """
slug: vienna-yaml-demo
kind: topic
title: 维也纳 YAML 抱石页
controls:
  - key: visits
    label: 人次
    type: number
    default: 4
    min: 1
    max: 10
formulas:
  nw_total: visits * fare_nw_entry
blocks:
  - type: budget_calc
    scenarios:
      - id: nw
        label: Nordwand
        formula_ref: nw_total
"""
    compiled, fmt, skipped = compile_canvas_any(yaml_doc, _fictional_bouldering_ledger())
    assert fmt == "pagedoc_yaml"
    assert skipped == []
    assert compiled.render_ir["state"]["computedDefaults"]["nw_total"] == 4 * 1490


def test_format_c_block_fault_isolation():
    broken = FORMAT_C_BOULDERING.replace(
        ':::spot_card{name="Donau Boulder" district="2. Leopoldstadt" transit="U1 步行 4 分钟" entry="fare_dn_entry" shoe="fare_dn_shoe" hours="ev_dn"}',
        ':::spot_card{district="missing-name-attr"}',
    )
    compiled, fmt, skipped = compile_canvas_any(broken, _fictional_bouldering_ledger())
    assert fmt == "markdown_directives"
    assert len(skipped) == 1
    assert skipped[0]["directive"] == "spot_card"
    # Remaining Nordwand card + budget calc still compile cleanly
    assert compiled.render_ir["state"]["computedDefaults"]["nw_total"] == 13440


def test_prose_bare_price_attack_blocked_by_spec_ledger_guard():
    attack = FORMAT_C_BOULDERING + "\n顺便一提，现场买夜场特惠票只要 €9.90！\n"
    with pytest.raises(CanvasGuardError) as exc:
        compile_canvas_any(attack, _fictional_bouldering_ledger())
    assert any(r.code == "bare_price_in_canvas" and "€9.90" in str(r.raw_value) for r in exc.value.refusals)


def test_inline_unknown_fare_ref_in_prose_blocked():
    attack = FORMAT_C_BOULDERING.replace(":fare[fare_nw_entry]", ":fare[fare_invented_vip]")
    with pytest.raises(CanvasGuardError) as exc:
        compile_canvas_any(attack, _fictional_bouldering_ledger())
    assert any(r.code == "unknown_fare_id" and r.raw_value == "fare_invented_vip" for r in exc.value.refusals)
