"""Cross-module Stage 2 end-to-end integration test uniting S2-B1 + S2-B2 + S2-B3 + S2-B4."""
from __future__ import annotations

import asyncio
from pathlib import Path

from starlette.testclient import TestClient

from tripwright.genui import compile_canvas_any
from tripwright.genui.guard import LedgerFare, PriceLedger
from tripwright.guidance import GuidanceRouter, TopicTracker, load_pack
from tripwright.platform.auth import SQLiteIdentityStore, UnifiedAuthService
from tripwright.platform.copy_bridge import CopyBridge
from tripwright.platform.db_migrate import migrate_store
from tripwright.platform.db_monitor import DatabaseMonitor
from tripwright.platform.hosting import ShortLinkRegistry, create_cloud_app
from tripwright.platform.model_router import (
    VERTEX_FAST_MODEL,
    ByokConfig,
    MemorySpendBackend,
    ModelResponse,
    ModelRouter,
    ProviderError,
    SpendLedger,
)
from tripwright.ports.storage import open_store
from tripwright.site.islands import island_runtime_gzip_bytes, render_canvas_pages


class _StubProvider:
    def __init__(self, name: str, vendor: str, *, fail_429: bool = False):
        self.name = name
        self.vendor = vendor
        self.fail_429 = fail_429
        self.calls: list = []

    def configured(self) -> bool:
        return True

    async def complete(self, request):
        self.calls.append(request)
        if self.fail_429:
            raise ProviderError(self.name, "rate limited", status_code=429, retryable=True)
        return ModelResponse(
            provider=self.name,
            model=request.model,
            text=f"ok:{self.name}:{request.model}",
            input_tokens=request.input_tokens or 100,
            output_tokens=40,
            cost_usd=0.001,
        )


def test_stage2_full_cross_module_vertical_slice(tmp_path: Path):
    # 1. S2-B1: Portable StoragePort (SQLiteStore) + DatabaseMonitor
    src_db = tmp_path / "trip_src.sqlite"
    dst_db = tmp_path / "trip_dst.sqlite"
    store = open_store(src_db)
    mon = DatabaseMonitor(store)
    mon.put("canvases", "usr_demo", {"id": "C-001", "slug": "vienna-bouldering", "title": "Vienna Bouldering"})
    mon.put("users", "usr_demo", {"id": "usr_demo", "display_name": "Alex Demo"})
    report = mon.evaluate()
    assert report.status == "healthy"

    # 2. S2-B3: GuidancePack v1 + TopicTracker -> PageCue on 2nd mention (0 model cost)
    pack = load_pack()
    assert len(pack.cards) == 10
    tracker = TopicTracker(pack.topic_tracker, tmp_path / "topic.sqlite")
    cue1 = tracker.observe(owner="usr_demo", trip_id="vienna-demo", text="维也纳哪里可以抱石攀岩？", turn_no=1)
    assert cue1 is None  # single question stays silent
    cue2 = tracker.observe(owner="usr_demo", trip_id="vienna-demo", text="帮我比比维也纳几家抱石馆的价格和夜场", turn_no=2)
    assert cue2 is not None and cue2.action == "create"
    router = GuidanceRouter(pack)
    dispatch = router.evaluate(
        moment="turn.user",
        scope="trip",
        signals={"from_user": True, "has_page_cue": True, **cue2.as_signals()},
        lang="zh",
        turn_no=2,
    )
    assert sum(len(c.text) for c in dispatch.cards) <= 600

    # 3. S2-B2 + Format C: Low-friction Markdown Directives -> deterministic zero-eval IR + evidence graph + <12KB island
    ledger = PriceLedger(
        fares={
            "fare_nw_entry": LedgerFare(id="fare_nw_entry", amount_minor=1490, currency="EUR", label="Nordwand Pass", evidence_id="ev_nw"),
            "fare_dn_entry": LedgerFare(id="fare_dn_entry", amount_minor=1350, currency="EUR", label="Donau Pass", evidence_id="ev_dn"),
        },
        evidence={
            "ev_nw": {"id": "ev_nw", "title": "Nordwand Official", "url": "https://nordwand-bloc.example/hours", "quote": "09:00-23:00"},
            "ev_dn": {"id": "ev_dn", "title": "Donau Official", "url": "https://donau-boulder.example/hours", "quote": "08:00-22:00"},
        },
    )
    trip_snapshot = {
        "items": [{"id": "I-1", "text": "维也纳晚间抱石攀岩", "status": "active", "kind": "preference"}],
        "plan": {"days": [{"date": "2030-05-10", "blocks": [{"id": "B-1", "title": "Nordwand Bloc 夜场", "evidence_ids": ["ev_nw"]}]}]},
        "evidence": list(ledger.evidence.values()),
        "pending_checks": [{"id": "PC-1", "text": "核对周日公休日开放时间"}],
        "ai_scratch": {"internal_reasoning": "hidden internal draft price comparison"},
    }
    md_doc = """---
slug: vienna-climb
kind: topic
title: 维也纳抱石比对（虚构示例）
pin_nav: true
---

已按你两次提到的抱石需求汇总（单次票 :fare[fare_nw_entry] / :fare[fare_dn_entry]）。

:::spot_card{name="Nordwand Bloc" district="20. Brigittenau" recommended="true" entry="fare_nw_entry" hours="ev_nw"}
- 开至 23:00
:::

:::budget_calc{title="抱石预算" currency="EUR"}
controls:
  visits: slider(场次, default=3, min=1, max=8)
formulas:
  nw = visits * fare_nw_entry
  dn = visits * fare_dn_entry
options:
  - Nordwand | nw | 夜场首选
  - Donau | dn | 单次更省
:::

:::evidence_graph{title="需求与证据溯源"}
:::
"""
    compiled, fmt, skipped = compile_canvas_any(md_doc, ledger, trip_snapshot=trip_snapshot, trip_id="vienna-demo")
    assert fmt == "markdown_directives" and skipped == []
    assert compiled.render_ir["state"]["computedDefaults"]["nw"] == 3 * 1490
    assert compiled.render_ir["evidenceGraph"]["summary"]["stripped_process_count"] >= 1
    assert island_runtime_gzip_bytes() < 12 * 1024

    pages = render_canvas_pages([compiled], trip_meta={"trip_id": "vienna-demo", "title": {"zh": "维也纳虚构行程", "en": "Vienna Fictional Trip"}})
    html = next(v for k, v in pages.items() if k.endswith(".html"))
    assert "hidden internal draft price comparison" not in html
    assert "eval(" not in html and "new Function" not in html

    # 4. S2-B4: Official zero-GitHub short-URL hosting + UnifiedAuthService + CopyBridge + /admin/health isolation
    auth = UnifiedAuthService(SQLiteIdentityStore(tmp_path / "auth.sqlite"))
    u_chat = auth.authenticate_identity("oauth_mcp", "sub_demo_001", display_name="Demo Traveler")
    code = auth.issue_link_code(u_chat.user_id)
    u_wechat = auth.authenticate_identity("wechat", "wx_openid_demo_001")
    auth.claim_link_code(code.code, user_id=u_wechat.user_id, provider="wechat")
    auth.confirm_link(code.code, user_id=u_chat.user_id)
    assert auth.authenticate_identity("wechat", "wx_openid_demo_001").user_id == u_chat.user_id

    registry = ShortLinkRegistry()
    hosted = registry.register(trip_id="vienna-demo", owner_user_id=u_chat.user_id, html_content=html, prefix="vienna-climb", visibility="public")
    bridge = CopyBridge()
    app = create_cloud_app(auth=auth, registry=registry, bridge=bridge)
    client = TestClient(app)

    r_page = client.get(f"/t/{hosted.slug}")
    assert r_page.status_code == 200
    assert "Nordwand Bloc" in r_page.text
    assert client.get("/admin/health").status_code == 404  # closed when admin token unset

    bundle = bridge.export_prompt_bundle(
        {"trip_id": "vienna-demo", "title": "Vienna Fictional Trip", "constraints": ["晚间抱石"]},
        user_question="请补充一家靠近地铁 U4 的攀岩馆",
    )
    assert "Vienna Fictional Trip" in bundle.prompt_text
    parsed = bridge.parse_pasted_reply(
        "---TRIPWRIGHT-REPLY-BEGIN---\n"
        '{"requirements": ["希望地铁直达"], "verification_todos": ["核对周日营业时间"]}\n'
        "---TRIPWRIGHT-REPLY-END---"
    )
    assert parsed.mode == "structured_json" and parsed.status == "pending_review" and parsed.auto_applied is False
    assert all(item.status == "pending_review" for item in parsed.items)

    # 5. S2-B1: Lossless verified migration to second store (idempotent)
    dst_store = open_store(dst_db)
    mig = migrate_store(store, dst_store, verify=True)
    assert mig.verified is True and mig.records_copied == 2
    assert dst_store.get("canvases", "usr_demo", "C-001")["slug"] == "vienna-bouldering"
    store.close()
    dst_store.close()

    # 6. S2-B3: Dual-primary model router fallback (Claude 429 -> Vertex Flash-Lite) + BYOK zero leak
    claude_stub = _StubProvider("claude_platform", "anthropic", fail_429=True)
    vertex_stub = _StubProvider("gcp_vertex", "vertex", fail_429=False)
    mrouter = ModelRouter(
        {"claude_platform": claude_stub, "gcp_vertex": vertex_stub},
        ledger=SpendLedger(MemorySpendBackend(), site_daily_limit_usd=2.0, user_rate_per_minute=100),
        byok_provider_factory=lambda cfg: _StubProvider(cfg.provider, "vertex", fail_429=False),
    )
    res = asyncio.run(
        mrouter.complete(
            tier="fast",
            user_id=u_chat.user_id,
            messages=[{"role": "user", "content": "summarize trip"}],
            system_prefix="You are a fictional travel assistant.",
            input_tokens=500,
        )
    )
    assert res.provider == "gcp_vertex"
    assert res.model == VERTEX_FAST_MODEL
    byok_key = "sk-fake-byok-secret-999999"
    res_byok = asyncio.run(
        mrouter.complete(
            tier="fast",
            user_id=u_chat.user_id,
            messages=[{"role": "user", "content": "custom"}],
            system_prefix="You are a fictional travel assistant.",
            input_tokens=200,
            byok=ByokConfig(provider="gcp_vertex", api_key=byok_key),
        )
    )
    assert res_byok.cost_usd == 0.0
    assert byok_key not in repr(res_byok)
    assert byok_key not in str(mrouter.telemetry)
