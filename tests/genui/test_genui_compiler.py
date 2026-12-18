"""Comprehensive tests for TripWright GenUI PageDoc v1 compiler, expr, guard, evidence_graph, and islands."""
from __future__ import annotations

import json
import re
import subprocess
import tempfile
from pathlib import Path

import pytest

from tripwright.genui import (
    MAX_AST_DEPTH,
    OPERATORS,
    CanvasGuardError,
    FormulaDepthError,
    FormulaEvalError,
    FormulaSyntaxError,
    LedgerFare,
    PageDoc,
    PriceLedger,
    SpecLedgerGuard,
    ast_depth,
    build_evidence_graph,
    compile_pagedoc,
    eval_ast,
    parse_formula,
)
from tripwright.site.islands import (
    ISLAND_RUNTIME_JS,
    MAX_RUNTIME_GZIP_BYTES,
    build_site_manifest,
    island_runtime_gzip_bytes,
    render_canvas_pages,
    render_site_preview_bundle,
)
from tripwright.site.privacy import PUBLIC_BLOCKS, Policy, scan_text


# ---------------------------------------------------------------------------
# 100% fictional showcase fixtures (Vienna bouldering + dual ski resorts)
# ---------------------------------------------------------------------------

def fictional_ledger() -> PriceLedger:
    return PriceLedger(
        fares={
            # Dual ski resorts (Alpha Peak vs Beta Valley)
            "alpha_day_pass": LedgerFare(
                id="alpha_day_pass", amount_minor=6400, currency="EUR", unit="per_person_day",
                label="Alpha Peak 1-Day Lift Pass", evidence_id="EV-ALPHA-PASS",
                url="https://alpha-peak.example.invalid/tickets", quote="Adult 1-day lift pass: EUR 64.00",
                fetched_at="2026-12-17T10:00:00+00:00", valid_until="2026-12-17T22:00:00+00:00", stale=False,
            ),
            "beta_day_pass": LedgerFare(
                id="beta_day_pass", amount_minor=5200, currency="EUR", unit="per_person_day",
                label="Beta Valley 1-Day Lift Pass", evidence_id="EV-BETA-PASS",
                url="https://beta-valley.example.invalid/prices", quote="Standard day pass EUR 52.00",
                fetched_at="2026-12-17T10:00:00+00:00", valid_until="2026-12-17T22:00:00+00:00", stale=False,
            ),
            "alpha_3day_pass": LedgerFare(
                id="alpha_3day_pass", amount_minor=17400, currency="EUR", unit="per_person_3days",
                label="Alpha Peak 3-Day Combo Pass", evidence_id="EV-ALPHA-3D",
                url="https://alpha-peak.example.invalid/tickets", quote="3-day pass: EUR 174.00",
                fetched_at="2026-12-17T10:00:00+00:00", valid_until="2026-12-17T22:00:00+00:00", stale=False,
            ),
            "ski_rental_day": LedgerFare(
                id="ski_rental_day", amount_minor=2900, currency="EUR", unit="per_person_day",
                label="All-Mountain Ski Set Rental", evidence_id="EV-RENTAL",
                url="https://valley-gear.example.invalid/rental", quote="Ski + boots + poles: EUR 29/day",
                fetched_at="2026-12-17T09:00:00+00:00", valid_until="2026-12-17T21:00:00+00:00", stale=False,
            ),
            "chalet_night": LedgerFare(
                id="chalet_night", amount_minor=11500, currency="EUR", unit="per_night",
                label="Timberline Chalet Room (2-person)", evidence_id="EV-CHALET",
                url="https://timberline-stay.example.invalid/rates", quote="Double room EUR 115.00 / night",
                fetched_at="2026-12-16T08:00:00+00:00", valid_until="2026-12-16T20:00:00+00:00", stale=True,
            ),
            # Vienna fictional bouldering gyms
            "nordwand_entry": LedgerFare(
                id="nordwand_entry", amount_minor=1650, currency="EUR", unit="per_person",
                label="Nordwand Bloc Day Entry", evidence_id="EV-NW-PRICE",
                url="https://nordwand-bloc.example.invalid/prices", quote="Single adult entry EUR 16.50",
                fetched_at="2026-12-17T11:00:00+00:00", valid_until="2026-12-17T23:00:00+00:00", stale=False,
            ),
            "nordwand_shoes": LedgerFare(
                id="nordwand_shoes", amount_minor=450, currency="EUR", unit="per_person",
                label="Nordwand Bloc Shoe Rental", evidence_id="EV-NW-PRICE",
                url="https://nordwand-bloc.example.invalid/prices", quote="Climbing shoes rental EUR 4.50",
                fetched_at="2026-12-17T11:00:00+00:00", valid_until="2026-12-17T23:00:00+00:00", stale=False,
            ),
            "donau_entry": LedgerFare(
                id="donau_entry", amount_minor=1500, currency="EUR", unit="per_person",
                label="Donau Boulder Day Entry", evidence_id="EV-DN-PRICE",
                url="https://donau-boulder.example.invalid/tarife", quote="Tageskarte Erwachsene EUR 15.00",
                fetched_at="2026-12-17T11:00:00+00:00", valid_until="2026-12-17T23:00:00+00:00", stale=False,
            ),
            "donau_shoes": LedgerFare(
                id="donau_shoes", amount_minor=400, currency="EUR", unit="per_person",
                label="Donau Boulder Shoe Rental", evidence_id="EV-DN-PRICE",
                url="https://donau-boulder.example.invalid/tarife", quote="Leihschuhe EUR 4.00",
                fetched_at="2026-12-17T11:00:00+00:00", valid_until="2026-12-17T23:00:00+00:00", stale=False,
            ),
            "prater_entry": LedgerFare(
                id="prater_entry", amount_minor=1800, currency="EUR", unit="per_person",
                label="Prater Hang Day Entry", evidence_id="EV-PR-PRICE",
                url="https://prater-hang.example.invalid/entry", quote="Full-day boulder pass EUR 18.00",
                fetched_at="2026-12-16T07:00:00+00:00", valid_until="2026-12-16T19:00:00+00:00", stale=True,
            ),
            "prater_shoes": LedgerFare(
                id="prater_shoes", amount_minor=500, currency="EUR", unit="per_person",
                label="Prater Hang Shoe Rental", evidence_id="EV-PR-PRICE",
                url="https://prater-hang.example.invalid/entry", quote="Rental shoes EUR 5.00",
                fetched_at="2026-12-16T07:00:00+00:00", valid_until="2026-12-16T19:00:00+00:00", stale=True,
            ),
        },
        evidence={
            "EV-ALPHA-PASS": {
                "id": "EV-ALPHA-PASS", "type": "fare", "source": "alpha-peak.example.invalid",
                "url": "https://alpha-peak.example.invalid/tickets",
                "claim": "Alpha Peak adult 1-day lift pass EUR 64.00",
                "quote": "Adult 1-day lift pass: EUR 64.00",
                "fetchedAt": "2026-12-17T10:00:00+00:00", "stale": False,
            },
            "EV-BETA-PASS": {
                "id": "EV-BETA-PASS", "type": "fare", "source": "beta-valley.example.invalid",
                "url": "https://beta-valley.example.invalid/prices",
                "claim": "Beta Valley 1-day lift pass EUR 52.00",
                "quote": "Standard day pass EUR 52.00",
                "fetchedAt": "2026-12-17T10:00:00+00:00", "stale": False,
            },
            "EV-NW-HOURS": {
                "id": "EV-NW-HOURS", "type": "opening_hours", "source": "nordwand-bloc.example.invalid",
                "url": "https://nordwand-bloc.example.invalid/hours",
                "claim": "Daily 09:00–23:00 (public holidays 10:00–22:00)",
                "quote": "Mon–Sun 09:00–23:00", "fetchedAt": "2026-12-17T11:00:00+00:00", "stale": False,
            },
            "EV-DN-HOURS": {
                "id": "EV-DN-HOURS", "type": "opening_hours", "source": "donau-boulder.example.invalid",
                "url": "https://donau-boulder.example.invalid/hours",
                "claim": "Mon–Fri 08:00–22:30, Sat–Sun 09:00–21:00",
                "quote": "Mo–Fr 08:00–22:30, Sa–So 09:00–21:00", "fetchedAt": "2026-12-17T11:00:00+00:00", "stale": False,
            },
            "EV-PR-HOURS": {
                "id": "EV-PR-HOURS", "type": "opening_hours", "source": "prater-hang.example.invalid",
                "url": "https://prater-hang.example.invalid/hours",
                "claim": "Daily 10:00–22:00 (evening peak 18:00–20:30)",
                "quote": "Open every day 10:00–22:00", "fetchedAt": "2026-12-16T07:00:00+00:00", "stale": True,
            },
        },
    )


def fictional_trip_snapshot() -> dict:
    return {
        "trip_id": "2027-02-vienna-alps-demo",
        "items": [
            {
                "id": "REQ-BOULDER", "kind": "preference", "key": "vienna_bouldering",
                "text": "维也纳安排至少 1 场交通便利的抱石攀岩馆（支持租鞋）",
                "quote": "在维也纳想抽半天去抱石攀岩，最好地铁直达、能租鞋", "strength": "prefer", "status": "active",
                "block_ids": ["blk-boulder-d1"],
            },
            {
                "id": "REQ-SKI-FLEX", "kind": "constraint", "key": "flexible_ski_days",
                "text": "三天滑雪可按天在 Alpha Peak 与 Beta Valley 间切换，并对比 3 日通票",
                "quote": "滑雪三天想灵活选雪场，也想看和三天通票差多少钱", "strength": "must", "status": "active",
                "block_ids": ["blk-ski-d2", "blk-ski-d3"],
            },
            {
                "id": "REQ-NO-EARLY", "kind": "constraint", "key": "no_early_train",
                "text": "不坐 07:30 之前的早班火车",
                "quote": "别排 7 点半之前的车", "strength": "forbid", "status": "active",
                "block_ids": ["blk-train-d2"],
            },
            # AI internal scratch item that MUST be stripped!
            {
                "id": "SCRATCH-01", "kind": "scratch", "internal": True,
                "text": "INTERNAL_AI_SCRATCH_DO_NOT_SHOW: tried 4 fake websites before picking Nordwand",
                "status": "active",
            },
        ],
        "decisions": [
            {
                "id": "DEC-GYM", "question": "维也纳抱石馆首选", "choice": "Nordwand Bloc（U4 直达、晚间开到 23:00）",
                "decided_by": "user", "must": True, "status": "active",
                "locked_paths": {"/blocks/blk-boulder-d1": {}},
            },
        ],
        "plan": {
            "id": "2027-02-vienna-alps-demo",
            "places": [
                {"id": "pl-nordwand", "name": "Nordwand Bloc", "hours_source": {"evidence_id": "EV-NW-HOURS"}},
                {"id": "pl-alpha", "name": "Alpha Peak Gondola", "hours_source": {"evidence_id": "EV-ALPHA-PASS"}},
            ],
            "days": [
                {
                    "date": "2027-02-12",
                    "plans": [{"tracks": [{"blocks": [
                        {"id": "blk-boulder-d1", "kind": "visit", "place": "pl-nordwand", "text": "Nordwand Bloc 抱石", "certainty": "fixed", "evidence_ids": ["EV-NW-PRICE", "EV-NW-HOURS"]},
                    ]}]}],
                },
                {
                    "date": "2027-02-13",
                    "plans": [{"tracks": [{"blocks": [
                        {"id": "blk-train-d2", "kind": "travel", "text": "08:40 城际列车赴雪区", "certainty": "unknown"},
                        {"id": "blk-ski-d2", "kind": "visit", "place": "pl-alpha", "text": "Alpha Peak 首日滑雪", "certainty": "fixed", "evidence_ids": ["EV-ALPHA-PASS"]},
                    ]}]}],
                },
                {
                    "date": "2027-02-14",
                    "plans": [{"tracks": [{"blocks": [
                        {"id": "blk-ski-d3", "kind": "visit", "text": "Beta Valley 轻松巡航日", "certainty": "estimated", "evidence_ids": ["EV-BETA-PASS"]},
                    ]}]}],
                },
            ],
            "bookings": [
                {
                    "id": "bk-chalet", "date": "2027-02-13", "kind": "stay", "what": "Timberline Chalet (2 nights)",
                    "status": "to_book", "fares": [{"id": "chalet_night", "evidence_id": "EV-CHALET"}],
                },
            ],
        },
        "evidence": [
            {
                "id": "EV-NW-PRICE", "type": "fare", "source": "nordwand-bloc.example.invalid",
                "url": "https://nordwand-bloc.example.invalid/prices",
                "claim": "Nordwand Bloc 单次票 €16.50 / 租鞋 €4.50",
                "quote": "Single adult entry EUR 16.50; shoes EUR 4.50",
                "fetched_at": "2026-12-17T11:00:00+00:00", "counts_as_checked": True, "stale": False,
            },
            {
                "id": "EV-NW-HOURS", "type": "opening_hours", "source": "nordwand-bloc.example.invalid",
                "url": "https://nordwand-bloc.example.invalid/hours",
                "claim": "Nordwand Bloc 每日 09:00–23:00 营业",
                "quote": "Mon–Sun 09:00–23:00",
                "fetched_at": "2026-12-17T11:00:00+00:00", "counts_as_checked": True, "stale": False,
            },
            {
                "id": "EV-ALPHA-PASS", "type": "fare", "source": "alpha-peak.example.invalid",
                "url": "https://alpha-peak.example.invalid/tickets",
                "claim": "Alpha Peak 成人单日雪票 €64.00",
                "quote": "Adult 1-day lift pass: EUR 64.00",
                "fetched_at": "2026-12-17T10:00:00+00:00", "counts_as_checked": True, "stale": False,
            },
            {
                "id": "EV-BETA-PASS", "type": "fare", "source": "beta-valley.example.invalid",
                "url": "https://beta-valley.example.invalid/prices",
                "claim": "Beta Valley 成人单日雪票 €52.00",
                "quote": "Standard day pass EUR 52.00",
                "fetched_at": "2026-12-17T10:00:00+00:00", "counts_as_checked": True, "stale": False,
            },
            {
                "id": "EV-CHALET", "type": "fare", "source": "timberline-stay.example.invalid",
                "url": "https://timberline-stay.example.invalid/rates",
                "claim": "Timberline Chalet 双人间 €115.00/晚（超 12h 待复核）",
                "quote": "Double room EUR 115.00 / night",
                "fetched_at": "2026-12-16T08:00:00+00:00", "counts_as_checked": True, "stale": True,
            },
        ],
        "pending_checks": [
            {
                "id": "CHK-TRAIN-0840", "status": "open",
                "text": "08:40 城际列车冬季时刻表与站台换乘余量待官网复核",
                "due_at": "2027-02-01T12:00:00+00:00",
                "consequence": "若 08:40 班次取消需顺延至 09:40 班次",
                "target": {"block_id": "blk-train-d2"},
            },
            {
                "id": "CHK-CHALET-RECHECK", "status": "open",
                "text": "Timberline Chalet 房价证据已超过 12 小时，下单前需刷新实价",
                "due_at": "2027-01-15T12:00:00+00:00",
                "consequence": "雪季周末房价可能上浮",
                "target": {"booking_id": "bk-chalet"},
            },
        ],
        # Top-level AI reasoning & intermediate comparison drafts that MUST be stripped!
        "ai_scratch": ["Let me compare 6 random ski passes step by step...", "Draft thought #2"],
        "reasoning_trace": [{"step": 1, "thought": "SECRET_CHAIN_OF_THOUGHT_TOKEN"}],
        "price_comparison_drafts": [{"rough": "maybe 60 eur"}],
    }


def fictional_budget_pagedoc() -> PageDoc:
    return PageDoc.model_validate({
        "slug": "budget",
        "kind": "module",
        "title": {"zh": "双雪场预算计算器", "en": "Dual-Resort Budget Calculator"},
        "summary": {
            "zh": "支持按天自由切换 Alpha Peak / Beta Valley 雪票，一键恢复默认并自动在本机保存；所有价格绑定已核账本。",
            "en": "Switch daily between Alpha Peak and Beta Valley passes with one-click defaults and local persistence.",
        },
        "pin_nav": True,
        "placement": "nav",
        "controls": [
            {"key": "people", "label": {"zh": "出行人数", "en": "Travelers"}, "type": "slider", "default": 2, "min": 1, "max": 6, "unit": "人"},
            {"key": "nights", "label": {"zh": "住宿晚数", "en": "Hotel nights"}, "type": "number", "default": 2, "min": 1, "max": 7, "unit": "晚"},
            {"key": "need_rental", "label": {"zh": "需要租雪具", "en": "Rent ski gear"}, "type": "toggle", "default": True},
        ],
        "assumptions": {
            "mountain_lunch": {
                "label": {"zh": "雪场山顶简餐（估算）", "en": "Mountain hut lunch (est.)"},
                "amount_minor": 1800,
                "currency": "EUR",
                "note": {"zh": "无官网定价，按人均每顿 €18 估算", "en": "Estimated at €18/person without official menu"},
            },
        },
        "formulas": {
            "rental_cost": "if_else(need_rental, people * ski_rental_day * (1 + 1 + 1), 0)",
            "stay_cost": "ceil_div(people, 2) * nights * chalet_night",
            "lunch_est": "people * mountain_lunch * (1 + 1 + 1)",
            "flex_daily_total": "people * (day1_pass + day2_pass + day3_pass) + rental_cost + stay_cost + lunch_est",
            "alpha_combo_total": "people * alpha_3day_pass + rental_cost + stay_cost + lunch_est",
        },
        "blocks": [
            {
                "type": "budget_calc",
                "title": {"zh": "Alpha Peak × Beta Valley 三日预算对比", "en": "Alpha Peak vs Beta Valley 3-Day Cost"},
                "currency": "EUR",
                "winner_mode": "lowest",
                "daily_defaults": [
                    {
                        "day": "2027-02-13",
                        "label": {"zh": "第 1 天雪场", "en": "Ski Day 1"},
                        "control_key": "day1_pass",
                        "default_option": "alpha",
                        "options": [
                            {"id": "alpha", "label": {"zh": "Alpha Peak", "en": "Alpha Peak"}, "fare_id": "alpha_day_pass"},
                            {"id": "beta", "label": {"zh": "Beta Valley", "en": "Beta Valley"}, "fare_id": "beta_day_pass"},
                        ],
                    },
                    {
                        "day": "2027-02-14",
                        "label": {"zh": "第 2 天雪场", "en": "Ski Day 2"},
                        "control_key": "day2_pass",
                        "default_option": "beta",
                        "options": [
                            {"id": "alpha", "label": {"zh": "Alpha Peak", "en": "Alpha Peak"}, "fare_id": "alpha_day_pass"},
                            {"id": "beta", "label": {"zh": "Beta Valley", "en": "Beta Valley"}, "fare_id": "beta_day_pass"},
                        ],
                    },
                    {
                        "day": "2027-02-15",
                        "label": {"zh": "第 3 天雪场", "en": "Ski Day 3"},
                        "control_key": "day3_pass",
                        "default_option": "beta",
                        "options": [
                            {"id": "alpha", "label": {"zh": "Alpha Peak", "en": "Alpha Peak"}, "fare_id": "alpha_day_pass"},
                            {"id": "beta", "label": {"zh": "Beta Valley", "en": "Beta Valley"}, "fare_id": "beta_day_pass"},
                        ],
                    },
                ],
                "scenarios": [
                    {
                        "id": "flex_mix",
                        "label": {"zh": "按天灵活混滑方案", "en": "Flexible Daily Mix"},
                        "formula_ref": "flex_daily_total",
                        "badge": {"zh": "按天可调", "en": "Per-day flex"},
                        "fare_ids": ["alpha_day_pass", "beta_day_pass", "ski_rental_day", "chalet_night"],
                        "breakdown": [
                            {"label": {"zh": "雪具租赁合计", "en": "Ski gear rental"}, "formula_ref": "rental_cost"},
                            {"label": {"zh": "木屋住宿（拼双人间）", "en": "Chalet stay (double rooms)"}, "formula_ref": "stay_cost"},
                            {"label": {"zh": "山顶简餐估算", "en": "Mountain lunch estimate"}, "assumption_key": "mountain_lunch"},
                        ],
                    },
                    {
                        "id": "alpha_3d",
                        "label": {"zh": "Alpha Peak 3 日联票方案", "en": "Alpha Peak 3-Day Combo"},
                        "formula_ref": "alpha_combo_total",
                        "badge": {"zh": "高难度雪道", "en": "Steep terrain"},
                        "fare_ids": ["alpha_3day_pass", "ski_rental_day", "chalet_night"],
                        "breakdown": [
                            {"label": {"zh": "Alpha 3 日通票（单人）", "en": "Alpha 3-day pass (pp)"}, "fare_id": "alpha_3day_pass"},
                            {"label": {"zh": "雪具租赁合计", "en": "Ski gear rental"}, "formula_ref": "rental_cost"},
                            {"label": {"zh": "木屋住宿（拼双人间）", "en": "Chalet stay (double rooms)"}, "formula_ref": "stay_cost"},
                        ],
                    },
                ],
            },
        ],
    })


def fictional_bouldering_pagedoc() -> PageDoc:
    return PageDoc.model_validate({
        "slug": "vienna-bouldering",
        "kind": "topic",
        "title": {"zh": "维也纳抱石攀岩馆专题", "en": "Vienna Bouldering Gyms"},
        "summary": {
            "zh": "结合你在规划中多次提到的抱石兴趣，汇总三家虚构示例岩馆的已核票价、租鞋费、营业时间与地铁可达性。",
            "en": "Curated comparison and recommendation of fictional Vienna bouldering gyms with verified ledger prices and hours.",
        },
        "pin_nav": True,
        "placement": "nav",
        "topic_key": "vienna_bouldering",
        "triggered_by": "frequent_topic",
        "blocks": [
            {
                "type": "spot_cards",
                "title": {"zh": "三家抱石馆核心速览与推荐", "en": "Three Gyms at a Glance"},
                "topic_tag": "bouldering",
                "cards": [
                    {
                        "id": "nordwand-bloc",
                        "name": "Nordwand Bloc",
                        "area": "1090 Alsergrund · U4 Friedensbrücke",
                        "entry_fare_id": "nordwand_entry",
                        "rental_fare_id": "nordwand_shoes",
                        "hours_evidence_id": "EV-NW-HOURS",
                        "hours_text": "每日 09:00–23:00",
                        "transit": {"zh": "地铁 U4 步行 4 分钟", "en": "4 min walk from U4"},
                        "highlights": [
                            {"zh": "定线每周更新两次，V2–V6 过渡平滑", "en": "Routes reset twice weekly; smooth V2–V6 progression"},
                            {"zh": "23:00 关门，适合逛完博物馆晚间加练", "en": "Open until 23:00 for post-museum evening sessions"},
                        ],
                        "recommended": True,
                        "recommend_reason": {"zh": "地铁直达＋晚间营业最长＋已核价格新鲜", "en": "Direct metro, latest hours, fresh verified prices"},
                        "url": "https://nordwand-bloc.example.invalid",
                    },
                    {
                        "id": "donau-boulder",
                        "name": "Donau Boulder",
                        "area": "1020 Leopoldstadt · U1 Vorgartenstraße",
                        "entry_fare_id": "donau_entry",
                        "rental_fare_id": "donau_shoes",
                        "hours_evidence_id": "EV-DN-HOURS",
                        "hours_text": "周一至五 08:00–22:30，周末 09:00–21:00",
                        "transit": {"zh": "地铁 U1 步行 6 分钟", "en": "6 min walk from U1"},
                        "highlights": [
                            {"zh": "早鸟友好（08:00 开门），单次票最低", "en": "Early 08:00 opening and lowest single-entry price"},
                            {"zh": "大片平衡板与新手友好屋檐区", "en": "Large slab section and beginner-friendly overhangs"},
                        ],
                        "url": "https://donau-boulder.example.invalid",
                    },
                    {
                        "id": "prater-hang",
                        "name": "Prater Hang",
                        "area": "1030 Landstraße · S-Bahn Wien Mitte",
                        "entry_fare_id": "prater_entry",
                        "rental_fare_id": "prater_shoes",
                        "hours_evidence_id": "EV-PR-HOURS",
                        "hours_text": "每日 10:00–22:00",
                        "transit": {"zh": "S-Bahn / U3 Wien Mitte 步行 9 分钟", "en": "9 min walk from Wien Mitte"},
                        "highlights": [
                            {"zh": "竞赛级大仰角与 MoonBoard / KilterBoard 齐全", "en": "Comp-style steep walls plus MoonBoard & KilterBoard"},
                            {"zh": "票价证据已超 12h，出发前建议点「出处」复核", "en": "Fare evidence >12h old; re-check before going"},
                        ],
                        "url": "https://prater-hang.example.invalid",
                    },
                ],
            },
            {
                "type": "comparison_table",
                "title": {"zh": "岩馆横向指标对比表", "en": "Side-by-Side Comparison"},
                "columns": [
                    {"key": "entry", "label": {"zh": "单次票", "en": "Day pass"}},
                    {"key": "shoes", "label": {"zh": "租鞋", "en": "Shoes"}},
                    {"key": "hours", "label": {"zh": "营业时间", "en": "Hours"}},
                    {"key": "style", "label": {"zh": "线路风格", "en": "Route style"}},
                ],
                "rows": [
                    {
                        "id": "nw", "label": {"zh": "Nordwand Bloc", "en": "Nordwand Bloc"}, "recommended": True,
                        "cells": {
                            "entry": {"fare_id": "nordwand_entry"},
                            "shoes": {"fare_id": "nordwand_shoes"},
                            "hours": {"evidence_id": "EV-NW-HOURS"},
                            "style": "均衡综合 / Balanced",
                        },
                    },
                    {
                        "id": "dn", "label": {"zh": "Donau Boulder", "en": "Donau Boulder"},
                        "cells": {
                            "entry": {"fare_id": "donau_entry"},
                            "shoes": {"fare_id": "donau_shoes"},
                            "hours": {"evidence_id": "EV-DN-HOURS"},
                            "style": "平衡技术 / Slab & technical",
                        },
                    },
                    {
                        "id": "pr", "label": {"zh": "Prater Hang", "en": "Prater Hang"},
                        "cells": {
                            "entry": {"fare_id": "prater_entry"},
                            "shoes": {"fare_id": "prater_shoes"},
                            "hours": {"evidence_id": "EV-PR-HOURS"},
                            "style": "大仰角训练板 / Steep & boards",
                        },
                    },
                ],
            },
            {
                "type": "decision_matrix",
                "title": {"zh": "综合推荐评分矩阵（满分 5 分）", "en": "Weighted Recommendation Matrix (1–5)"},
                "criteria": [
                    {"key": "transit", "label": {"zh": "地铁便利", "en": "Transit"}, "weight": 3},
                    {"key": "routes", "label": {"zh": "线路丰富度", "en": "Routes"}, "weight": 2},
                    {"key": "value", "label": {"zh": "性价比", "en": "Value"}, "weight": 2},
                    {"key": "hours", "label": {"zh": "晚间友好", "en": "Late hours"}, "weight": 1},
                ],
                "options": [
                    {
                        "id": "nordwand", "label": {"zh": "Nordwand Bloc", "en": "Nordwand Bloc"},
                        "scores": {"transit": 5, "routes": 5, "value": 4, "hours": 5},
                        "summary": {"zh": "综合首选：行程间隙最省时间", "en": "Best overall fit for city itinerary gaps"},
                        "fare_ids": ["nordwand_entry", "nordwand_shoes"],
                        "recommended": True,
                    },
                    {
                        "id": "donau", "label": {"zh": "Donau Boulder", "en": "Donau Boulder"},
                        "scores": {"transit": 4, "routes": 4, "value": 5, "hours": 4},
                        "summary": {"zh": "性价比与早场首选", "en": "Best value and early morning option"},
                        "fare_ids": ["donau_entry", "donau_shoes"],
                    },
                    {
                        "id": "prater", "label": {"zh": "Prater Hang", "en": "Prater Hang"},
                        "scores": {"transit": 3, "routes": 5, "value": 3, "hours": 4},
                        "summary": {"zh": "适合高阶力量板专项", "en": "Best for advanced steep training boards"},
                        "fare_ids": ["prater_entry", "prater_shoes"],
                    },
                ],
            },
        ],
    })


def fictional_evidence_pagedoc() -> PageDoc:
    return PageDoc.model_validate({
        "slug": "evidence",
        "kind": "graph",
        "title": {"zh": "需求记录与证据图谱", "en": "Requirements & Evidence Graph"},
        "summary": {
            "zh": "直观查看每条个人要求是否已在行程中落实、每笔价格与营业时间的官方出处，以及尚未核实的缺口（默认隐藏 AI 中间比价过程）。",
            "en": "Trace how each requirement maps to scheduled blocks, official evidence sources, and open gaps (AI scratch hidden).",
        },
        "pin_nav": True,
        "placement": "nav",
        "blocks": [
            {
                "type": "evidence_graph",
                "title": {"zh": "需求满足 · 证据出处 · 未核缺口关系图", "en": "Traceability Graph"},
                "include_unverified_gaps": True,
                "hide_ai_process": True,
            },
        ],
    })


# ---------------------------------------------------------------------------
# 1. expr.py: lexical security, depth <= 24, overflow/div-zero, Python==JS
# ---------------------------------------------------------------------------

def test_expr_operators_and_whitelist_security():
    assert len(OPERATORS) == 12
    ast = parse_formula("people * (days * lift_day + stay_night) + rental")
    env = {"people": 2, "days": 3, "lift_day": 6400, "stay_night": 11500, "rental": 5800}
    assert eval_ast(ast, env) == 2 * (3 * 6400 + 11500) + 5800

    assert eval_ast(parse_formula("min(a, b, c)"), {"a": 500, "b": 200, "c": 900}) == 200
    assert eval_ast(parse_formula("max(a, b)"), {"a": 500, "b": 200}) == 500
    assert eval_ast(parse_formula("sum(a, b, c)"), {"a": 100, "b": 250, "c": 50}) == 400
    assert eval_ast(parse_formula("clamp(x, 0, 10000)"), {"x": 15000}) == 10000
    assert eval_ast(parse_formula("clamp(x, 0, 10000)"), {"x": -50}) == 0
    assert eval_ast(parse_formula("if_else(has_card, disc, full)"), {"has_card": True, "disc": 4500, "full": 6400}) == 4500
    assert eval_ast(parse_formula("if_else(has_card, disc, full)"), {"has_card": False, "disc": 4500, "full": 6400}) == 6400
    assert eval_ast(parse_formula("ceil_div(people, 2)"), {"people": 3}) == 2
    assert eval_ast(parse_formula("round(7 / 2)"), {}) == 4
    assert eval_ast(parse_formula("round_div(total, 0)"), {"total": 5000}) == 0  # safe div by zero
    assert eval_ast(parse_formula("ceil_div(total, 0)"), {"total": 5000}) == 0

    malicious = [
        "__import__('os').system('id')",
        "eval('1+1')",
        "Function('return 1')()",
        "a.b + 1",
        "1; 2",
        "[x for x in items]",
        "a[0]",
        "1.5 * price",
        "pow(2, 64)",
        "_secret + 1",
        "window + 1",
        "",
    ]
    for bad in malicious:
        with pytest.raises(FormulaSyntaxError, match="."):
            parse_formula(bad)


def test_expr_depth_cap_24_and_overflow_guard():
    # Exactly 24 nested parens passes; 25 fails.
    ok_parens = "(" * 24 + "x" + ")" * 24
    assert eval_ast(parse_formula(ok_parens), {"x": 42}) == 42
    bad_parens = "(" * 25 + "x" + ")" * 25
    with pytest.raises(FormulaDepthError):
        parse_formula(bad_parens)

    # Nested function calls exceeding depth 24 fail.
    deep_call = "x"
    for _ in range(25):
        deep_call = f"min({deep_call}, 100)"
    with pytest.raises(FormulaDepthError):
        parse_formula(deep_call)

    # Hand-crafted AST of depth 25 fails in eval_ast too.
    node: dict = {"$const": 1}
    for _ in range(25):
        node = {"op": "add", "args": [node, {"$const": 1}]}
    assert ast_depth(node) > MAX_AST_DEPTH
    with pytest.raises(FormulaDepthError):
        eval_ast(node, {})

    # Float in env & integer overflow rejected.
    with pytest.raises(FormulaEvalError):
        eval_ast(parse_formula("x + 1"), {"x": 12.5})  # type: ignore[dict-item]
    with pytest.raises(FormulaEvalError):
        eval_ast(parse_formula("a * b"), {"a": 10**9, "b": 10**9})


def test_python_and_embedded_js_evaluator_exact_cent_parity(tmp_path):
    """Run Node directly on ISLAND_RUNTIME_JS and verify cent-for-cent exact parity with Python eval_ast."""
    js_file = tmp_path / "runtime.js"
    js_file.write_text(ISLAND_RUNTIME_JS, encoding="utf-8")

    cases = [
        ("people * (days * lift_day + stay_night) + rental", {"people": 3, "days": 4, "lift_day": 6450, "stay_night": 11500, "rental": 8700}),
        ("round(7 / 2)", {}),
        ("round(-7 / 2)", {}),
        ("round_div(8, 3)", {}),
        ("round_div(7, 3)", {}),
        ("round_div(100, 0)", {}),
        ("ceil_div(5, 2)", {}),
        ("ceil_div(4, 2)", {}),
        ("ceil_div(-5, 2)", {}),
        ("ceil_div(100, 0)", {}),
        ("clamp(x, 0, 10000)", {"x": 12345}),
        ("clamp(x, 0, 10000)", {"x": -99}),
        ("if_else(has_card and people >= 2, disc * people, full * people)", {"has_card": True, "people": 2, "disc": 4950, "full": 6400}),
        ("if_else(a < b or c != d, min(a, b), max(c, d))", {"a": 100, "b": 200, "c": 50, "d": 50}),
        ("sum(a, b, c) - min(a, b, c)", {"a": 1650, "b": 450, "c": 1800}),
    ]
    payload = []
    expected = []
    for expr, env in cases:
        ast = parse_formula(expr)
        expected.append(eval_ast(ast, env))
        payload.append({"ast": ast, "env": env})

    driver = (
        f"const rt = require({json.dumps(str(js_file))});\n"
        f"const cases = {json.dumps(payload)};\n"
        "const out = cases.map(c => rt.evalAst(c.ast, c.env, {}, 1, {}));\n"
        "process.stdout.write(JSON.stringify(out));\n"
    )
    proc = subprocess.run(["node", "-e", driver], capture_output=True, text=True, check=True)
    js_results = json.loads(proc.stdout)
    assert js_results == expected


# ---------------------------------------------------------------------------
# 2. SpecLedgerGuard: bare prices, readable fixes, 2-strike degradation, privacy
# ---------------------------------------------------------------------------

def test_guard_blocks_bare_prices_with_suggestions_and_degrades_after_two_failures():
    ledger = fictional_ledger()
    bad_doc = PageDoc.model_validate({
        "slug": "bad-ski",
        "kind": "topic",
        "title": "Unverified Ski Calc",
        "controls": [{"key": "people", "label": "People", "default": 2}],
        "formulas": {"total": "people * 6800"},  # bare price literal!
        "blocks": [
            {
                "type": "budget_calc",
                "scenarios": [{"id": "s1", "label": "S1", "formula_ref": "total", "fare_ids": ["nonexistent_pass"]}],
            },
            {
                "type": "spot_cards",
                "cards": [{"id": "c1", "name": "Fake Gym", "area": "1010", "price_text": "Entry €19.50"}],
            },
        ],
    })

    # Attempt 0 and 1: refused with readable field paths & suggested_fare_ids.
    for strikes in (0, 1):
        with pytest.raises(CanvasGuardError) as caught:
            compile_pagedoc(bad_doc, ledger, consecutive_failures=strikes)
        refusals = caught.value.refusals
        paths = {r.field_path for r in refusals}
        codes = {r.code for r in refusals}
        assert "formulas.total" in paths
        assert "blocks.0.scenarios.0.fare_ids.nonexistent_pass" in paths
        assert "blocks.1.cards.0.price_text" in paths
        assert {"bare_price_in_canvas", "unknown_fare_id"} <= codes
        assert all(r.suggested_fare_ids for r in refusals)
        assert all(r.fix_hint for r in refusals)

    # Attempt >= 2: automatically degrades to a read-only verified ledger comparison table (no deadlock).
    degraded = compile_pagedoc(bad_doc, ledger, consecutive_failures=2)
    assert degraded.degraded is True
    assert degraded.render_ir["degraded"] is True
    assert degraded.render_ir["state"]["formulas"] == {}
    assert "ComparisonTable" in json.dumps(degraded.render_ir["elements"])
    assert "6800" not in degraded.fallback_markdown


def test_guard_blocks_privacy_leaks_and_never_degrades_past_them():
    ledger = fictional_ledger()
    leaking_doc = PageDoc.model_validate({
        "slug": "leak-test",
        "kind": "topic",
        "title": "Notes",
        "blocks": [
            {"type": "markdown_note", "body": "My token is sk-proj1234567890abcdefghij12345 and PNR: ZX93KD7"},
        ],
    })
    # Even with consecutive_failures=5, privacy violations MUST NEVER degrade/pass.
    with pytest.raises(CanvasGuardError) as caught:
        compile_pagedoc(leaking_doc, ledger, consecutive_failures=5)
    assert caught.value.privacy_findings
    assert any(r.code == "privacy_blocked" for r in caught.value.refusals)


def test_schema_enforces_decoupled_branding():
    with pytest.raises(ValueError, match="Decoupled Branding"):
        PageDoc.model_validate({
            "slug": "styled-page",
            "kind": "topic",
            "title": "Styled",
            "blocks": [{"type": "markdown_note", "body": "Hi", "color": "#ff00ff"}],
        })


# ---------------------------------------------------------------------------
# 3. evidence_graph: AI process stripping, edges, gap summary
# ---------------------------------------------------------------------------

def test_evidence_graph_strips_ai_process_and_computes_gaps():
    graph = build_evidence_graph(fictional_trip_snapshot())
    serialized = json.dumps(graph, ensure_ascii=False)
    assert "INTERNAL_AI_SCRATCH_DO_NOT_SHOW" not in serialized
    assert "SECRET_CHAIN_OF_THOUGHT_TOKEN" not in serialized
    assert "maybe 60 eur" not in serialized

    kinds = {n["kind"] for n in graph["nodes"]}
    assert kinds == {"requirement", "plan_item", "evidence", "pending"}
    rels = {e["relation"] for e in graph["edges"]}
    assert rels == {"satisfies", "backed_by", "unverified_gap"}

    summary = graph["summary"]
    assert summary["stripped_process_count"] >= 4
    assert summary["open_gaps"] >= 2
    assert summary["satisfied_requirements"] >= 3
    assert 0.0 < summary["verified_ratio"] < 1.0


# ---------------------------------------------------------------------------
# 4. islands.py: <=2 vs >=3 nav collapse, <12KB gzip, zero eval/CDN, R-18, showcase
# ---------------------------------------------------------------------------

def test_islands_nav_collapse_threshold_2_inline_vs_3_drawer_and_extra_links():
    ledger = fictional_ledger()
    snapshot = fictional_trip_snapshot()
    budget = compile_pagedoc(fictional_budget_pagedoc(), ledger, trip_snapshot=snapshot)
    evidence = compile_pagedoc(fictional_evidence_pagedoc(), ledger, trip_snapshot=snapshot)
    t1 = compile_pagedoc(fictional_bouldering_pagedoc(), ledger)
    t2 = compile_pagedoc(PageDoc.model_validate({
        "slug": "coffee-guide", "kind": "topic", "title": {"zh": "维也纳咖啡馆", "en": "Vienna Cafes"},
        "blocks": [{"type": "markdown_note", "body": "Fictional cafe summary."}],
    }), ledger)
    t3 = compile_pagedoc(PageDoc.model_validate({
        "slug": "ski-gear", "kind": "topic", "title": {"zh": "雪具租赁指南", "en": "Ski Gear Guide"},
        "blocks": [{"type": "markdown_note", "body": "Fictional gear summary."}],
    }), ledger)

    extra = [
        {"href": "https://example.invalid/transit", "title": {"zh": "交通贴士", "en": "Transit tips"}},
        {"href": "javascript:alert(1)", "title": "XSS"},  # must be dropped
    ]

    # Case A: 2 pinned topics -> inline directly in <nav>, NO drawer.
    manifest_2 = build_site_manifest([budget, evidence, t1, t2], extra_links=extra)
    assert manifest_2["topic_drawer"] is False
    assert [t["slug"] for t in manifest_2["direct_topics"]] == ["vienna-bouldering", "coffee-guide"]
    assert manifest_2["drawer_topics"] == []
    assert len(manifest_2["extra_links"]) == 1  # javascript: dropped

    pages_2 = render_canvas_pages([budget, evidence, t1, t2], extra_links=extra)
    html_2 = pages_2["budget.html"]
    assert "data-topic-drawer" not in html_2
    assert 'href="vienna-bouldering.html"' in html_2 and 'href="coffee-guide.html"' in html_2
    assert 'href="https://example.invalid/transit"' in html_2
    assert "javascript:alert" not in html_2
    # Fixed modules appear BEFORE topics in <nav>.
    nav_part = html_2.split("<nav", 1)[1].split("</nav>", 1)[0]
    assert nav_part.index('href="budget.html"') < nav_part.index('href="vienna-bouldering.html"')

    # Case B: 3 pinned topics -> collapsed into drawer.
    manifest_3 = build_site_manifest([budget, evidence, t1, t2, t3], extra_links=extra)
    assert manifest_3["topic_drawer"] is True
    assert manifest_3["direct_topics"] == []
    assert [t["slug"] for t in manifest_3["drawer_topics"]] == ["vienna-bouldering", "coffee-guide", "ski-gear"]

    pages_3 = render_canvas_pages([budget, evidence, t1, t2, t3], extra_links=extra)
    html_3 = pages_3["budget.html"]
    assert "data-topic-drawer" in html_3
    assert "More topics (3)" in html_3 and "更多专题 (3)" in html_3


def test_islands_runtime_budget_zero_eval_zero_cdn_and_full_fictional_showcase():
    gz_size = island_runtime_gzip_bytes()
    assert gz_size < MAX_RUNTIME_GZIP_BYTES, f"Island runtime gzip {gz_size} B >= {MAX_RUNTIME_GZIP_BYTES} B"

    # Zero eval / new Function / remote CDN script scan.
    assert "eval(" not in ISLAND_RUNTIME_JS
    assert "new Function" not in ISLAND_RUNTIME_JS
    assert re.search(r"\bFunction\s*\(", ISLAND_RUNTIME_JS) is None

    ledger = fictional_ledger()
    snapshot = fictional_trip_snapshot()
    compiled = [
        compile_pagedoc(fictional_budget_pagedoc(), ledger, trip_snapshot=snapshot, trip_id="2027-02-vienna-alps-demo"),
        compile_pagedoc(fictional_bouldering_pagedoc(), ledger, trip_snapshot=snapshot, trip_id="2027-02-vienna-alps-demo"),
        compile_pagedoc(fictional_evidence_pagedoc(), ledger, trip_snapshot=snapshot, trip_id="2027-02-vienna-alps-demo"),
    ]

    # Verify all 3 compiler targets exist & exact computed defaults match hand math.
    budget_page = compiled[0]
    assert budget_page.contains_assumption is True
    assert budget_page.mcp_app_payload["uri"] == "ui://tripwright/2027-02-vienna-alps-demo/budget"
    assert budget_page.miniapp_payload["slug"] == "budget"
    # Hand math: people=2, nights=2, need_rental=True, days=(alpha 6400, beta 5200, beta 5200)
    # rental = 2 * 2900 * 3 = 17400; stay = ceil(2/2)*2*11500 = 23000; lunch = 2*1800*3 = 10800
    # flex = 2*(6400+5200+5200) + 17400 + 23000 + 10800 = 33600 + 51200 = 84800 (€848.00)
    # alpha3d = 2*17400 + 51200 = 34800 + 51200 = 86000 (€860.00)
    assert budget_page.render_ir["state"]["computedDefaults"]["flex_daily_total"] == 84800
    assert budget_page.render_ir["state"]["computedDefaults"]["alpha_combo_total"] == 86000

    trip_meta = {
        "trip_id": "2027-02-vienna-alps-demo",
        "title": {"zh": "维也纳抱石 × 阿尔卑斯双雪场示例", "en": "Vienna Bouldering & Alps Ski Demo"},
    }
    pages = render_canvas_pages(compiled, trip_meta=trip_meta)
    assert set(pages) == {"budget.html", "vienna-bouldering.html", "evidence.html", "manifest.json"}

    for name, content in pages.items():
        if not name.endswith(".html"):
            continue
        assert "eval(" not in content
        assert "new Function" not in content
        assert not re.search(r"<script[^>]+src=['\"]https?://", content, re.I)
        assert not re.search(r"<link[^>]+href=['\"]https?://", content, re.I)
        assert scan_text(content, Policy(blocks=PUBLIC_BLOCKS)) == []

    # R-18 controls & assumption badge present in budget.html.
    b_html = pages["budget.html"]
    assert "恢复默认" in b_html and "改回默认" in b_html and "已改" in b_html
    assert "localStorage" in b_html
    assert "未核估算" in b_html and "Unverified estimate" in b_html

    # Fictional Vienna gyms present in vienna-bouldering.html.
    g_html = pages["vienna-bouldering.html"]
    assert "Nordwand Bloc" in g_html and "Donau Boulder" in g_html and "Prater Hang" in g_html

    # Evidence graph hides AI scratch and shows SVG + gaps.
    e_html = pages["evidence.html"]
    assert "<svg " in e_html
    assert "INTERNAL_AI_SCRATCH_DO_NOT_SHOW" not in e_html
    assert "SECRET_CHAIN_OF_THOUGHT_TOKEN" not in e_html

    # Preview bundle builds cleanly too.
    bundle = render_site_preview_bundle(compiled, trip_meta=trip_meta)
    assert "data-page-view=\"budget\"" in bundle
    assert "data-page-view=\"vienna-bouldering\"" in bundle
    assert "data-page-view=\"evidence\"" in bundle


def test_g6_g7_g8_g9_multicurrency_field_coverage_inline_fares_unverified_badge_and_outline_mode():
    from tripwright.genui.compiler import CanvasGuardError, compile_pagedoc
    from tripwright.genui.guard import LedgerFare, PriceLedger
    from tripwright.site.islands import island_runtime_gzip_bytes, render_canvas_pages

    ledger = PriceLedger(
        fares={
            "eur1": LedgerFare("eur1", 1490, "EUR", label="Day pass", evidence_id="ev1"),
            "czk1": LedgerFare("czk1", 35000, "CZK", label="Prague pass"),
            "noev": LedgerFare("noev", 1650, "EUR", label="No evidence"),
        },
        evidence={"ev1": {"id": "ev1", "url": "https://a.example", "quote": "EUR 14.90"}},
    )

    # G6: multi-currency prose & hidden fields blocked
    for bare in ("350 SEK", "350 kr", "350 CZK", "HUF 5000", "JPY 3000", "￥350", "35块", "3000日元", "35 pounds", "ab €\u200b35", "35&euro;"):
        with pytest.raises(CanvasGuardError):
            compile_pagedoc({"slug": "ab", "title": "t", "blocks": [{"type": "markdown_note", "body": bare}]}, ledger)
    with pytest.raises(CanvasGuardError):
        compile_pagedoc({"slug": "ab", "title": "只要 €35", "blocks": [{"type": "markdown_note", "body": "ok"}]}, ledger)
    with pytest.raises(CanvasGuardError):
        compile_pagedoc(
            {"slug": "ab", "title": "t", "blocks": [{"type": "spot_cards", "cards": [{"id": "a", "name": "n", "area": "a", "recommend_reason": "只要 €35"}]}]},
            ledger,
        )
    # Control default smuggling blocked
    with pytest.raises(CanvasGuardError):
        compile_pagedoc(
            {
                "slug": "ab",
                "title": "t",
                "controls": [{"key": "ticket", "label": "Ticket", "default": 3500}],
                "formulas": {"f": "ticket*2"},
                "blocks": [{"type": "budget_calc", "scenarios": [{"id": "a", "label": "A", "formula_ref": "f"}]}],
            },
            ledger,
        )

    # G7: cross-currency sum rejected
    with pytest.raises(CanvasGuardError) as cur_exc:
        compile_pagedoc(
            {
                "slug": "ab",
                "title": "t",
                "formulas": {"f": "eur1 + czk1"},
                "blocks": [{"type": "budget_calc", "scenarios": [{"id": "a", "label": "A", "formula_ref": "f"}]}],
            },
            ledger,
        )
    assert any(r.code == "currency_mismatch" for r in cur_exc.value.refusals)

    # G8: :fare[eur1] rendered to formatted price, never left raw
    compiled_inline = compile_pagedoc(
        {"slug": "ab", "title": "t", "blocks": [{"type": "markdown_note", "body": "单次票 :fare[eur1] 起"}]},
        ledger,
    )
    html_inline = render_canvas_pages([compiled_inline])["ab.html"]
    assert ":fare[eur1]" not in html_inline.split("<script")[0]
    assert "€14.90" in html_inline

    # G9: fare without evidence_id never labelled Verified
    compiled_noev = compile_pagedoc(
        {"slug": "ab", "title": "t", "blocks": [{"type": "spot_cards", "cards": [{"id": "a", "name": "n", "area": "a", "entry_fare_id": "noev"}]}]},
        ledger,
    )
    html_noev = render_canvas_pages([compiled_noev])["ab.html"]
    assert "€16.50" in html_noev
    assert "未附出处" in html_noev and "Unverified" in html_noev
    idx = html_noev.index("€16.50")
    assert "Verified" not in html_noev[idx:idx + 180]

    # Dual-mode evidence graph (swimlane + outline tree) & runtime still < 12KB gzip
    compiled_g = compile_pagedoc(
        {"slug": "eg", "kind": "graph", "title": "Graph", "blocks": [{"type": "evidence_graph"}]},
        ledger,
    )
    html_g = render_canvas_pages([compiled_g])["eg.html"]
    assert 'data-graph-view-btn="swimlane"' in html_g
    assert 'data-graph-view-btn="outline"' in html_g
    assert 'data-graph-pane="outline"' in html_g
    assert island_runtime_gzip_bytes() < 12 * 1024


def test_r2_currency_consistency_all_19_inline_fare_fields_dangling_ev_and_false_positives():
    import re
    from tripwright.genui.compiler import CanvasGuardError, compile_pagedoc
    from tripwright.genui.guard import LedgerFare, PriceLedger
    from tripwright.site.islands import render_canvas_pages

    ledger = PriceLedger(
        fares={
            "eur1": LedgerFare("eur1", 1490, "EUR", label="Day pass", evidence_id="ev1"),
            "czk1": LedgerFare("czk1", 35000, "CZK", label="Prague pass"),
            "dang": LedgerFare("dang", 2000, "EUR", label="Dangling", evidence_id="no-such-ev"),
            "noev": LedgerFare("noev", 9999, "EUR", label="No evidence"),
        },
        evidence={"ev1": {"id": "ev1", "url": "https://a.example", "quote": "EUR 14.90"}},
    )
    vis = lambda c: re.sub(r"<script.*?</script>", "", render_canvas_pages([c])["ab.html"], flags=re.S)
    tok = "单次 :fare[eur1] 起"
    bc = lambda **k: {"type": "budget_calc", "scenarios": [{"id": "a", "label": "A", "formula_ref": "f"}], **k}

    # Blocker 3: :fare[eur1] rendered in all 19 free-text fields (never left raw)
    field_cases = {
        "page title": {"slug": "ab", "title": tok, "blocks": [{"type": "markdown_note", "body": "x"}]},
        "page summary": {"slug": "ab", "title": "t", "summary": tok, "blocks": [{"type": "markdown_note", "body": "x"}]},
        "note title": {"slug": "ab", "title": "t", "blocks": [{"type": "markdown_note", "title": tok, "body": "x"}]},
        "note body": {"slug": "ab", "title": "t", "blocks": [{"type": "markdown_note", "body": tok}]},
        "spot name": {"slug": "ab", "title": "t", "blocks": [{"type": "spot_cards", "cards": [{"id": "a", "name": tok, "area": "a"}]}]},
        "spot title": {"slug": "ab", "title": "t", "blocks": [{"type": "spot_cards", "title": tok, "cards": [{"id": "a", "name": "n", "area": "a"}]}]},
        "spot reason": {"slug": "ab", "title": "t", "blocks": [{"type": "spot_cards", "cards": [{"id": "a", "name": "n", "area": "a", "recommend_reason": tok}]}]},
        "spot transit": {"slug": "ab", "title": "t", "blocks": [{"type": "spot_cards", "cards": [{"id": "a", "name": "n", "area": "a", "transit": tok}]}]},
        "spot highlights": {"slug": "ab", "title": "t", "blocks": [{"type": "spot_cards", "cards": [{"id": "a", "name": "n", "area": "a", "highlights": [tok]}]}]},
        "table cell": {"slug": "ab", "title": "t", "blocks": [{"type": "comparison_table", "columns": [{"key": "k", "label": "k"}], "rows": [{"id": "r", "label": "x", "cells": {"k": tok}}]}]},
        "table title": {"slug": "ab", "title": "t", "blocks": [{"type": "comparison_table", "title": tok, "columns": [{"key": "k", "label": "k"}], "rows": [{"id": "r", "label": "x", "cells": {"k": "v"}}]}]},
        "matrix summary": {"slug": "ab", "title": "t", "blocks": [{"type": "decision_matrix", "criteria": [{"key": "c", "label": "c"}], "options": [{"id": "o", "label": "o", "scores": {"c": 1}, "summary": tok}]}]},
        "matrix label": {"slug": "ab", "title": "t", "blocks": [{"type": "decision_matrix", "criteria": [{"key": "c", "label": "c"}], "options": [{"id": "o", "label": tok, "scores": {"c": 1}}]}]},
        "budget title": {"slug": "ab", "title": "t", "formulas": {"f": "eur1"}, "blocks": [bc(title=tok)]},
        "scenario label": {"slug": "ab", "title": "t", "formulas": {"f": "eur1"}, "blocks": [{"type": "budget_calc", "scenarios": [{"id": "a", "label": tok, "formula_ref": "f"}]}]},
        "scenario badge": {"slug": "ab", "title": "t", "formulas": {"f": "eur1"}, "blocks": [{"type": "budget_calc", "scenarios": [{"id": "a", "label": "A", "formula_ref": "f", "badge": tok}]}]},
        "breakdown label": {"slug": "ab", "title": "t", "formulas": {"f": "eur1"}, "blocks": [{"type": "budget_calc", "scenarios": [{"id": "a", "label": "A", "formula_ref": "f", "breakdown": [{"label": tok, "fare_id": "eur1"}]}]}]},
        "control label": {"slug": "ab", "title": "t", "controls": [{"key": "n", "label": tok, "default": 1}], "formulas": {"f": "eur1*n"}, "blocks": [bc()]},
        "graph node": {"slug": "ab", "title": "t", "blocks": [{"type": "evidence_graph", "graph": {"nodes": [{"id": "n", "kind": "requirement", "label": tok}], "edges": [], "summary": {}}}]},
    }
    for name, doc in field_cases.items():
        h = vis(compile_pagedoc(doc, ledger))
        assert ":fare[eur1]" not in h, f"Raw token leaked in {name}"
        assert "€14.90" in h, f"Formatted price missing in {name}"

    # Blocker 2: single-currency CZK inferred, wrong explicit currency refused, cross-currency scenario comparison refused
    czk_page = compile_pagedoc({"slug": "ab", "title": "t", "formulas": {"f": "czk1"}, "blocks": [bc()]}, ledger)
    czk_html = vis(czk_page)
    assert "CZK 350.00" in czk_html and "€350.00" not in czk_html
    assert "CZK 350.00" in czk_page.fallback_markdown

    with pytest.raises(CanvasGuardError) as m1:
        compile_pagedoc({"slug": "ab", "title": "t", "formulas": {"f": "eur1"}, "blocks": [bc(currency="CZK")]}, ledger)
    assert any(r.code == "currency_mismatch" for r in m1.value.refusals)

    with pytest.raises(CanvasGuardError) as m2:
        compile_pagedoc(
            {
                "slug": "ab",
                "title": "t",
                "formulas": {"f": "eur1", "g": "czk1"},
                "blocks": [{"type": "budget_calc", "scenarios": [{"id": "a", "label": "V", "formula_ref": "f"}, {"id": "b", "label": "P", "formula_ref": "g"}]}],
            },
            ledger,
        )
    assert any(r.code == "currency_mismatch" for r in m2.value.refusals)

    # Dangling evidence_id & inline no-evidence fare both labelled Unverified
    h_dang = vis(compile_pagedoc({"slug": "ab", "title": "t", "blocks": [{"type": "spot_cards", "cards": [{"id": "a", "name": "n", "area": "a", "entry_fare_id": "dang"}]}]}, ledger))
    assert "€20.00" in h_dang and "未附出处" in h_dang and "已核" not in h_dang[h_dang.index("€20.00"):h_dang.index("€20.00") + 180]
    h_in_noev = vis(compile_pagedoc({"slug": "ab", "title": "t", "blocks": [{"type": "markdown_note", "body": "价 :fare[noev] 起"}]}, ledger))
    assert "€99.99" in h_in_noev and "未附出处" in h_in_noev

    # Non-price prose using unambiguous units passes; all currency & homograph patterns blocked fail-closed
    for ok_txt in ("二层有 3 面岩板", "A 区 2 座场地", "行李限 50 lb", "5 项特性", "可带 2 张垫子"):
        compile_pagedoc({"slug": "ab", "title": "t", "blocks": [{"type": "markdown_note", "body": ok_txt}]}, ledger)
    for bad_ccy in ("35 zł", "350 Ft", "Fr. 35", "35 Franken", "35 HKD", "35人民币", "₺350", "₩5000"):
        with pytest.raises(CanvasGuardError):
            compile_pagedoc({"slug": "ab", "title": "t", "blocks": [{"type": "markdown_note", "body": bad_ccy}]}, ledger)


def test_r4_all_slots_currency_all_fields_reflection_exit_invariant_and_paired_bare_prices():
    import re
    from tripwright.genui.compiler import CanvasGuardError, compile_pagedoc
    from tripwright.genui.guard import LedgerFare, PriceLedger
    from tripwright.site.islands import _assert_no_raw_inline_fare_tokens, render_canvas_pages

    ledger = PriceLedger(
        fares={
            "eur1": LedgerFare("eur1", 1490, "EUR", label="Vienna pass", evidence_id="ev1"),
            "czk1": LedgerFare("czk1", 35000, "CZK", label="Prague pass", evidence_id="ev2"),
            "czk2": LedgerFare("czk2", 50000, "CZK", label="Prague weekend", evidence_id="ev2"),
            "noev": LedgerFare("noev", 9999, "EUR", label="No evidence"),
        },
        evidence={
            "ev1": {"id": "ev1", "url": "https://a.example", "quote": "EUR 14.90"},
            "ev2": {"id": "ev2", "url": "https://b.example", "quote": "CZK 350"},
        },
    )
    vis = lambda c: re.sub(r"<script.*?</script>", "", render_canvas_pages([c])["ab.html"], flags=re.S)

    # 1. All formula slots (two-scenario winner delta, breakdown, comparison_table cell) infer CZK and refuse wrong explicit EUR
    two_czk = compile_pagedoc(
        {
            "slug": "ab",
            "title": "t",
            "formulas": {"f1": "czk1", "f2": "czk2"},
            "blocks": [
                {
                    "type": "budget_calc",
                    "scenarios": [
                        {"id": "a", "label": "A", "formula_ref": "f1", "breakdown": [{"label": "Sub", "formula_ref": "f1"}]},
                        {"id": "b", "label": "B", "formula_ref": "f2"},
                    ],
                },
                {
                    "type": "comparison_table",
                    "columns": [{"key": "tot", "label": "Total"}],
                    "rows": [{"id": "r1", "label": "Prague", "cells": {"tot": {"formula_ref": "f1"}}}],
                },
            ],
        },
        ledger,
    )
    h_czk = vis(two_czk)
    assert "CZK 350.00" in h_czk and "CZK 500.00" in h_czk and "CZK 150.00" in h_czk
    assert "€350.00" not in h_czk and "€150.00" not in h_czk

    with pytest.raises(CanvasGuardError):
        compile_pagedoc(
            {
                "slug": "ab",
                "title": "t",
                "formulas": {"f1": "czk1"},
                "blocks": [
                    {
                        "type": "comparison_table",
                        "columns": [{"key": "tot", "label": "Total"}],
                        "rows": [{"id": "r1", "label": "Prague", "cells": {"tot": {"formula_ref": "f1", "currency": "EUR"}}}],
                    }
                ],
            },
            ledger,
        )
    with pytest.raises(CanvasGuardError):
        compile_pagedoc(
            {
                "slug": "ab",
                "title": "t",
                "formulas": {"f1": "czk1"},
                "blocks": [
                    {
                        "type": "budget_calc",
                        "scenarios": [{"id": "a", "label": "A", "formula_ref": "f1", "breakdown": [{"label": "Sub", "formula_ref": "f1", "currency": "EUR"}]}],
                    }
                ],
            },
            ledger,
        )
    # ControlOption with assumption=True and amount_minor must not raise AttributeError
    c_opt = compile_pagedoc(
        {
            "slug": "ab",
            "title": "t",
            "controls": [{"key": "c", "label": "C", "type": "select", "default": "x", "options": [{"value": "x", "label": "X", "assumption": True, "amount_minor": 300}]}],
            "formulas": {"f": "c"},
            "blocks": [{"type": "budget_calc", "scenarios": [{"id": "a", "label": "A", "formula_ref": "f"}]}],
        },
        ledger,
    )
    assert "€3.00" in vis(c_opt)

    # 2. All graph node kinds (requirement/plan_item/evidence/pending + consequence), ctrl.unit, and fallback_markdown expand :fare[...]
    tok = "票价 :fare[eur1] 起"
    graph_doc = compile_pagedoc(
        {
            "slug": "ab",
            "title": tok,
            "summary": tok,
            "controls": [{"key": "n", "label": "N", "default": 1, "unit": tok}],
            "formulas": {"f": "eur1*n"},
            "blocks": [
                {"type": "budget_calc", "scenarios": [{"id": "a", "label": "A", "formula_ref": "f"}]},
                {
                    "type": "evidence_graph",
                    "graph": {
                        "nodes": [
                            {"id": "r1", "kind": "requirement", "label": tok, "quote": tok, "status": "satisfied"},
                            {"id": "p1", "kind": "plan_item", "label": tok},
                            {"id": "e1", "kind": "evidence", "label": tok, "source": tok, "url": "https://a.example", "verified": True},
                            {"id": "g1", "kind": "pending", "label": tok, "consequence": tok},
                        ],
                        "edges": [
                            {"source": "r1", "target": "p1", "relation": "satisfies"},
                            {"source": "p1", "target": "e1", "relation": "backed_by"},
                            {"source": "p1", "target": "g1", "relation": "open_gap"},
                        ],
                        "summary": {},
                    },
                },
            ],
        },
        ledger,
    )
    h_graph = vis(graph_doc)
    assert ":fare[" not in h_graph and ":fare[" not in graph_doc.fallback_markdown
    assert "€14.90" in h_graph and "€14.90" in graph_doc.fallback_markdown
    with pytest.raises(RuntimeError):
        _assert_no_raw_inline_fare_tokens("<html><body>leaked :fare[eur1]</body></html>", "test.html")
    with pytest.raises(RuntimeError):
        _assert_no_raw_inline_fare_tokens("<html><body>leaked ：FARE [eur1]</body></html>", "test.html")
    with pytest.raises(RuntimeError):
        _assert_no_raw_inline_fare_tokens("<html><body>leaked &#58;fare[eur1]</body></html>", "test.html")
    with pytest.raises(RuntimeError):
        _assert_no_raw_inline_fare_tokens("<html><body>leaked :\u200bfare[eur1]</body></html>", "test.html")
    # Graph node id embedding :fare[...] (incl. case/fullwidth/space/entity variants) is rejected early at guard time with fix_hint
    for bad_nid in (": fare [eur1]", ":fare[eur1]", "n-:fare[czk1]", ":FARE[eur1]", "：fare[eur1]", ":fare [eur1]", "&#58;fare[ok_id]"):
        with pytest.raises(CanvasGuardError) as id_exc:
            compile_pagedoc(
                {"slug": "ab", "title": "t", "blocks": [{"type": "evidence_graph", "graph": {"nodes": [{"id": bad_nid, "kind": "requirement", "label": "ok"}], "edges": [], "summary": {}}}]},
                ledger,
            )
        assert any(r.code == "invalid_identifier" and r.fix_hint for r in id_exc.value.refusals), bad_nid

    # 3. Zero-exception fail-closed bare-price scan with NFKC fullwidth & traditional unit folding; exact 4-digit year boundary
    must_refuse = [
        "门票 50 pounds", "限时票 50 pounds", "重点：门票 50 pounds", "周末限定价 50 pounds",
        "Max price 50 pounds", "Bag storage 5 pounds",
        "Excess baggage 50 pounds", "Extra baggage: 30 pounds", "Overweight luggage 60 pounds",
        "Luggage 5 pounds per day", "baggage 12 pounds each way",
        "行李上限为 50 pounds，门票 €35", "luggage max 50 pounds, ticket €35",
        "350元年卡", "35元首次体验", "35元气水", "35元件套餐", "35元宵节套票", "35元旦特价票",
        "35块板鞋另算", "35块区内通票", "35块场地费", "35块区域通票", "35块电池租借", "35块砖墙体验课", "35 块 场地费",
        "1200.-", "35.-", "1899.-", "2101.-", "02026.-", "12000.-", "CHF 2026.-",
        "票价 35块", "35元",
        # Fullwidth digits/currency symbols & traditional 塊/圓 (NFKC + fold)
        "门票 ￥３５", "¥３５", "€３５", "３５元", "３５块", "３５€", "３５ EUR", "３５ ＥＵＲ",
        "€ ３５．５０", "＄１２０", "35塊", "35圓",
    ]
    for txt in must_refuse:
        with pytest.raises(CanvasGuardError, match="bare_price|Unverified") as bp_exc:
            compile_pagedoc({"slug": "ab", "title": "t", "blocks": [{"type": "markdown_note", "body": txt}]}, ledger)
        assert any(all(key in r.fix_hint for key in ("lb/kg", "amount_minor", "assumption_key"))
                   for r in bp_exc.value.refusals), txt
    for ok_txt in ("行李限 50 lb", "二层有 3 面岩板", "2 座场地", "5 项特性", "周一 10-22 点", "B2 层 12 条线", "距站 350 m", "1900.-", "2026.-", "2100.-"):
        compile_pagedoc({"slug": "ab", "title": "t", "blocks": [{"type": "markdown_note", "body": ok_txt}]}, ledger)

    # 4. Default-deny catch-all: graph node id/subtype/status/edge/summary & non-prose-looking fields across all blocks
    for payload_val in ("门票 €35", "门票 ￥３５", "35块场地费", "50 pounds"):
        graph_cases = [
            {"nodes": [{"id": payload_val, "kind": "plan_item", "label": "门票"}], "edges": [], "summary": {}},
            {"nodes": [{"id": payload_val, "kind": "plan_item"}], "edges": [], "summary": {}},
            {"nodes": [{"id": payload_val, "kind": "pending"}], "edges": [], "summary": {}},
            {"nodes": [{"id": "p1", "kind": "plan_item", "label": "门票", "subtype": payload_val}], "edges": [], "summary": {}},
            {"nodes": [{"id": "p1", "kind": "plan_item", "label": "门票", "extra_note": payload_val}], "edges": [], "summary": {}},
            {"nodes": [{"id": "p1", "kind": "plan_item", "label": "门票"}], "edges": [{"source": "p1", "target": "p1", "label": payload_val}], "summary": {}},
            {"nodes": [{"id": "p1", "kind": "plan_item", "label": "门票"}], "edges": [], "summary": {"headline": payload_val}},
        ]
        for g in graph_cases:
            with pytest.raises(CanvasGuardError) as g_exc:
                compile_pagedoc({"slug": "ab", "title": "t", "blocks": [{"type": "evidence_graph", "graph": g}]}, ledger)
            assert any(r.code == "bare_price_in_canvas" for r in g_exc.value.refusals), (payload_val, g)

    # Catch-all across other schema string fields (DailyDefaultItem.day, SpotCardsBlock.topic_tag, SpotCard.id, ControlSpec.default/option.value)
    other_field_docs = [
        {"slug": "ab", "title": "t", "topic_key": "€35", "blocks": [{"type": "markdown_note", "body": "ok"}]},
        {"slug": "ab", "title": "t", "controls": [{"key": "mode", "label": "m", "type": "select", "default": "€35", "options": [{"value": "ok", "label": "ok"}]}], "blocks": [{"type": "markdown_note", "body": "ok"}]},
        {"slug": "ab", "title": "t", "controls": [{"key": "mode", "label": "m", "type": "select", "default": "ok", "options": [{"value": "￥３５", "label": "ok"}]}], "blocks": [{"type": "markdown_note", "body": "ok"}]},
        {"slug": "ab", "title": "t", "blocks": [{"type": "spot_cards", "topic_tag": "￥３５", "cards": [{"id": "c1", "name": "Gym", "area": "A"}]}]},
        {"slug": "ab", "title": "t", "blocks": [{"type": "spot_cards", "cards": [{"id": "€35", "name": "Gym", "area": "A"}]}]},
        {"slug": "ab", "title": "t", "formulas": {"tot": "eur1"}, "blocks": [{"type": "budget_calc", "scenarios": [{"id": "s1", "label": "S", "formula_ref": "tot"}], "daily_defaults": [{"day": "Day 1 €35", "label": "D", "control_key": "d1", "default_option": "o1", "options": [{"id": "o1", "label": "O", "fare_id": "eur1"}]}]}]},
    ]
    for bad_doc in other_field_docs:
        with pytest.raises(CanvasGuardError) as f_exc:
            compile_pagedoc(bad_doc, ledger)
        assert any(r.code == "bare_price_in_canvas" for r in f_exc.value.refusals), bad_doc

    # 5. Full 12-currency code matrix (EUR/SEK/CZK/HUF/JPY/GBP/USD/CNY/CHF/PLN/TRY/KRW) x 6 forms (incl. fullwidth)
    for code in ("EUR", "SEK", "CZK", "HUF", "JPY", "GBP", "USD", "CNY", "CHF", "PLN", "TRY", "KRW"):
        fw_code = "".join(chr(ord(ch) + 0xFEE0) for ch in code)
        for sample in (f"{code} 35", f"35 {code}", f"35{code}", f"{code} 35,000", f"35,000 {code}", f"{fw_code} ３５"):
            with pytest.raises(CanvasGuardError) as cur_exc:
                compile_pagedoc({"slug": "ab", "title": "t", "blocks": [{"type": "markdown_note", "body": f"门票 {sample}"}]}, ledger)
            assert any(r.code == "bare_price_in_canvas" and "lb/kg" in (r.fix_hint or "") for r in cur_exc.value.refusals), sample

    # 6. Assumption exemption strictly matches rendered assumption badge + page banner; structural graph exclusion (no path-substring collision); all 4 KPI fields escaped
    asm_ok_comp = compile_pagedoc(
        {
            "slug": "ab",
            "title": "t",
            "controls": [
                {
                    "key": "tier",
                    "label": "Tier",
                    "type": "select",
                    "default": "est",
                    "options": [{"value": "est", "label": "估算档 €35", "assumption": True, "amount_minor": 3500}],
                }
            ],
            "formulas": {"tot": "tier + d1"},
            "blocks": [
                {
                    "type": "budget_calc",
                    "scenarios": [
                        {
                            "id": "s1",
                            "label": "S",
                            "formula_ref": "tot",
                            "breakdown": [{"label": "午餐约 €35", "assumption": True, "amount_minor": 3500}],
                        }
                    ],
                    "daily_defaults": [
                        {
                            "day": "2026-07-01",
                            "label": "Day 1",
                            "control_key": "d1",
                            "default_option": "o1",
                            "options": [{"id": "o1", "label": "估算票 €35", "assumption": True, "amount_minor": 3500}],
                        }
                    ],
                },
                {
                    "type": "comparison_table",
                    "columns": [{"key": "graph", "label": "Graph Col"}],
                    "rows": [{"id": "r1", "label": "Row", "cells": {"graph": {"assumption": True, "amount_minor": 3500, "currency": "EUR", "text": "估算 €35"}}}],
                },
                {
                    "type": "spot_cards",
                    "cards": [
                        {
                            "id": "g1",
                            "name": "Gym",
                            "area": "A",
                            "entry_assumption": {"amount_minor": 3500, "currency": "EUR", "assumption": True, "note": "约 €35"},
                        }
                    ],
                },
            ],
        },
        ledger,
    )
    assert asm_ok_comp.contains_assumption is True
    asm_ok_html = render_canvas_pages([asm_ok_comp])["ab.html"]
    assert "含未核估算" in asm_ok_html and asm_ok_html.count("未核估算") >= 5
    for tag, label in (("button", "估算档 €35"), ("button", "估算票 €35"), ("li", "午餐约 €35")):
        elements = re.findall(rf"<{tag}\b[^>]*>(.*?)</{tag}>", asm_ok_html, re.S)
        assert any(label in element and "未核估算" in element for element in elements), label

    # No-amount assumption=True entries never render an assumption chip/banner and must be refused
    no_amount_asm_docs = [
        {"slug": "ab", "title": "t", "blocks": [{"type": "comparison_table", "columns": [{"key": "c1", "label": "Col"}], "rows": [{"id": "r1", "label": "Row", "cells": {"c1": {"assumption": True, "text": "门票 €35"}}}]}]},
        {"slug": "ab", "title": "t", "formulas": {"tot": "d1"}, "blocks": [{"type": "budget_calc", "scenarios": [{"id": "s1", "label": "S", "formula_ref": "tot"}], "daily_defaults": [{"day": "2026-07-01", "label": "D", "control_key": "d1", "default_option": "o1", "options": [{"id": "o1", "label": "门票 €35", "assumption": True}]}]}]},
        {"slug": "ab", "title": "t", "controls": [{"key": "c", "label": "C", "type": "select", "default": "x", "options": [{"value": "x", "label": "门票 €35", "assumption": True}]}], "blocks": [{"type": "markdown_note", "body": "ok"}]},
        {"slug": "ab", "title": "t", "formulas": {"tot": "eur1"}, "blocks": [{"type": "budget_calc", "scenarios": [{"id": "s1", "label": "S", "formula_ref": "tot", "breakdown": [{"label": "门票 €35", "assumption": True}]}]}]},
    ]
    for bad_asm_doc in no_amount_asm_docs:
        with pytest.raises(CanvasGuardError) as ba_exc:
            compile_pagedoc(bad_asm_doc, ledger)
        assert any(r.code == "bare_price_in_canvas" for r in ba_exc.value.refusals), bad_asm_doc

    for fake_graph in (
        {"assumption": True, "amount_minor": 3500, "nodes": [{"id": "p1", "kind": "plan_item", "label": "ok"}], "edges": [], "summary": {"satisfied_requirements": "门票 €35"}},
        {"nodes": [{"id": "p1", "kind": "plan_item", "label": "ok"}], "edges": [], "summary": {"assumption": True, "amount_minor": 3500, "satisfied_requirements": "门票 €35"}},
        {"nodes": [{"id": "p1", "kind": "plan_item", "assumption": True, "amount_minor": 3500, "label": ["门票 €35"]}], "edges": [], "summary": {}},
    ):
        with pytest.raises(CanvasGuardError) as fg_exc:
            compile_pagedoc({"slug": "ab", "title": "t", "blocks": [{"type": "evidence_graph", "graph": fake_graph}]}, ledger)
        assert any(r.code == "bare_price_in_canvas" for r in fg_exc.value.refusals), fake_graph

    unsafe_counts = {
        "satisfied_requirements": "<b id=k1>1</b>",
        "total_requirements": "<i id=k2>2</i>",
        "verified_evidence": "<u id=k3>3</u>",
        "open_gaps": "<em id=k4>4</em>",
    }
    block = {"type": "evidence_graph", "graph": {"nodes": [], "edges": [], "summary": unsafe_counts}}
    kpi_comp = compile_pagedoc({"slug": "ab", "title": "t", "blocks": [block]}, ledger)
    graph = kpi_comp.render_ir["elements"]["graph_0"]["props"]["graph"]
    assert all(graph["summary"][key] == 0 for key in unsafe_counts)
    # Exercise renderer escaping independently, even for IR from a legacy compiler.
    graph["summary"] = unsafe_counts
    kpi_html = render_canvas_pages([kpi_comp])["ab.html"]
    for raw_tag, esc_tag in (
        ("<b id=k1>1</b>", "&lt;b id=k1&gt;1&lt;/b&gt;"),
        ("<i id=k2>2</i>", "&lt;i id=k2&gt;2&lt;/i&gt;"),
        ("<u id=k3>3</u>", "&lt;u id=k3&gt;3&lt;/u&gt;"),
        ("<em id=k4>4</em>", "&lt;em id=k4&gt;4&lt;/em&gt;"),
    ):
        assert raw_tag not in kpi_html and esc_tag in kpi_html


@pytest.mark.parametrize("ref,value", [
    ("fare_id", "alpha_day_pass"), ("formula_ref", "total"), ("evidence_id", "EV-ALPHA-PASS"),
])
def test_verified_table_cell_cannot_hide_bare_price_with_assumption(ref, value):
    cell = {ref: value, "assumption": True, "amount_minor": 3500, "text": "Ticket €35"}
    doc = PageDoc.model_validate({
        "slug": "fees", "title": "Fees", "formulas": {"total": "alpha_day_pass"},
        "blocks": [{"type": "comparison_table", "columns": [{"key": "cost", "label": "Cost"}],
                    "rows": [{"id": "row", "label": "Pass", "cells": {"cost": cell}}]}],
    })
    result = SpecLedgerGuard().check(doc, fictional_ledger())
    assert not result.ok
    assert any(r.code == "bare_price_in_canvas" and ".cells.cost.text" in r.field_path for r in result.refusals)


@pytest.mark.parametrize("ref,value", [("fare_id", "alpha_day_pass"), ("formula_ref", "total")])
def test_verified_budget_line_cannot_be_an_estimate(ref, value):
    line = {ref: value, "assumption": True, "amount_minor": 3500, "label": "Ticket €35"}
    doc = PageDoc.model_validate({
        "slug": "pass", "title": "Pass", "formulas": {"total": "alpha_day_pass"},
        "blocks": [{"type": "budget_calc", "scenarios": [
            {"id": "pass", "label": "Day pass", "formula_ref": "total", "breakdown": [line]},
        ]}],
    })
    result = SpecLedgerGuard().check(doc, fictional_ledger())
    assert not result.ok
    assert any(r.code == "bare_price_in_canvas" and ".breakdown.0.label" in r.field_path for r in result.refusals)


def test_declared_assumption_key_badges_price_label():
    page = compile_pagedoc({
        "slug": "lunch", "title": "Lunch",
        "assumptions": {"meal": {"label": "Meal", "amount_minor": 3500}},
        "controls": [{"key": "tier", "type": "select", "label": "Tier", "default": "meal",
                      "options": [{"value": "meal", "label": "Meal €35", "assumption": False, "assumption_key": "meal"}]}],
        "blocks": [{"type": "budget_calc", "scenarios": [{"id": "one", "label": "One", "formula_ref": "total"}]}],
        "formulas": {"total": "tier"},
    }, fictional_ledger())
    html = render_canvas_pages([page])["lunch.html"]
    assert "含未核估算" in html
    assert any("Meal €35" in button and "未核估算" in button for button in re.findall(r"<button\b.*?</button>", html, re.S))


def test_catchall_rejects_option_value_with_no_estimate_amount():
    doc = {"slug": "fees", "title": "Fees", "blocks": [{"type": "markdown_note", "body": "See fares"}],
           "controls": [{"key": "ticket", "type": "select", "label": "Pass", "default": "day",
                         "options": [{"value": "€35", "label": "Pass", "assumption": True}]}]}
    with pytest.raises(CanvasGuardError) as exc:
        compile_pagedoc(doc, {})
    assert any(r.field_path == "controls.0.options.0.value" and r.code == "bare_price_in_canvas"
               for r in exc.value.refusals)


def test_catchall_rejects_price_in_nested_graph_extension():
    graph = {"summary": {"extension": {"assumption": True, "caption": "Ticket €35"}}}
    with pytest.raises(CanvasGuardError) as exc:
        compile_pagedoc({"slug": "map", "title": "Map", "blocks": [{"type": "evidence_graph", "graph": graph}]}, {})
    assert any(r.field_path.endswith(".summary.extension.caption") and r.code == "bare_price_in_canvas"
               for r in exc.value.refusals)


@pytest.mark.parametrize("body", ["Tram tip: fare [zone A] applies", "Note: Fare [see below]"])
def test_prose_fare_after_colon_is_plain_text(body):
    doc = {"slug": "tips", "title": "Tips", "blocks": [{"type": "markdown_note", "body": body}]}
    assert body in render_canvas_pages([compile_pagedoc(doc, {})])["tips.html"]


@pytest.mark.parametrize("body", [":FARE[eur1]", "&#58;fare[eur1]", ":\u200bfare[eur1]", "：fare[eur1]",
                                  ":fare[", " :fare [eur1]", ":fare[missing]"])
def test_bad_inline_fare_refused_before_render(body):
    doc = {"slug": "tips", "title": "Tips", "blocks": [{"type": "markdown_note", "body": body}]}
    with pytest.raises(CanvasGuardError) as exc:
        compile_pagedoc(doc, {"fares": {"eur1": {"amount_minor": 100}}})
    assert any(".body" in r.field_path and r.fix_hint for r in exc.value.refusals)


@pytest.mark.parametrize("value", ["<b>bad</b>", "not-a-number", None, True, float("nan"), float("inf"), "-inf"])
def test_invalid_verified_ratio_refused_before_render(value):
    block = {"type": "evidence_graph", "graph": {"summary": {"verified_ratio": value}}}
    with pytest.raises(CanvasGuardError) as exc:
        compile_pagedoc({"slug": "map", "title": "Map", "blocks": [block]}, {})
    assert any(r.field_path.endswith(".graph.summary.verified_ratio") and r.fix_hint for r in exc.value.refusals)


def test_verified_fare_in_literal_kpi_rejected_in_guard():
    graph = {"summary": {"open_gaps": ":fare[alpha_day_pass]"}}
    with pytest.raises(CanvasGuardError) as exc:
        compile_pagedoc({"slug": "map", "title": "Map", "blocks": [{"type": "evidence_graph", "graph": graph}]},
                        fictional_ledger())
    assert any(r.field_path.endswith(".summary.open_gaps") and r.fix_hint for r in exc.value.refusals)


def test_numeric_string_verified_ratio_renders():
    block = {"type": "evidence_graph", "graph": {"summary": {"verified_ratio": "0.75"}}}
    page = compile_pagedoc({"slug": "map", "title": "Map", "blocks": [block]}, {})
    assert "75%" in page.fallback_markdown and "75%" in render_canvas_pages([page])["map.html"]


@pytest.mark.parametrize("summary", ["not-a-dict", 123, ["a"]])
def test_non_dict_graph_summary_refused_before_render(summary):
    block = {"type": "evidence_graph", "graph": {"summary": summary}}
    with pytest.raises(CanvasGuardError) as exc:
        compile_pagedoc({"slug": "map", "title": "Map", "blocks": [block]}, {})
    assert any(
        r.code == "invalid_graph_summary" and r.field_path.endswith(".graph.summary") and r.fix_hint
        for r in exc.value.refusals
    )


def test_explicit_null_graph_summary_compiles_without_attribute_error():
    block = {"type": "evidence_graph", "graph": {"summary": None}}
    page = compile_pagedoc({"slug": "map", "title": "Map", "blocks": [block]}, {})
    assert "Evidence Graph" in page.fallback_markdown


@pytest.mark.parametrize("summary", [None, {"open_gaps": None, "verified_evidence": False}])
def test_custom_graph_summary_uses_only_visible_nodes(summary):
    graph = {
        "nodes": [
            {"id": "r", "kind": "requirement", "status": "satisfied"},
            {"id": "e", "kind": "evidence", "verified": True},
            {"id": "x", "kind": "evidence", "verified": True, "internal": True},
            {"id": "g", "kind": "pending"},
        ],
        "edges": [],
        "summary": summary,
    }
    block = {"type": "evidence_graph", "graph": graph}
    page = compile_pagedoc({"slug": "map", "title": "Map", "blocks": [block]}, {})
    expected = {
        "total_requirements": 1, "satisfied_requirements": 1, "verified_evidence": 1,
        "open_gaps": 1, "verified_ratio": 0.5,
    }
    assert page.render_ir["elements"]["graph_0"]["props"]["graph"]["summary"] == expected
    assert page.miniapp_payload["templates"][0]["props"]["summary"] == expected
    assert "50%" in page.fallback_markdown





