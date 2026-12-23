"""Two-layer deterministic multi-target PageDoc v1 compiler.

Layer 1 (Agent input): Low-friction semantic PageDoc v1 (natural arithmetic strings + semantic blocks).
Layer 2 (Deterministic compiler): SpecLedgerGuard + recursive-descent AST compilation ->
  1. Standard three-plane zero-eval render IR (compatible with @json-render/core & A2UI v1.0)
  2. MCP Apps ui:// self-contained lightweight payload
  3. Mini-program compact flat JSON payload (TMA / WeChat zero-AI viewer shell)
"""
from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass
from typing import Any

from tripwright.genui.directives import _INLINE_FARE_RE
from tripwright.genui.evidence_graph import build_evidence_graph
from tripwright.genui.expr import JSON_AST_SPEC, bind_ast, eval_ast, parse_formula
from tripwright.genui.guard import (
    GuardResult,
    PriceLedger,
    SpecLedgerGuard,
    has_bare_price_literal,
    infer_currency_env,
    resolve_slot_currency,
    verified_ratio,
)
from tripwright.genui.schema import (
    BudgetCalcBlock,
    ComparisonTableBlock,
    DecisionMatrixBlock,
    EvidenceGraphBlock,
    MarkdownNoteBlock,
    PageDoc,
    SpotCardsBlock,
    TableCellRef,
    bilingual,
)
from tripwright.site.privacy import Policy


class CanvasGuardError(ValueError):
    """Raised when SpecLedgerGuard refuses a PageDoc (bare price, unknown fare, or privacy block)."""

    def __init__(self, guard: GuardResult):
        self.guard = guard
        self.refusals = guard.refusals
        self.privacy_findings = guard.privacy_findings
        summary = "; ".join(f"{r.field_path}: {r.message}" for r in guard.refusals)
        super().__init__(summary or "Canvas rejected by SpecLedgerGuard")


@dataclass(frozen=True)
class CompiledPage:
    slug: str
    kind: str
    title: dict[str, str]
    pin_nav: bool
    placement: str
    day: str | None
    public_share: bool
    degraded: bool
    contains_assumption: bool
    stale_evidence_ids: list[str]
    spec_hash: str
    render_ir: dict[str, Any]
    mcp_app_payload: dict[str, Any]
    miniapp_payload: dict[str, Any]
    fallback_markdown: str
    guard: GuardResult


def _graph_summary(raw: Any, nodes: list[dict[str, Any]]) -> dict[str, Any]:
    """Fill custom graph KPIs from visible nodes using build_evidence_graph's denominators."""
    summary = dict(raw) if isinstance(raw, dict) else {}
    requirements = [n for n in nodes if n.get("kind") == "requirement"]
    plans = [n for n in nodes if n.get("kind") == "plan_item"]
    evidence = [n for n in nodes if n.get("kind") == "evidence"]
    verified = sum(n.get("verified") is True for n in evidence)
    gaps = sum(n.get("kind") == "pending" for n in nodes)
    counts = {
        "total_requirements": len(requirements),
        "satisfied_requirements": sum(n.get("status") == "satisfied" for n in requirements),
        "verified_evidence": verified,
        "open_gaps": gaps,
    }
    for key, fallback in counts.items():
        value = summary.get(key)
        if type(value) is not int or value < 0:
            summary[key] = fallback
    ratio = verified_ratio(summary.get("verified_ratio"))
    if ratio is None or not 0 <= ratio <= 1:
        numerator = sum(n.get("verified") is True for n in plans) if plans else verified
        denominator = len(plans) or (len(evidence) + gaps)
        ratio = round(numerator / denominator, 4) if denominator else 1.0
    summary["verified_ratio"] = ratio
    return summary


def _fmt_cents(cents: int, currency: str = "EUR") -> str:
    sign = "-" if cents < 0 else ""
    whole, frac = divmod(abs(cents), 100)
    sym = {"EUR": "€", "USD": "$", "GBP": "£", "CHF": "CHF ", "CNY": "¥"}.get(currency.upper(), f"{currency} ")
    return f"{sign}{sym}{whole:,}.{frac:02d}"


def _expand_inline_fares_markdown(text: str, ledger: PriceLedger) -> str:
    """Expand :fare[id] tokens in fallback_markdown so text-only clients never see raw DSL tokens."""
    if not text or ":fare[" not in text:
        return text

    def _repl(match: Any) -> str:
        fid = match.group(1)
        fare = ledger.fares.get(fid)
        if not fare:
            return match.group(0)
        amt = _fmt_cents(fare.amount_minor, fare.currency)
        ev = ledger.effective_evidence_id(fare)
        if not ev:
            return f"{amt} (Unverified)"
        if fare.stale:
            return f"{amt} (Stale)"
        return amt

    return _INLINE_FARE_RE.sub(_repl, text)


def _option_cents(opt: Any, ledger: PriceLedger, assumptions: dict[str, dict[str, Any]]) -> tuple[int, bool, str | None]:
    """Resolve an option's integer cents, whether it is an assumption, and currency."""
    if getattr(opt, "fare_id", None) and opt.fare_id in ledger.fares:
        fare = ledger.fares[opt.fare_id]
        return fare.amount_minor, False, fare.currency
    if getattr(opt, "assumption_key", None) and opt.assumption_key in assumptions:
        asm = assumptions[opt.assumption_key]
        return int(asm["amountMinor"]), True, str(asm.get("currency") or "EUR")
    if getattr(opt, "amount_minor", None) is not None:
        return int(opt.amount_minor), bool(getattr(opt, "assumption", False)), getattr(opt, "currency", None) or "EUR"
    val = getattr(opt, "value", 0)
    return (int(val) if isinstance(val, int) and not isinstance(val, bool) else 0), False, None


def _compile_degraded(
    doc: PageDoc,
    ledger: PriceLedger,
    guard: GuardResult,
    *,
    trip_id: str,
) -> CompiledPage:
    """Fallback after >=2 consecutive non-privacy guard failures: read-only static ledger comparison table."""
    raw_title = bilingual(doc.title) or {"zh": doc.slug, "en": doc.slug}
    if has_bare_price_literal(raw_title.get("zh")) or has_bare_price_literal(raw_title.get("en")):
        title = {"zh": f"{doc.slug}（已核账本只读表）", "en": f"{doc.slug} (Verified Ledger Table)"}
    else:
        title = raw_title
    summary = {
        "zh": "画布校验连续未通过，已自动降级为只读已核账本对比表（无交互重算）。",
        "en": "Degraded to a read-only verified ledger comparison table after repeated validation failures.",
    }
    rows = []
    md_lines = [f"# {title['en']} / {title['zh']}", "", "_Degraded read-only verified ledger table._", ""]
    md_lines.append("| Fare | Verified Price | Currency | Status |")
    md_lines.append("|---|---:|---|---|")
    for fid, fare in sorted(ledger.fares.items()):
        status = "stale" if fare.stale else "verified"
        rows.append({
            "id": fid,
            "label": {"zh": fare.label or fid, "en": fare.label or fid},
            "cells": {
                "price": {"fareId": fid, "amountMinor": fare.amount_minor, "currency": fare.currency, "stale": fare.stale},
                "unit": {"text": {"zh": fare.unit, "en": fare.unit}},
                "status": {"text": {"zh": "待复核" if fare.stale else "已核", "en": status}},
            },
            "recommended": False,
        })
        md_lines.append(f"| {fare.label or fid} | {_fmt_cents(fare.amount_minor, fare.currency)} | {fare.currency} | {status} |")

    elements: dict[str, Any] = {
        "root": {"type": "PageShell", "props": {"degraded": True}, "children": ["degraded_note", "degraded_table"]},
        "degraded_note": {
            "type": "MarkdownNote",
            "props": {"title": {"zh": "已降级为只读表", "en": "Read-only degraded view"}, "body": summary, "tone": "warning"},
        },
        "degraded_table": {
            "type": "ComparisonTable",
            "props": {
                "title": {"zh": "已核账本票价一览", "en": "Verified Ledger Fares"},
                "columns": [
                    {"key": "price", "label": {"zh": "已核价格", "en": "Verified Price"}},
                    {"key": "unit", "label": {"zh": "计价单位", "en": "Unit"}},
                    {"key": "status", "label": {"zh": "核验状态", "en": "Status"}},
                ],
                "rows": rows,
            },
        },
    }
    fallback_md = _expand_inline_fares_markdown("\n".join(md_lines), ledger)
    render_ir: dict[str, Any] = {
        "specVersion": "1.0",
        "catalogId": "tripwright.travel-ui/v1",
        "astSpec": JSON_AST_SPEC,
        "surfaceId": f"page:{doc.slug}",
        "slug": doc.slug,
        "kind": doc.kind,
        "title": title,
        "summary": summary,
        "pinNav": doc.pin_nav,
        "placement": doc.placement,
        "day": doc.day,
        "degraded": True,
        "containsAssumption": False,
        "staleEvidenceIds": list(guard.stale_evidence_ids),
        "root": "root",
        "state": {
            "_ledger": ledger.to_ir_dict(),
            "controls": {"defaults": {}, "specs": [], "dayOverrides": []},
            "assumptions": {},
            "formulas": {},
            "computedDefaults": {},
        },
        "elements": elements,
        "evidenceGraph": None,
        "fallbackMarkdown": fallback_md,
    }
    spec_hash = hashlib.sha256(json.dumps(render_ir, sort_keys=True, ensure_ascii=False).encode("utf-8")).hexdigest()[:12]
    mcp_app = {
        "uri": f"ui://tripwright/{trip_id}/{doc.slug}",
        "mimeType": "application/vnd.tripwright.ui+json",
        "specVersion": "1.0",
        "title": title,
        "degraded": True,
        "ir": render_ir,
        "fallbackMarkdown": fallback_md,
        "actions": ["openEvidence"],
    }
    miniapp = {
        "version": "1.0",
        "slug": doc.slug,
        "kind": doc.kind,
        "title": title,
        "degraded": True,
        "templates": [{"template": "ComparisonTable", "props": elements["degraded_table"]["props"]}],
        "ledgerCents": {fid: f.amount_minor for fid, f in ledger.fares.items()},
        "defaults": {},
        "formulas": {},
        "computedDefaults": {},
        "hasAssumptions": False,
    }
    return CompiledPage(
        slug=doc.slug,
        kind=doc.kind,
        title=title,
        pin_nav=doc.pin_nav,
        placement=doc.placement,
        day=doc.day,
        public_share=doc.public_share,
        degraded=True,
        contains_assumption=False,
        stale_evidence_ids=list(guard.stale_evidence_ids),
        spec_hash=spec_hash,
        render_ir=render_ir,
        mcp_app_payload=mcp_app,
        miniapp_payload=miniapp,
        fallback_markdown=fallback_md,
        guard=guard,
    )


def compile_pagedoc(
    doc: PageDoc | dict[str, Any],
    ledger: PriceLedger | dict[str, Any],
    *,
    trip_snapshot: dict[str, Any] | None = None,
    consecutive_failures: int = 0,
    privacy_policy: Policy | None = None,
    trip_id: str = "trip",
    from_records: bool = False,
) -> CompiledPage:
    """Validate and compile a PageDoc v1 into three-plane render IR, MCP Apps, and MiniApp payloads.

    ``from_records``: the service drew this page from the trip's own records, for the traveler alone. Its amounts are what
    the traveler said, not an AI's claims, so the guard for AI-written pages does not apply."""
    page_doc = doc if isinstance(doc, PageDoc) else PageDoc.model_validate(doc)
    resolved_ledger = PriceLedger.from_dict(ledger)
    if not resolved_ledger.fares and not resolved_ledger.evidence and trip_snapshot:
        resolved_ledger = PriceLedger.from_trip_snapshot(trip_snapshot)

    guard = GuardResult(ok=True) if from_records else SpecLedgerGuard().check(
        page_doc,
        resolved_ledger,
        consecutive_failures=consecutive_failures,
        privacy_policy=privacy_policy,
    )
    if not guard.ok:
        raise CanvasGuardError(guard)
    if guard.degraded:
        return _compile_degraded(page_doc, resolved_ledger, guard, trip_id=trip_id)

    title = bilingual(page_doc.title) or {"zh": page_doc.slug, "en": page_doc.slug}
    summary = bilingual(page_doc.summary)

    # Plane 2: assumptions + controls + R-18 daily_defaults.
    assumptions_ir: dict[str, dict[str, Any]] = {
        key: {
            "key": key,
            "label": bilingual(spec.label),
            "amountMinor": spec.amount_minor,
            "currency": spec.currency,
            "note": bilingual(spec.note),
            "assumption": True,
        }
        for key, spec in page_doc.assumptions.items()
    }

    control_specs_ir: list[dict[str, Any]] = []
    day_overrides_ir: list[dict[str, Any]] = []
    defaults_state: dict[str, Any] = {}
    eval_env: dict[str, int | bool] = {}

    for fid, fare in resolved_ledger.fares.items():
        eval_env[fid] = fare.amount_minor
    for akey, asm in assumptions_ir.items():
        eval_env[akey] = int(asm["amountMinor"])

    symbol_roles: dict[str, str] = {}
    for fid in resolved_ledger.fares:
        symbol_roles[fid] = "$fare"
    for akey in assumptions_ir:
        symbol_roles[akey] = "$assumption"

    for ctrl in page_doc.controls:
        symbol_roles[ctrl.key] = "$control"
        options_ir = []
        selected_cents: int | None = None
        for opt in ctrl.options:
            cents, is_asm, curr = _option_cents(opt, resolved_ledger, assumptions_ir)
            opt_ir: dict[str, Any] = {
                "value": opt.value,
                "label": bilingual(opt.label),
                "amountMinor": cents,
                "fareId": opt.fare_id,
                "assumptionKey": opt.assumption_key,
                "assumption": is_asm,
                "currency": curr,
            }
            options_ir.append(opt_ir)
            if opt.value == ctrl.default:
                selected_cents = cents
        defaults_state[ctrl.key] = ctrl.default
        if selected_cents is not None:
            eval_env[ctrl.key] = selected_cents
        elif isinstance(ctrl.default, bool):
            eval_env[ctrl.key] = 1 if ctrl.default else 0
        elif isinstance(ctrl.default, int):
            eval_env[ctrl.key] = ctrl.default
        else:
            eval_env[ctrl.key] = 0
        control_specs_ir.append({
            "key": ctrl.key,
            "label": bilingual(ctrl.label),
            "type": ctrl.type,
            "default": ctrl.default,
            "min": ctrl.min,
            "max": ctrl.max,
            "step": ctrl.step,
            "unit": ctrl.unit,
            "day": ctrl.day,
            "options": options_ir,
        })

    for block in page_doc.blocks:
        if isinstance(block, BudgetCalcBlock):
            for day_item in block.daily_defaults:
                symbol_roles[day_item.control_key] = "$control"
                defaults_state[day_item.control_key] = day_item.default_option
                opts_ir = []
                for opt in day_item.options:
                    cents, is_asm, curr = _option_cents(opt, resolved_ledger, assumptions_ir)
                    fare = resolved_ledger.fares.get(opt.fare_id) if opt.fare_id else None
                    opts_ir.append({
                        "id": opt.id,
                        "label": bilingual(opt.label),
                        "fareId": opt.fare_id,
                        "evidenceId": resolved_ledger.effective_evidence_id(fare) if fare else None,
                        "stale": fare.stale if fare else False,
                        "assumptionKey": opt.assumption_key,
                        "assumption": is_asm,
                        "amountMinor": cents,
                        "currency": curr or (block.currency or "EUR"),
                    })
                    if opt.id == day_item.default_option:
                        eval_env[day_item.control_key] = cents
                day_overrides_ir.append({
                    "day": day_item.day,
                    "label": bilingual(day_item.label),
                    "controlKey": day_item.control_key,
                    "defaultOption": day_item.default_option,
                    "options": opts_ir,
                })

    # Single shared currency inference env (same function as SpecLedgerGuard).
    _sym_currs, formula_currency_sets = infer_currency_env(page_doc, resolved_ledger)
    formula_currencies: dict[str, str] = {
        fname: next(iter(cset))
        for fname, cset in formula_currency_sets.items()
        if len(cset) == 1
    }

    # Plane 3: compile human-readable formulas to bound 12-operator pure JSON-AST.
    for fname in page_doc.formulas:
        symbol_roles[fname] = "$formula"
    formulas_ast: dict[str, dict[str, Any]] = {}
    for fname, expr_str in page_doc.formulas.items():
        parsed = parse_formula(expr_str)
        formulas_ast[fname] = bind_ast(parsed, symbol_roles)

    computed_defaults: dict[str, int] = {}
    for fname, ast in formulas_ast.items():
        computed_defaults[fname] = eval_ast(ast, eval_env, formulas=formulas_ast)

    # Compile controlled UI catalog elements (A2UI v1.0 / @json-render compatible) + miniapp flat templates.
    elements: dict[str, Any] = {}
    root_children: list[str] = []
    miniapp_templates: list[dict[str, Any]] = []
    md_lines: list[str] = [f"# {title['en']} / {title['zh']}"]
    if summary:
        md_lines.extend(["", summary["zh"], summary["en"]])
    evidence_graph_data: dict[str, Any] | None = None

    for idx, block in enumerate(page_doc.blocks):
        if isinstance(block, BudgetCalcBlock):
            eid = f"budget_{idx}"
            # Resolve accurate block currency: explicit setting or inferred from referenced scenario formulas (G7).
            inferred_block_curr = None
            for sc in block.scenarios:
                if sc.formula_ref in formula_currencies:
                    inferred_block_curr = formula_currencies[sc.formula_ref]
                    break
            block_currency = (block.currency or inferred_block_curr or "EUR").upper()
            scenarios_ir = []
            for sc in block.scenarios:
                sc_currency = (formula_currencies.get(sc.formula_ref) or block_currency).upper()
                breakdown_ir = []
                for line in sc.breakdown:
                    fare = resolved_ledger.fares.get(line.fare_id) if line.fare_id else None
                    asm = assumptions_ir.get(line.assumption_key) if line.assumption_key else None
                    if fare:
                        amt = fare.amount_minor
                        is_asm = False
                        curr = fare.currency
                        ev_id = resolved_ledger.effective_evidence_id(fare)
                        stale = fare.stale
                    elif line.formula_ref:
                        amt = computed_defaults.get(line.formula_ref, 0)
                        is_asm = False
                        curr = resolve_slot_currency(
                            line.currency,
                            line.formula_ref,
                            formula_currency_sets,
                            fallback=block_currency,
                        )
                        ev_id = None
                        stale = False
                    elif asm:
                        amt = int(asm["amountMinor"])
                        is_asm = True
                        curr = str(asm.get("currency") or block_currency)
                        ev_id = None
                        stale = False
                    else:
                        amt = int(line.amount_minor or 0)
                        is_asm = bool(line.assumption)
                        curr = line.currency or block_currency
                        ev_id = None
                        stale = False
                    breakdown_ir.append({
                        "label": bilingual(line.label),
                        "fareId": line.fare_id,
                        "formulaRef": line.formula_ref,
                        "evidenceId": ev_id,
                        "stale": stale,
                        "assumption": is_asm,
                        "amountMinor": amt,
                        "currency": curr,
                        "note": bilingual(line.note),
                    })
                total_default = computed_defaults.get(sc.formula_ref, 0)
                scenarios_ir.append({
                    "id": sc.id,
                    "label": bilingual(sc.label),
                    "formulaRef": sc.formula_ref,
                    "currency": sc_currency,
                    "defaultTotalMinor": total_default,
                    "highlight": sc.highlight,
                    "badge": bilingual(sc.badge),
                    "fareIds": list(sc.fare_ids),
                    "breakdown": breakdown_ir,
                })
                md_lines.append(f"- **{sc.label.zh} / {sc.label.en}**: {_fmt_cents(total_default, sc_currency)}")

            props = {
                "title": bilingual(block.title) or {"zh": "预算与方案计算器", "en": "Budget Calculator"},
                "currency": block_currency,
                "scenarios": scenarios_ir,
                "dailyDefaults": day_overrides_ir,
                "showResetControls": block.show_reset_controls,
                "winnerMode": block.winner_mode,
            }
            elements[eid] = {"type": "TripCostWorkbench", "props": props}
            root_children.append(eid)
            miniapp_templates.append({"template": "TripCostWorkbench", "props": props})

        elif isinstance(block, SpotCardsBlock):
            eid = f"spots_{idx}"
            cards_ir = []
            for card in block.cards:
                entry_fare = resolved_ledger.fares.get(card.entry_fare_id) if card.entry_fare_id else None
                rental_fare = resolved_ledger.fares.get(card.rental_fare_id) if card.rental_fare_id else None
                hours_ev = resolved_ledger.evidence.get(card.hours_evidence_id) if card.hours_evidence_id else None
                entry_info = (
                    {
                        "fareId": entry_fare.id,
                        "amountMinor": entry_fare.amount_minor,
                        "currency": entry_fare.currency,
                        "evidenceId": resolved_ledger.effective_evidence_id(entry_fare),
                        "stale": entry_fare.stale,
                        "assumption": False,
                    }
                    if entry_fare else (
                        {
                            "fareId": None,
                            "amountMinor": card.entry_assumption.amount_minor,
                            "currency": card.entry_assumption.currency,
                            "evidenceId": None,
                            "stale": False,
                            "assumption": True,
                            "note": bilingual(card.entry_assumption.note),
                        }
                        if card.entry_assumption else None
                    )
                )
                rental_info = (
                    {
                        "fareId": rental_fare.id,
                        "amountMinor": rental_fare.amount_minor,
                        "currency": rental_fare.currency,
                        "evidenceId": resolved_ledger.effective_evidence_id(rental_fare),
                        "stale": rental_fare.stale,
                        "assumption": False,
                    }
                    if rental_fare else (
                        {
                            "fareId": None,
                            "amountMinor": card.rental_assumption.amount_minor,
                            "currency": card.rental_assumption.currency,
                            "evidenceId": None,
                            "stale": False,
                            "assumption": True,
                            "note": bilingual(card.rental_assumption.note),
                        }
                        if card.rental_assumption else None
                    )
                )
                cards_ir.append({
                    "id": card.id,
                    "name": card.name,
                    "area": card.area,
                    "entryPrice": entry_info,
                    "rentalPrice": rental_info,
                    "hoursEvidenceId": card.hours_evidence_id,
                    "hoursText": card.hours_text or (hours_ev.get("claim") if hours_ev else None),
                    "hoursStale": bool(hours_ev.get("stale")) if hours_ev else False,
                    "transit": bilingual(card.transit),
                    "highlights": [bilingual(h) for h in card.highlights],
                    "recommended": card.recommended,
                    "recommendReason": bilingual(card.recommend_reason),
                    "url": card.url,
                })
                tag = " [Recommended]" if card.recommended else ""
                price_s = _fmt_cents(entry_info["amountMinor"], entry_info["currency"]) if entry_info else "-"
                md_lines.append(f"- **{card.name}** ({card.area}){tag}: {price_s}")

            props = {
                "title": bilingual(block.title) or {"zh": "推荐地点汇总", "en": "Curated Spots"},
                "topicTag": block.topic_tag,
                "cards": cards_ir,
            }
            elements[eid] = {"type": "SpotCardGrid", "props": props}
            root_children.append(eid)
            miniapp_templates.append({"template": "SpotCardGrid", "props": props})

        elif isinstance(block, ComparisonTableBlock):
            eid = f"table_{idx}"
            cols_ir = [{"key": c.key, "label": bilingual(c.label)} for c in block.columns]
            rows_ir = []
            for row in block.rows:
                cells_ir: dict[str, Any] = {}
                for ckey, cell in row.cells.items():
                    if isinstance(cell, str):
                        cells_ir[ckey] = {"text": {"zh": cell, "en": cell}}
                    elif isinstance(cell, TableCellRef):
                        if cell.fare_id and cell.fare_id in resolved_ledger.fares:
                            f = resolved_ledger.fares[cell.fare_id]
                            cells_ir[ckey] = {
                                "fareId": f.id,
                                "amountMinor": f.amount_minor,
                                "currency": f.currency,
                                "evidenceId": resolved_ledger.effective_evidence_id(f),
                                "stale": f.stale,
                                "assumption": False,
                            }
                        elif cell.evidence_id and cell.evidence_id in resolved_ledger.evidence:
                            ev = resolved_ledger.evidence[cell.evidence_id]
                            cells_ir[ckey] = {
                                "evidenceId": cell.evidence_id,
                                "text": {"zh": str(ev.get("claim") or cell.evidence_id), "en": str(ev.get("claim") or cell.evidence_id)},
                                "stale": bool(ev.get("stale")),
                            }
                        elif cell.formula_ref:
                            cells_ir[ckey] = {
                                "formulaRef": cell.formula_ref,
                                "amountMinor": computed_defaults.get(cell.formula_ref, 0),
                                "currency": resolve_slot_currency(
                                    cell.currency,
                                    cell.formula_ref,
                                    formula_currency_sets,
                                    fallback="EUR",
                                ),
                            }
                        elif cell.assumption_key and cell.assumption_key in assumptions_ir:
                            asm = assumptions_ir[cell.assumption_key]
                            cells_ir[ckey] = {
                                "amountMinor": int(asm["amountMinor"]),
                                "currency": str(asm.get("currency") or "EUR"),
                                "assumption": True,
                            }
                        elif cell.amount_minor is not None:
                            cells_ir[ckey] = {
                                "amountMinor": int(cell.amount_minor),
                                "currency": cell.currency or "EUR",
                                "assumption": bool(cell.assumption),
                            }
                        else:
                            cells_ir[ckey] = {"text": bilingual(cell.text) or {"zh": "—", "en": "—"}}
                rows_ir.append({
                    "id": row.id,
                    "label": bilingual(row.label),
                    "cells": cells_ir,
                    "recommended": row.recommended,
                })
            props = {
                "title": bilingual(block.title) or {"zh": "横向对比", "en": "Comparison"},
                "columns": cols_ir,
                "rows": rows_ir,
            }
            elements[eid] = {"type": "ComparisonTable", "props": props}
            root_children.append(eid)
            miniapp_templates.append({"template": "ComparisonTable", "props": props})

        elif isinstance(block, DecisionMatrixBlock):
            eid = f"matrix_{idx}"
            criteria_ir = [{"key": c.key, "label": bilingual(c.label), "weight": c.weight} for c in block.criteria]
            options_ir = []
            for opt in block.options:
                weighted = sum(opt.scores.get(c.key, 0) * c.weight for c in block.criteria)
                options_ir.append({
                    "id": opt.id,
                    "label": bilingual(opt.label),
                    "scores": dict(opt.scores),
                    "weightedScore": weighted,
                    "summary": bilingual(opt.summary),
                    "fareIds": list(opt.fare_ids),
                    "recommended": opt.recommended,
                })
            props = {
                "title": bilingual(block.title) or {"zh": "决策评分矩阵", "en": "Decision Matrix"},
                "criteria": criteria_ir,
                "options": options_ir,
            }
            elements[eid] = {"type": "DecisionMatrix", "props": props}
            root_children.append(eid)
            miniapp_templates.append({"template": "DecisionMatrix", "props": props})

        elif isinstance(block, EvidenceGraphBlock):
            eid = f"graph_{idx}"
            if block.graph is not None:
                # Strip any AI scratch/reasoning nodes even if an agent passed a custom graph payload.
                raw_g = block.graph if isinstance(block.graph, dict) else {}
                clean_nodes = [
                    n for n in (raw_g.get("nodes") or [])
                    if isinstance(n, dict)
                    and not (
                        n.get("ai_process") or n.get("internal") or n.get("debug")
                        or str(n.get("kind") or "").lower() in {"scratch", "reasoning", "draft_compare", "debug", "monologue", "tool_trace"}
                        or "ai reasoning" in str(n.get("label") or "").lower()
                    )
                ]
                kept_ids = {str(n.get("id")) for n in clean_nodes}
                clean_edges = [
                    e for e in (raw_g.get("edges") or [])
                    if isinstance(e, dict) and str(e.get("source")) in kept_ids and str(e.get("target")) in kept_ids
                ]
                graph_obj = {
                    **raw_g, "nodes": clean_nodes, "edges": clean_edges,
                    "summary": _graph_summary(raw_g.get("summary"), clean_nodes),
                }
            else:
                graph_obj = build_evidence_graph(trip_snapshot or {})
            evidence_graph_data = graph_obj
            props = {
                "title": bilingual(block.title) or {"zh": "需求记录与证据关系图谱", "en": "Requirements & Evidence Graph"},
                "includeUnverifiedGaps": block.include_unverified_gaps,
                "hideAiProcess": True,
                "graph": graph_obj,
            }
            elements[eid] = {"type": "EvidenceGraphView", "props": props}
            root_children.append(eid)
            s = graph_obj["summary"]
            miniapp_templates.append({"template": "EvidenceGraphView", "props": {"summary": s}})
            md_lines.append(
                f"- **Evidence Graph**: verified_ratio={verified_ratio(s.get('verified_ratio')) or 0:.0%}, "
                f"open_gaps={s.get('open_gaps', 0)}, satisfied_requirements={s.get('satisfied_requirements', 0)}/{s.get('total_requirements', 0)}"
            )

        elif isinstance(block, MarkdownNoteBlock):
            eid = f"note_{idx}"
            props = {
                "title": bilingual(block.title),
                "body": bilingual(block.body),
                "tone": block.tone,
            }
            elements[eid] = {"type": "MarkdownNote", "props": props}
            root_children.append(eid)
            miniapp_templates.append({"template": "MarkdownNote", "props": props})
            md_lines.append(f"- {block.body.en}")

    if evidence_graph_data is None and page_doc.kind == "graph":
        evidence_graph_data = build_evidence_graph(trip_snapshot or {})
        elements["graph_auto"] = {
            "type": "EvidenceGraphView",
            "props": {
                "title": {"zh": "需求记录与证据关系图谱", "en": "Requirements & Evidence Graph"},
                "includeUnverifiedGaps": True,
                "hideAiProcess": True,
                "graph": evidence_graph_data,
            },
        }
        root_children.append("graph_auto")

    elements["root"] = {
        "type": "PageShell",
        "props": {"degraded": False, "containsAssumption": guard.contains_assumption},
        "children": root_children,
    }
    fallback_md = _expand_inline_fares_markdown("\n".join(md_lines), resolved_ledger)

    render_ir = {
        "specVersion": "1.0",
        "catalogId": "tripwright.travel-ui/v1",
        "astSpec": JSON_AST_SPEC,
        "surfaceId": f"page:{page_doc.slug}",
        "slug": page_doc.slug,
        "kind": page_doc.kind,
        "title": title,
        "summary": summary,
        "pinNav": page_doc.pin_nav,
        "placement": page_doc.placement,
        "day": page_doc.day,
        "degraded": False,
        "containsAssumption": guard.contains_assumption,
        "staleEvidenceIds": list(guard.stale_evidence_ids),
        "root": "root",
        "state": {
            "_ledger": resolved_ledger.to_ir_dict(),
            "controls": {
                "defaults": defaults_state,
                "specs": control_specs_ir,
                "dayOverrides": day_overrides_ir,
            },
            "assumptions": assumptions_ir,
            "formulas": formulas_ast,
            "computedDefaults": computed_defaults,
        },
        "elements": elements,
        "evidenceGraph": evidence_graph_data,
        "fallbackMarkdown": fallback_md,
    }

    spec_hash = hashlib.sha256(
        json.dumps(render_ir, sort_keys=True, ensure_ascii=False).encode("utf-8")
    ).hexdigest()[:12]

    mcp_app_payload = {
        "uri": f"ui://tripwright/{trip_id}/{page_doc.slug}",
        "mimeType": "application/vnd.tripwright.ui+json",
        "specVersion": "1.0",
        "title": title,
        "degraded": False,
        "ir": render_ir,
        "fallbackMarkdown": fallback_md,
        "actions": ["openEvidence", "resetDefaults", "resetControl", "applyOptionToPlan"],
    }

    miniapp_payload = {
        "version": "1.0",
        "slug": page_doc.slug,
        "kind": page_doc.kind,
        "title": title,
        "degraded": False,
        "templates": miniapp_templates,
        "ledgerCents": {fid: f.amount_minor for fid, f in resolved_ledger.fares.items()},
        "defaults": defaults_state,
        "formulas": formulas_ast,
        "computedDefaults": computed_defaults,
        "hasAssumptions": guard.contains_assumption,
    }

    return CompiledPage(
        slug=page_doc.slug,
        kind=page_doc.kind,
        title=title,
        pin_nav=page_doc.pin_nav,
        placement=page_doc.placement,
        day=page_doc.day,
        public_share=page_doc.public_share,
        degraded=False,
        contains_assumption=guard.contains_assumption,
        stale_evidence_ids=list(guard.stale_evidence_ids),
        spec_hash=spec_hash,
        render_ir=render_ir,
        mcp_app_payload=mcp_app_payload,
        miniapp_payload=miniapp_payload,
        fallback_markdown=fallback_md,
        guard=guard,
    )


def compile_canvas_any(
    raw_input: PageDoc | dict[str, Any] | str,
    ledger: PriceLedger | dict[str, Any],
    *,
    trip_snapshot: dict[str, Any] | None = None,
    trip_id: str = "demo-trip",
    consecutive_failures: int = 0,
    privacy_policy: Policy | None = None,
) -> tuple[CompiledPage, str, list[dict[str, str]]]:
    """Dual-entry compiler: accepts PageDoc/JSON/YAML or Format C Markdown Directives and emits CompiledPage."""
    from tripwright.genui.directives import parse_canvas_any

    parsed = parse_canvas_any(raw_input)
    compiled = compile_pagedoc(
        parsed.doc,
        ledger,
        trip_snapshot=trip_snapshot,
        trip_id=trip_id,
        consecutive_failures=consecutive_failures,
        privacy_policy=privacy_policy,
    )
    return compiled, parsed.source_format, parsed.skipped_blocks
