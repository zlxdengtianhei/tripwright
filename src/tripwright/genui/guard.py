"""SpecLedgerGuard: anti-hallucination price/evidence binding gate and privacy check.

Prevents AI agents from inventing unverified hardcoded prices, enforces fare_id and
evidence_id bindings against the deterministic trip ledger, supports an explicit
assumption=True escape hatch (rendered with a mandatory 'Unverified estimate' badge),
scans serialized PageDocs via tripwright.site.privacy.scan_text, and degrades to a
deterministic read-only comparison table after 2 consecutive non-privacy failures.
"""
from __future__ import annotations

import html as _html
import json
import math
import re
import unicodedata
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from decimal import Decimal, InvalidOperation, ROUND_HALF_UP
from typing import Any
from urllib.parse import urlsplit

from tripwright.genui.expr import (
    FormulaError,
    ast_constants,
    ast_variables,
    parse_formula,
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
)
from tripwright.genui.directives import extract_inline_fare_refs, strip_verified_inline_refs
from tripwright.site.privacy import PUBLIC_BLOCKS, Policy, scan_text

# Dimensionless constants permitted directly inside arithmetic formulas (D-03 / DESIGN Port 3).
ALLOWED_FORMULA_CONSTANTS: frozenset[int] = frozenset({-1, 0, 1, 2, 100, 10000})

_ZERO_WIDTH_RE = re.compile(r"[\u200b-\u200f\u2060\ufeff]")
_CURRENCY_SYMBOLS = r"€|£|\$|¥|￥|Kč|₺|₩|zł"
_CURRENCY_CODES = r"EUR|USD|CHF|GBP|CNY|RMB|SEK|CZK|HUF|JPY|PLN|DKK|NOK|AUD|CAD|HKD|TRY|KRW"
_CURRENCY_WORDS = (
    r"kr\.?|Ft|Fr\.|Franken|€uro|欧元?|法郎|英镑|美元|日元|克朗|福林|人民币"
    r"|块|元"
    r"|euros?|dollars?|yen|kronor|crowns?|pounds?"
)
_NUM_LIT = r"-?[0-9]+(?:[.,\s][0-9]{3})*(?:[.,][0-9]{1,2}|(?:\.-))?"

# Bare currency/price literal detector for unverified text fields.
_BARE_PRICE_RE = re.compile(
    r"(?:"
    rf"(?:{_CURRENCY_SYMBOLS}|Fr\.)\s*{_NUM_LIT}"
    rf"|\b(?:{_CURRENCY_CODES})\s*{_NUM_LIT}"
    rf"|{_NUM_LIT}\s*(?:{_CURRENCY_SYMBOLS})"
    rf"|{_NUM_LIT}\s*(?:{_CURRENCY_CODES})\b"
    rf"|{_NUM_LIT}\s*(?:{_CURRENCY_WORDS})(?![A-Za-z])"
    rf"|(?<![0-9])[0-9]{{1,6}}\.-"
    r")",
    re.I,
)

_TRAD_UNIT_TRANS = str.maketrans({"塊": "块", "圓": "元"})
_NODE_FARE_RE = re.compile(r":\s*fare\s*\[", re.I)
INLINE_FARE_LIKE_RE = re.compile(r":fare\s*\[", re.I)
_ESTIMATE_HINT = (
    "Bind a verified fare_id or use assumption=True with amount_minor (or a declared assumption_key) "
    "to show the Unverified estimate badge and page banner."
)


def normalize_fare_text(text: str) -> str:
    return _ZERO_WIDTH_RE.sub("", unicodedata.normalize("NFKC", _html.unescape(text)))


def verified_ratio(value: Any) -> float | None:
    if isinstance(value, bool) or not isinstance(value, (int, float, str)):
        return None
    try:
        ratio = float(value)
    except (ValueError, OverflowError):
        return None
    return ratio if math.isfinite(ratio) else None


_STRUCTURAL_SKIP_KEYS: frozenset[str] = frozenset({
    "slug",  # an address, often with a random end such as "-cad1a9"
    "schema_version",
    "kind",
    "type",
    "placement",
    "triggered_by",
    "tone",
    "winner_mode",
    "url",
    "fare_id",
    "fare_ids",
    "evidence_id",
    "hours_evidence_id",
    "entry_fare_id",
    "rental_fare_id",
    "formula_ref",
    "assumption_key",
    "currency",
    "formulas",
    "assumptions",
    "control_key",
    "default_option",
    "source",
    "target",
})


def _normalize_price_scan_text(text: str) -> str:
    return re.sub(r"\s+", " ", normalize_fare_text(text).translate(_TRAD_UNIT_TRANS))


def find_bare_price_literal(text: str | None) -> str | None:
    """Single deterministic per-match bare price scanner (NFKC + finditer; zero context-guessing for homographs).

    Normalizes fullwidth digits/symbols via NFKC and traditional 塊/圓 before scanning.
    Homographs such as '块', '元', and 'pounds' are fail-closed with a clear fix_hint instructing agents
    to use unambiguous non-price units (lb/kg/面/座) instead of fragile lexical allowlists.
    """
    if not text:
        return None
    cleaned = _normalize_price_scan_text(strip_verified_inline_refs(text))
    for match in _BARE_PRICE_RE.finditer(cleaned):
        raw = match.group(0)
        # Only exempt exact 4-digit year notation like "2026.-" (no leading zeros, no currency symbol).
        if raw.endswith(".-") and raw[:-2].isdigit():
            num_part = raw[:-2]
            if len(num_part) == 4 and 1900 <= int(num_part) <= 2100:
                continue
            return raw
        return raw
    return None


def has_bare_price_literal(text: str | None) -> bool:
    return find_bare_price_literal(text) is not None


def _to_minor_cents(amount: int | float | str | Decimal) -> int:
    try:
        dec = Decimal(str(amount))
    except (InvalidOperation, ValueError) as exc:
        raise ValueError(f"Invalid monetary amount {amount!r}") from exc
    return int((dec * Decimal("100")).quantize(Decimal("1"), rounding=ROUND_HALF_UP))


def _is_stale(fetched_at: str | None, valid_until: str | None, *, now_dt: datetime, ttl_hours: int = 12) -> bool:
    try:
        if valid_until:
            return datetime.fromisoformat(valid_until.replace("Z", "+00:00")) <= now_dt
        if fetched_at:
            fetched = datetime.fromisoformat(fetched_at.replace("Z", "+00:00"))
            return fetched + timedelta(hours=ttl_hours) <= now_dt
    except ValueError:
        return False
    return False


@dataclass(frozen=True)
class LedgerFare:
    id: str
    amount_minor: int
    currency: str = "EUR"
    unit: str = "per_person"
    label: str = ""
    evidence_id: str | None = None
    url: str | None = None
    quote: str | None = None
    fetched_at: str | None = None
    valid_until: str | None = None
    stale: bool = False

    def to_dict(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "amountMinor": self.amount_minor,
            "currency": self.currency,
            "unit": self.unit,
            "label": self.label or self.id,
            "evidenceId": self.evidence_id,
            "url": self.url,
            "quote": self.quote,
            "fetchedAt": self.fetched_at,
            "validUntil": self.valid_until,
            "stale": self.stale,
        }


@dataclass
class PriceLedger:
    """Server-side read-only verified price and evidence ledger (Plane 1: state._ledger)."""
    fares: dict[str, LedgerFare] = field(default_factory=dict)
    evidence: dict[str, dict[str, Any]] = field(default_factory=dict)

    @classmethod
    def from_dict(cls, data: dict[str, Any] | "PriceLedger") -> "PriceLedger":
        if isinstance(data, cls):
            return data
        fares: dict[str, LedgerFare] = {}
        raw_fares = data.get("fares") or {}
        if isinstance(raw_fares, dict):
            for fid, item in raw_fares.items():
                if isinstance(item, LedgerFare):
                    fares[fid] = item
                elif isinstance(item, dict):
                    amount_minor = item.get("amount_minor")
                    if amount_minor is None:
                        amount_minor = item.get("amountMinor")
                    if amount_minor is None and item.get("amount") is not None:
                        amount_minor = _to_minor_cents(item["amount"])
                    if amount_minor is None:
                        raise ValueError(f"Ledger fare {fid!r} requires amount_minor")
                    fares[fid] = LedgerFare(
                        id=str(item.get("id") or fid),
                        amount_minor=int(amount_minor),
                        currency=str(item.get("currency") or "EUR"),
                        unit=str(item.get("unit") or "per_person"),
                        label=str(item.get("label") or fid),
                        evidence_id=item.get("evidence_id") or item.get("evidenceId"),
                        url=item.get("url"),
                        quote=item.get("quote"),
                        fetched_at=item.get("fetched_at") or item.get("fetchedAt"),
                        valid_until=item.get("valid_until") or item.get("validUntil"),
                        stale=bool(item.get("stale", False)),
                    )
        evidence: dict[str, dict[str, Any]] = {}
        raw_ev = data.get("evidence") or {}
        if isinstance(raw_ev, dict):
            for eid, item in raw_ev.items():
                if isinstance(item, dict):
                    evidence[str(eid)] = dict(item, id=str(item.get("id") or eid))
        elif isinstance(raw_ev, list):
            for item in raw_ev:
                if isinstance(item, dict) and item.get("id"):
                    evidence[str(item["id"])] = dict(item)
        return cls(fares=fares, evidence=evidence)

    @classmethod
    def from_trip_snapshot(cls, snapshot: dict[str, Any], *, now_iso: str | None = None) -> "PriceLedger":
        """Deterministically hydrate Plane 1 _ledger from committed plan + evidence records."""
        now_dt = (
            datetime.fromisoformat(now_iso.replace("Z", "+00:00"))
            if now_iso else datetime.now(timezone.utc)
        )
        evidence_map: dict[str, dict[str, Any]] = {}
        fares: dict[str, LedgerFare] = {}

        for ev in snapshot.get("evidence") or []:
            if not isinstance(ev, dict) or not ev.get("id"):
                continue
            eid = str(ev["id"])
            ttl = 12 if ev.get("type") == "fare" else 168
            stale = bool(ev.get("stale")) or _is_stale(ev.get("fetched_at"), ev.get("valid_until"), now_dt=now_dt, ttl_hours=ttl)
            evidence_map[eid] = {
                "id": eid,
                "type": ev.get("type") or ev.get("kind") or "web",
                "source": ev.get("source"),
                "url": ev.get("url"),
                "quote": ev.get("quote"),
                "claim": ev.get("claim"),
                "fetchedAt": ev.get("fetched_at"),
                "validUntil": ev.get("valid_until"),
                "countsAsChecked": bool(ev.get("counts_as_checked", True)),
                "stale": stale,
            }
            sp = ev.get("structured_price")
            if isinstance(sp, dict) and sp.get("amount_minor") is not None:
                fid = str(sp.get("fare_id") or eid)
                fares[fid] = LedgerFare(
                    id=fid,
                    amount_minor=int(sp["amount_minor"]),
                    currency=str(sp.get("currency") or "EUR"),
                    unit=str(sp.get("unit") or "per_person"),
                    label=str(ev.get("claim") or fid),
                    evidence_id=eid,
                    url=ev.get("url"),
                    quote=ev.get("quote"),
                    fetched_at=ev.get("fetched_at"),
                    valid_until=ev.get("valid_until"),
                    stale=stale,
                )

        plan = snapshot.get("plan") if isinstance(snapshot.get("plan"), dict) else snapshot
        for booking in plan.get("bookings") or []:
            if not isinstance(booking, dict):
                continue
            for fare in booking.get("fares") or []:
                if not isinstance(fare, dict) or not fare.get("id"):
                    continue
                if fare.get("amount_per_person") is None and fare.get("amount_minor") is None:
                    continue
                fid = str(fare["id"])
                amount_minor = (
                    int(fare["amount_minor"])
                    if fare.get("amount_minor") is not None
                    else _to_minor_cents(fare["amount_per_person"])
                )
                eid = fare.get("evidence_id")
                ev_rec = evidence_map.get(str(eid)) if eid else None
                # Only keep evidence_id when a real backing evidence record exists and counts as checked.
                valid_eid = str(eid) if (ev_rec is not None and ev_rec.get("countsAsChecked", True)) else None
                stale = bool(ev_rec.get("stale")) if ev_rec else bool(fare.get("estimated", False))
                fares[fid] = LedgerFare(
                    id=fid,
                    amount_minor=amount_minor,
                    currency=str(fare.get("currency") or "EUR"),
                    unit="per_person",
                    label=str(fare.get("ticket") or fare.get("segment") or fid),
                    evidence_id=valid_eid,
                    url=ev_rec.get("url") if ev_rec else None,
                    quote=ev_rec.get("quote") if ev_rec else None,
                    fetched_at=ev_rec.get("fetchedAt") if ev_rec else None,
                    valid_until=ev_rec.get("validUntil") if ev_rec else None,
                    stale=stale,
                )

        return cls(fares=fares, evidence=evidence_map)

    def effective_evidence_id(self, fare: LedgerFare) -> str | None:
        if not fare.evidence_id:
            return None
        if fare.evidence_id in self.evidence or fare.url or fare.quote:
            return fare.evidence_id
        return None

    def to_ir_dict(self) -> dict[str, Any]:
        evidence = dict(self.evidence)
        fares_out: dict[str, dict[str, Any]] = {}
        for fid, fare in self.fares.items():
            eff_ev = self.effective_evidence_id(fare)
            if eff_ev and eff_ev not in evidence:
                host = urlsplit(fare.url).hostname if fare.url else None
                evidence[eff_ev] = {
                    "id": eff_ev,
                    "type": "fare",
                    "source": host or fare.id,
                    "url": fare.url,
                    "claim": fare.label or fare.id,
                    "quote": fare.quote,
                    "fetchedAt": fare.fetched_at,
                    "validUntil": fare.valid_until,
                    "stale": fare.stale,
                }
            d = fare.to_dict()
            d["evidenceId"] = eff_ev
            fares_out[fid] = d
        return {
            "fares": fares_out,
            "evidence": evidence,
        }


@dataclass(frozen=True)
class GuardRefusal:
    field_path: str
    message: str
    suggested_fare_ids: list[str] = field(default_factory=list)
    code: str = "bare_price_in_canvas"
    raw_value: Any = None
    fix_hint: str = ""

    def to_dict(self) -> dict[str, Any]:
        return {
            "code": self.code,
            "field_path": self.field_path,
            "message": self.message,
            "raw_value": self.raw_value,
            "suggested_fare_ids": list(self.suggested_fare_ids),
            "fix_hint": self.fix_hint,
        }


@dataclass
class GuardResult:
    ok: bool
    refusals: list[GuardRefusal] = field(default_factory=list)
    privacy_findings: list[tuple[int, str]] = field(default_factory=list)
    degraded: bool = False
    contains_assumption: bool = False
    stale_evidence_ids: list[str] = field(default_factory=list)


def _suggest_ids(token: str, pool: dict[str, Any], limit: int = 4) -> list[str]:
    if not pool:
        return []
    folded = token.casefold()
    parts = [p for p in re.split(r"[^a-z0-9]+", folded) if len(p) >= 2]
    scored: list[tuple[int, str]] = []
    for key, val in pool.items():
        hay = key.casefold()
        if isinstance(val, LedgerFare):
            hay += " " + val.label.casefold()
        elif isinstance(val, dict):
            hay += " " + str(val.get("claim") or "").casefold()
        score = sum(2 if p in key.casefold() else (1 if p in hay else 0) for p in parts)
        if folded and folded in hay:
            score += 3
        scored.append((score, key))
    scored.sort(key=lambda item: (-item[0], item[1]))
    top = [key for score, key in scored if score > 0][:limit]
    return top if top else sorted(pool)[:limit]


def _detect_formula_cycles(formula_deps: dict[str, set[str]]) -> list[str]:
    cycles: list[str] = []
    visiting: set[str] = set()
    visited: set[str] = set()

    def dfs(name: str) -> None:
        if name in visited:
            return
        if name in visiting:
            cycles.append(name)
            return
        visiting.add(name)
        for dep in sorted(formula_deps.get(name, ())):
            if dep in formula_deps:
                dfs(dep)
        visiting.remove(name)
        visited.add(name)

    for fname in sorted(formula_deps):
        dfs(fname)
    return cycles


def infer_currency_env(
    doc: PageDoc,
    ledger: PriceLedger,
) -> tuple[dict[str, set[str]], dict[str, set[str]]]:
    """Single source of truth for symbol & formula currency inference shared by SpecLedgerGuard and compile_pagedoc."""
    symbol_currencies: dict[str, set[str]] = {}
    for fid, fare in ledger.fares.items():
        symbol_currencies[fid] = {fare.currency.upper()}
    for akey, asm in doc.assumptions.items():
        symbol_currencies[akey] = {asm.currency.upper()}

    for ctrl in doc.controls:
        ctrl_currs: set[str] = set()
        for opt in ctrl.options:
            if opt.fare_id and opt.fare_id in ledger.fares:
                ctrl_currs.add(ledger.fares[opt.fare_id].currency.upper())
            elif opt.assumption_key and opt.assumption_key in doc.assumptions:
                ctrl_currs.add(doc.assumptions[opt.assumption_key].currency.upper())
            elif opt.amount_minor is not None and opt.assumption:
                opt_curr = getattr(opt, "currency", None)
                if opt_curr:
                    ctrl_currs.add(str(opt_curr).upper())
        if ctrl_currs:
            symbol_currencies[ctrl.key] = ctrl_currs

    for block in doc.blocks:
        if isinstance(block, BudgetCalcBlock):
            for day_item in block.daily_defaults:
                d_currs: set[str] = set()
                for opt in day_item.options:
                    if opt.fare_id and opt.fare_id in ledger.fares:
                        d_currs.add(ledger.fares[opt.fare_id].currency.upper())
                    elif opt.assumption_key and opt.assumption_key in doc.assumptions:
                        d_currs.add(doc.assumptions[opt.assumption_key].currency.upper())
                    elif getattr(opt, "currency", None):
                        d_currs.add(str(opt.currency).upper())
                if d_currs:
                    symbol_currencies[day_item.control_key] = d_currs

    formula_vars: dict[str, set[str]] = {}
    for fname, expr_str in doc.formulas.items():
        try:
            formula_vars[fname] = ast_variables(parse_formula(expr_str))
        except FormulaError:
            formula_vars[fname] = set()

    def _collect(fname: str, seen: set[str]) -> set[str]:
        if fname in seen:
            return set()
        next_seen = seen | {fname}
        currs: set[str] = set()
        for var in formula_vars.get(fname, ()):
            if var in symbol_currencies:
                currs |= symbol_currencies[var]
            elif var in formula_vars:
                currs |= _collect(var, next_seen)
        return currs

    formula_currencies: dict[str, set[str]] = {
        fname: _collect(fname, set()) for fname in formula_vars
    }
    return symbol_currencies, formula_currencies


def resolve_slot_currency(
    explicit: str | None,
    formula_ref: str | None,
    formula_currencies: dict[str, set[str]],
    *,
    fallback: str = "EUR",
) -> str:
    """Resolve the authoritative display currency for any formula/price slot without blind EUR overwrite."""
    if explicit:
        return explicit.upper()
    if formula_ref:
        inferred = formula_currencies.get(formula_ref, set())
        if len(inferred) == 1:
            return next(iter(inferred))
    return fallback.upper()


class SpecLedgerGuard:
    """Validates a PageDoc against the verified PriceLedger and privacy rules."""

    def __init__(self, *, allowed_constants: frozenset[int] = ALLOWED_FORMULA_CONSTANTS):
        self.allowed_constants = allowed_constants

    def check(
        self,
        doc: PageDoc,
        ledger: PriceLedger | dict[str, Any],
        *,
        consecutive_failures: int = 0,
        privacy_policy: Policy | None = None,
    ) -> GuardResult:
        resolved = PriceLedger.from_dict(ledger)
        refusals: list[GuardRefusal] = []
        stale_ids: set[str] = set()
        contains_assumption = bool(doc.assumptions)

        # 1. Privacy gate (hard stop — never bypassed by 2-strike degradation).
        policy = privacy_policy or Policy(blocks=PUBLIC_BLOCKS)
        serialized = json.dumps(doc.model_dump(mode="json"), ensure_ascii=False, indent=1)
        privacy_findings = scan_text(serialized, policy)
        if privacy_findings:
            cats = sorted({cat for _, cat in privacy_findings})
            refusals.append(GuardRefusal(
                field_path="$",
                code="privacy_blocked",
                message=f"Privacy scan blocked canvas {doc.slug!r}: found {', '.join(cats)} (values omitted)",
                suggested_fare_ids=[],
                fix_hint="Remove credentials, payment cards, identity numbers, or booking references before publishing.",
            ))
            return GuardResult(
                ok=False,
                refusals=refusals,
                privacy_findings=privacy_findings,
                degraded=False,
                contains_assumption=contains_assumption,
            )

        if doc.delete:
            return GuardResult(ok=True)

        # Collect declared control keys (including R-18 daily_defaults control_keys).
        control_keys: set[str] = {ctrl.key for ctrl in doc.controls}
        for block in doc.blocks:
            if isinstance(block, BudgetCalcBlock):
                for day_item in block.daily_defaults:
                    control_keys.add(day_item.control_key)

        assumption_keys: set[str] = set(doc.assumptions.keys())
        formula_names: set[str] = set(doc.formulas.keys())
        all_known_vars = set(resolved.fares.keys()) | control_keys | assumption_keys | formula_names

        def check_fare_id(fid: str, path: str) -> None:
            if fid not in resolved.fares:
                suggestions = _suggest_ids(fid, resolved.fares)
                refusals.append(GuardRefusal(
                    field_path=path,
                    code="unknown_fare_id",
                    message=f"Fare {fid!r} is not in the verified ledger",
                    raw_value=fid,
                    suggested_fare_ids=suggestions,
                    fix_hint="Use a verified fare_id, or record the fare with query(kind='web_evidence') first.",
                ))
            else:
                fare = resolved.fares[fid]
                if fare.stale or (fare.evidence_id and resolved.evidence.get(fare.evidence_id, {}).get("stale")):
                    stale_ids.add(fare.evidence_id or fid)

        def check_evidence_id(eid: str, path: str) -> None:
            if eid not in resolved.evidence:
                suggestions = _suggest_ids(eid, resolved.evidence)
                refusals.append(GuardRefusal(
                    field_path=path,
                    code="unknown_evidence_id",
                    message=f"Evidence {eid!r} is not in the trip evidence ledger",
                    raw_value=eid,
                    suggested_fare_ids=suggestions,
                    fix_hint=(
                        f"Use a recorded evidence_id ({', '.join(suggestions)}) or record it with query(kind='web_evidence')."
                        if suggestions else "Record the page first with query(kind='web_evidence')."
                    ),
                ))
            elif resolved.evidence[eid].get("stale"):
                stale_ids.add(eid)

        scanned_paths: set[str] = set()

        def check_bare_text(text: str | None, path: str, *, allow_assumption: bool = False) -> None:
            scanned_paths.add(path)
            if not text or allow_assumption:
                return
            raw = find_bare_price_literal(text)
            if raw is not None:
                suggestions = _suggest_ids(path + " " + text, resolved.fares)
                refusals.append(GuardRefusal(
                    field_path=path,
                    code="bare_price_in_canvas",
                    message=f"Unverified bare price literal {raw!r} found at {path}",
                    raw_value=raw,
                    suggested_fare_ids=suggestions,
                    fix_hint=_ESTIMATE_HINT + " For non-price measurements use unambiguous units such as lb/kg/面/座.",
                ))

        def check_bi(bi_val: Any, path: str, *, allow_assumption: bool = False) -> None:
            if bi_val is None:
                return
            if isinstance(bi_val, str):
                check_bare_text(bi_val, path, allow_assumption=allow_assumption)
                return
            scanned_paths.add(f"{path}.zh")
            scanned_paths.add(f"{path}.en")
            zh = getattr(bi_val, "zh", None)
            en = getattr(bi_val, "en", None)
            if zh:
                check_bare_text(zh, f"{path}.zh", allow_assumption=allow_assumption)
            if en and en != zh:
                check_bare_text(en, f"{path}.en", allow_assumption=allow_assumption)

        # Scan top-level title & summary for bare prices.
        check_bi(doc.title, "title")
        if doc.summary is not None:
            check_bi(doc.summary, "summary")

        def _is_rendered_assumption(entry: Any) -> bool:
            """True iff entry carries an assumption amount (amount_minor or declared assumption_key)
            that lights up contains_assumption (page banner) AND renders an inline assumption badge."""
            if isinstance(entry, dict):
                if entry.get("fare_id") or entry.get("formula_ref") or entry.get("evidence_id"):
                    return False
                akey = entry.get("assumption_key")
                return (
                    (entry.get("assumption") is True and entry.get("amount_minor") is not None)
                    or (isinstance(akey, str) and akey in assumption_keys)
                )
            if getattr(entry, "fare_id", None) or getattr(entry, "formula_ref", None) or getattr(entry, "evidence_id", None):
                return False
            akey = getattr(entry, "assumption_key", None)
            return (
                (bool(getattr(entry, "assumption", False)) and getattr(entry, "amount_minor", None) is not None)
                or (isinstance(akey, str) and akey in assumption_keys)
            )

        # 2. Validate controls & their options (prevent smuggled bare prices in default/option values).
        for idx, ctrl in enumerate(doc.controls):
            cpath = f"controls.{idx}"
            check_bi(ctrl.label, f"{cpath}.label")
            if ctrl.unit:
                check_bare_text(ctrl.unit, f"{cpath}.unit")
            if not ctrl.options and isinstance(ctrl.default, int) and not isinstance(ctrl.default, bool):
                if abs(ctrl.default) > 100:
                    refusals.append(GuardRefusal(
                        field_path=f"{cpath}.default",
                        code="bare_price_in_canvas",
                        message=f"Control {ctrl.key!r} default={ctrl.default} exceeds dimensionless quantity bound (>100); bind a fare_id or assumption instead",
                        raw_value=ctrl.default,
                        suggested_fare_ids=_suggest_ids(ctrl.key, resolved.fares),
                        fix_hint="Use controls only for small quantities (<=100). " + _ESTIMATE_HINT,
                    ))
            for oidx, opt in enumerate(ctrl.options):
                opt_path = f"{cpath}.options.{oidx}"
                check_bi(opt.label, f"{opt_path}.label", allow_assumption=_is_rendered_assumption(opt))
                if opt.fare_id:
                    check_fare_id(opt.fare_id, f"{opt_path}.fare_id")
                elif opt.assumption_key:
                    if opt.assumption_key not in assumption_keys:
                        refusals.append(GuardRefusal(
                            field_path=f"{opt_path}.assumption_key",
                            code="unknown_fare_id",
                            message=f"Assumption {opt.assumption_key!r} not declared in doc.assumptions",
                            raw_value=opt.assumption_key,
                            suggested_fare_ids=_suggest_ids(opt.assumption_key, resolved.fares),
                            fix_hint="Declare the key in doc.assumptions or bind a verified fare_id.",
                        ))
                    else:
                        contains_assumption = True
                elif opt.amount_minor is not None:
                    if opt.assumption:
                        contains_assumption = True
                    else:
                        suggestions = _suggest_ids(str(opt.value), resolved.fares)
                        refusals.append(GuardRefusal(
                            field_path=f"{opt_path}.amount_minor",
                            code="bare_price_in_canvas",
                            message=f"Hardcoded amount_minor={opt.amount_minor} without fare_id or assumption=True",
                            raw_value=opt.amount_minor,
                            suggested_fare_ids=suggestions,
                            fix_hint=_ESTIMATE_HINT,
                        ))
                elif isinstance(opt.value, int) and not isinstance(opt.value, bool) and abs(opt.value) > 100:
                    refusals.append(GuardRefusal(
                        field_path=f"{opt_path}.value",
                        code="bare_price_in_canvas",
                        message=f"Select option value={opt.value} looks like an unverified price literal; bind fare_id or assumption=True",
                        raw_value=opt.value,
                        suggested_fare_ids=_suggest_ids(ctrl.key, resolved.fares),
                        fix_hint=_ESTIMATE_HINT,
                    ))

        # 3. Validate formulas (syntax, depth, bare numeric literals, symbol resolution, DAG cycles, currency consistency).
        formula_deps: dict[str, set[str]] = {}
        formula_direct_vars: dict[str, set[str]] = {}
        for fname, expr_str in doc.formulas.items():
            fpath = f"formulas.{fname}"
            try:
                ast = parse_formula(expr_str)
            except FormulaError as exc:
                refusals.append(GuardRefusal(
                    field_path=fpath,
                    code="formula_error",
                    message=f"Invalid formula {fname!r}: {exc}",
                    raw_value=expr_str,
                    suggested_fare_ids=sorted(resolved.fares)[:4],
                    fix_hint="Use pure integer arithmetic with whitelisted operators/functions and depth <= 24.",
                ))
                continue

            for const in ast_constants(ast):
                if const not in self.allowed_constants:
                    suggestions = _suggest_ids(fname, resolved.fares)
                    refusals.append(GuardRefusal(
                        field_path=fpath,
                        code="bare_price_in_canvas",
                        message=(
                            f"Bare numeric literal {const} in formula {fname!r} is disallowed "
                            f"(allowed dimensionless constants: {sorted(self.allowed_constants)})"
                        ),
                        raw_value=const,
                        suggested_fare_ids=suggestions,
                        fix_hint="Replace the numeric literal with a fare_id or an assumption_key declared with amount_minor.",
                    ))

            used_vars = ast_variables(ast)
            formula_direct_vars[fname] = set(used_vars)
            formula_deps[fname] = used_vars & formula_names
            for var in sorted(used_vars):
                if var not in all_known_vars:
                    suggestions = _suggest_ids(var, resolved.fares)
                    refusals.append(GuardRefusal(
                        field_path=fpath,
                        code="unknown_fare_id",
                        message=f"Unresolved symbol {var!r} in formula {fname!r}",
                        raw_value=var,
                        suggested_fare_ids=suggestions,
                        fix_hint=(
                            f"Bind {var!r} to a verified fare_id ({', '.join(suggestions)}), "
                            "a control key, or an explicit assumption."
                            if suggestions else
                            f"Define {var!r} as a control, an assumption, or a recorded fare_id."
                        ),
                    ))
                elif var in resolved.fares:
                    check_fare_id(var, f"{fpath}.{var}")
                elif var in assumption_keys:
                    contains_assumption = True

        cycles = set(_detect_formula_cycles(formula_deps))
        for cyc in sorted(cycles):
            refusals.append(GuardRefusal(
                field_path=f"formulas.{cyc}",
                code="formula_cycle",
                message=f"Cyclic formula dependency involving {cyc!r}",
                raw_value=cyc,
                fix_hint="Break the cycle so formulas form a directed acyclic graph (DAG).",
            ))

        _symbol_currencies, formula_currencies = infer_currency_env(doc, resolved)

        for fname in sorted(formula_direct_vars):
            if fname in cycles:
                continue
            currs = formula_currencies.get(fname, set())
            if len(currs) > 1:
                refusals.append(GuardRefusal(
                    field_path=f"formulas.{fname}",
                    code="currency_mismatch",
                    message=f"Formula {fname!r} mixes incompatible currencies: {', '.join(sorted(currs))}",
                    raw_value=sorted(currs),
                    fix_hint="Keep each formula within a single currency or convert via an explicit recorded fare/rate first.",
                ))

        def check_slot_currency(explicit: str | None, formula_ref: str, field_path: str) -> None:
            if not explicit:
                return
            exp_u = explicit.upper()
            inferred = formula_currencies.get(formula_ref, set())
            if inferred and exp_u not in inferred:
                refusals.append(GuardRefusal(
                    field_path=field_path,
                    code="currency_mismatch",
                    message=f"Slot at {field_path} specifies currency={exp_u} but formula {formula_ref!r} uses {sorted(inferred)}",
                    raw_value=sorted(inferred),
                    fix_hint=f"Set currency to {sorted(inferred)[0]} or omit explicit currency to infer from {formula_ref!r}.",
                ))

        # 4. Validate semantic blocks.
        for bidx, block in enumerate(doc.blocks):
            bpath = f"blocks.{bidx}"
            if isinstance(block, BudgetCalcBlock):
                check_bi(block.title, f"{bpath}.title")
                block_explicit_curr = block.currency.upper() if block.currency else None
                block_scenario_currs: set[str] = set()
                for sidx, sc in enumerate(block.scenarios):
                    spath = f"{bpath}.scenarios.{sidx}"
                    check_bi(sc.label, f"{spath}.label")
                    check_bi(sc.badge, f"{spath}.badge")
                    if sc.formula_ref not in formula_names:
                        refusals.append(GuardRefusal(
                            field_path=f"{spath}.formula_ref",
                            code="formula_error",
                            message=f"Scenario {sc.id!r} references unknown formula {sc.formula_ref!r}",
                            raw_value=sc.formula_ref,
                            fix_hint=f"Define {sc.formula_ref!r} in doc.formulas.",
                        ))
                    else:
                        sc_currs = formula_currencies.get(sc.formula_ref, set())
                        block_scenario_currs |= sc_currs
                        check_slot_currency(block_explicit_curr, sc.formula_ref, f"{spath}.formula_ref")
                    for fid in sc.fare_ids:
                        check_fare_id(fid, f"{spath}.fare_ids.{fid}")
                    for lidx, line in enumerate(sc.breakdown):
                        lpath = f"{spath}.breakdown.{lidx}"
                        if line.fare_id:
                            check_fare_id(line.fare_id, f"{lpath}.fare_id")
                            if line.currency and line.fare_id in resolved.fares:
                                fcurr = resolved.fares[line.fare_id].currency.upper()
                                if line.currency.upper() != fcurr:
                                    refusals.append(GuardRefusal(
                                        field_path=f"{lpath}.currency",
                                        code="currency_mismatch",
                                        message=f"Breakdown currency={line.currency.upper()} does not match fare {line.fare_id!r} ({fcurr})",
                                        raw_value=line.currency,
                                        fix_hint=f"Use {fcurr} or omit breakdown currency.",
                                    ))
                        elif line.formula_ref:
                            if line.formula_ref not in formula_names:
                                refusals.append(GuardRefusal(
                                    field_path=f"{lpath}.formula_ref",
                                    code="formula_error",
                                    message=f"Breakdown references unknown formula {line.formula_ref!r}",
                                    raw_value=line.formula_ref,
                                    fix_hint=f"Define {line.formula_ref!r} in doc.formulas.",
                                ))
                            else:
                                check_slot_currency(line.currency, line.formula_ref, f"{lpath}.currency")
                        elif line.assumption_key:
                            if line.assumption_key not in assumption_keys:
                                refusals.append(GuardRefusal(
                                    field_path=f"{lpath}.assumption_key",
                                    code="unknown_fare_id",
                                    message=f"Unknown assumption_key {line.assumption_key!r}",
                                    raw_value=line.assumption_key,
                                    suggested_fare_ids=_suggest_ids(line.assumption_key, resolved.fares),
                                    fix_hint="Declare assumption_key in doc.assumptions or bind fare_id.",
                                ))
                            else:
                                contains_assumption = True
                        elif line.amount_minor is not None:
                            if line.assumption:
                                contains_assumption = True
                            else:
                                refusals.append(GuardRefusal(
                                    field_path=f"{lpath}.amount_minor",
                                    code="bare_price_in_canvas",
                                    message=f"Bare amount_minor={line.amount_minor} in budget breakdown without fare_id or assumption=True",
                                    raw_value=line.amount_minor,
                                    suggested_fare_ids=_suggest_ids(line.label.en, resolved.fares),
                                    fix_hint=_ESTIMATE_HINT,
                                ))
                        line_is_asm = _is_rendered_assumption(line)
                        check_bi(line.label, f"{lpath}.label", allow_assumption=line_is_asm)
                        check_bi(line.note, f"{lpath}.note", allow_assumption=line_is_asm)

                if len(block_scenario_currs) > 1:
                    refusals.append(GuardRefusal(
                        field_path=f"{bpath}.scenarios",
                        code="currency_mismatch",
                        message=f"Budget calculator compares scenarios with incompatible currencies: {', '.join(sorted(block_scenario_currs))}",
                        raw_value=sorted(block_scenario_currs),
                        fix_hint="Split different currencies into separate budget_calc blocks or convert via an explicit recorded rate.",
                    ))

                for didx, day_item in enumerate(block.daily_defaults):
                    dpath = f"{bpath}.daily_defaults.{didx}"
                    check_bi(day_item.label, f"{dpath}.label")
                    for oidx, opt in enumerate(day_item.options):
                        opath = f"{dpath}.options.{oidx}"
                        check_bi(opt.label, f"{opath}.label", allow_assumption=_is_rendered_assumption(opt))
                        if opt.fare_id:
                            check_fare_id(opt.fare_id, f"{opath}.fare_id")
                        elif opt.assumption_key:
                            if opt.assumption_key not in assumption_keys:
                                refusals.append(GuardRefusal(
                                    field_path=f"{opath}.assumption_key",
                                    code="unknown_fare_id",
                                    message=f"Unknown assumption_key {opt.assumption_key!r}",
                                    raw_value=opt.assumption_key,
                                    suggested_fare_ids=_suggest_ids(opt.assumption_key, resolved.fares),
                                    fix_hint="Declare assumption_key in doc.assumptions or bind fare_id.",
                                ))
                            else:
                                contains_assumption = True
                        elif opt.amount_minor is not None:
                            if opt.assumption:
                                contains_assumption = True
                            else:
                                refusals.append(GuardRefusal(
                                    field_path=f"{opath}.amount_minor",
                                    code="bare_price_in_canvas",
                                    message=f"Bare amount_minor={opt.amount_minor} in daily_defaults without fare_id or assumption=True",
                                    raw_value=opt.amount_minor,
                                    suggested_fare_ids=_suggest_ids(opt.id, resolved.fares),
                                    fix_hint=_ESTIMATE_HINT,
                                ))

            elif isinstance(block, SpotCardsBlock):
                check_bi(block.title, f"{bpath}.title")
                for cidx, card in enumerate(block.cards):
                    cpath = f"{bpath}.cards.{cidx}"
                    check_bare_text(card.name, f"{cpath}.name")
                    check_bare_text(card.area, f"{cpath}.area")
                    check_bare_text(card.hours_text, f"{cpath}.hours_text")
                    check_bi(card.transit, f"{cpath}.transit")
                    check_bi(card.recommend_reason, f"{cpath}.recommend_reason")
                    if card.entry_fare_id:
                        check_fare_id(card.entry_fare_id, f"{cpath}.entry_fare_id")
                    elif card.entry_assumption is not None:
                        contains_assumption = True
                    if card.rental_fare_id:
                        check_fare_id(card.rental_fare_id, f"{cpath}.rental_fare_id")
                    elif card.rental_assumption is not None:
                        contains_assumption = True
                    if card.hours_evidence_id:
                        check_evidence_id(card.hours_evidence_id, f"{cpath}.hours_evidence_id")
                    if card.price_text:
                        check_bare_text(card.price_text, f"{cpath}.price_text")
                    for hidx, hl in enumerate(card.highlights):
                        check_bi(hl, f"{cpath}.highlights.{hidx}")

            elif isinstance(block, ComparisonTableBlock):
                check_bi(block.title, f"{bpath}.title")
                for col_idx, col in enumerate(block.columns):
                    check_bi(col.label, f"{bpath}.columns.{col_idx}.label")
                for ridx, row in enumerate(block.rows):
                    check_bi(row.label, f"{bpath}.rows.{ridx}.label")
                    for col_key, cell in row.cells.items():
                        cpath = f"{bpath}.rows.{ridx}.cells.{col_key}"
                        if isinstance(cell, str):
                            check_bare_text(cell, cpath)
                        elif isinstance(cell, TableCellRef):
                            if cell.fare_id:
                                check_fare_id(cell.fare_id, f"{cpath}.fare_id")
                                if cell.currency and cell.fare_id in resolved.fares:
                                    fcurr = resolved.fares[cell.fare_id].currency.upper()
                                    if cell.currency.upper() != fcurr:
                                        refusals.append(GuardRefusal(
                                            field_path=f"{cpath}.currency",
                                            code="currency_mismatch",
                                            message=f"Table cell currency={cell.currency.upper()} does not match fare {cell.fare_id!r} ({fcurr})",
                                            raw_value=cell.currency,
                                            fix_hint=f"Use {fcurr} or omit table cell currency.",
                                        ))
                            elif cell.evidence_id:
                                check_evidence_id(cell.evidence_id, f"{cpath}.evidence_id")
                            elif cell.formula_ref:
                                if cell.formula_ref not in formula_names:
                                    refusals.append(GuardRefusal(
                                        field_path=f"{cpath}.formula_ref",
                                        code="formula_error",
                                        message=f"Table cell references unknown formula {cell.formula_ref!r}",
                                        raw_value=cell.formula_ref,
                                        fix_hint=f"Define {cell.formula_ref!r} in doc.formulas.",
                                    ))
                                else:
                                    check_slot_currency(cell.currency, cell.formula_ref, f"{cpath}.currency")
                            elif cell.assumption_key:
                                if cell.assumption_key not in assumption_keys:
                                    refusals.append(GuardRefusal(
                                        field_path=f"{cpath}.assumption_key",
                                        code="unknown_fare_id",
                                        message=f"Unknown assumption_key {cell.assumption_key!r}",
                                        raw_value=cell.assumption_key,
                                        suggested_fare_ids=_suggest_ids(cell.assumption_key, resolved.fares),
                                        fix_hint="Declare assumption_key in doc.assumptions or bind fare_id.",
                                    ))
                                else:
                                    contains_assumption = True
                            elif cell.amount_minor is not None:
                                if cell.assumption:
                                    contains_assumption = True
                                else:
                                    refusals.append(GuardRefusal(
                                        field_path=f"{cpath}.amount_minor",
                                        code="bare_price_in_canvas",
                                        message=f"Bare amount_minor={cell.amount_minor} in table cell without fare_id or assumption=True",
                                        raw_value=cell.amount_minor,
                                        suggested_fare_ids=_suggest_ids(row.id + "_" + col_key, resolved.fares),
                                        fix_hint=_ESTIMATE_HINT,
                                    ))
                            elif cell.text is not None:
                                check_bi(cell.text, f"{cpath}.text", allow_assumption=_is_rendered_assumption(cell))

            elif isinstance(block, DecisionMatrixBlock):
                check_bi(block.title, f"{bpath}.title")
                for cidx, crit in enumerate(block.criteria):
                    check_bi(crit.label, f"{bpath}.criteria.{cidx}.label")
                for oidx, opt in enumerate(block.options):
                    check_bi(opt.label, f"{bpath}.options.{oidx}.label")
                    check_bi(opt.summary, f"{bpath}.options.{oidx}.summary")
                    for fid in opt.fare_ids:
                        check_fare_id(fid, f"{bpath}.options.{oidx}.fare_ids.{fid}")

            elif isinstance(block, EvidenceGraphBlock):
                check_bi(block.title, f"{bpath}.title")
                if isinstance(block.graph, dict):
                    raw_summary = block.graph.get("summary")
                    if raw_summary is not None and not isinstance(raw_summary, dict):
                        refusals.append(GuardRefusal(
                            field_path=f"{bpath}.graph.summary",
                            code="invalid_graph_summary",
                            message="Expected graph.summary to be an object mapping",
                            fix_hint="Set graph.summary to an object with numeric counts and verified_ratio (e.g. {\"verified_ratio\": 0.75}).",
                        ))
                    summary = raw_summary if isinstance(raw_summary, dict) else {}
                    if "verified_ratio" in summary and verified_ratio(summary["verified_ratio"]) is None:
                        refusals.append(GuardRefusal(
                            field_path=f"{bpath}.graph.summary.verified_ratio",
                            code="invalid_verified_ratio",
                            message="Expected a finite numeric verification ratio",
                            fix_hint="Set graph.summary.verified_ratio to a finite number between 0 and 1 (e.g. 0.75).",
                        ))
                    for nidx, node in enumerate(block.graph.get("nodes") or []):
                        if isinstance(node, dict):
                            raw_nid = str(node.get("id") or "")
                            nid_path = f"{bpath}.graph.nodes.{nidx}.id"
                            if _NODE_FARE_RE.search(normalize_fare_text(raw_nid)):
                                scanned_paths.add(nid_path)
                                refusals.append(GuardRefusal(
                                    field_path=nid_path,
                                    code="invalid_identifier",
                                    message=f"Graph node id {raw_nid!r} must not embed :fare[...] tokens",
                                    raw_value=raw_nid,
                                    fix_hint="Use a plain identifier for node.id and place :fare[...] tokens in label/quote/consequence.",
                                ))
                            elif raw_nid:
                                check_bare_text(raw_nid, nid_path)
                            for nkey, nval in node.items():
                                if nkey in ("id", "url") or not isinstance(nval, str) or not nval:
                                    continue
                                check_bare_text(nval, f"{bpath}.graph.nodes.{nidx}.{nkey}")

            elif isinstance(block, MarkdownNoteBlock):
                check_bi(block.title, f"{bpath}.title")
                check_bi(block.body, f"{bpath}.body")

        # 4b. Default-deny catch-all recursive string sweep across the entire PageDoc tree
        # so no visible or newly-added string field (e.g. id, subtype, day, topic_tag, edge/summary text)
        # can bypass bare-price scanning unless explicitly marked as a rendered assumption entry outside graph dicts.
        def _walk_catchall(obj: Any, path: str, *, in_graph: bool = False, skip_price: bool = False) -> None:
            # Price exemptions never exempt malformed or unresolved inline references.
            if isinstance(obj, dict):
                exempt = skip_price or (not in_graph and _is_rendered_assumption(obj))
                is_graph_block = obj.get("type") == "evidence_graph"
                for k, v in obj.items():
                    child_path = f"{path}.{k}" if path else str(k)
                    _walk_catchall(v, child_path, in_graph=in_graph or (is_graph_block and k == "graph"),
                                   skip_price=exempt or k in _STRUCTURAL_SKIP_KEYS)
            elif isinstance(obj, list):
                for i, item in enumerate(obj):
                    _walk_catchall(item, f"{path}.{i}", in_graph=in_graph, skip_price=skip_price)
            elif isinstance(obj, str) and obj:
                refs = extract_inline_fare_refs(obj)
                for fid in refs:
                    check_fare_id(fid, f"{path}.inline_fare.{fid}")
                # Only prose slots expand tokens. Identifiers, attributes and graph KPIs are emitted literally.
                expandable = path in scanned_paths and (
                    not in_graph or path.endswith((".label", ".source", ".quote", ".consequence"))
                )
                literal = strip_verified_inline_refs(obj) if refs and expandable else obj
                if INLINE_FARE_LIKE_RE.search(normalize_fare_text(literal)):
                    refusals.append(GuardRefusal(
                        field_path=path,
                        code="invalid_inline_fare",
                        message="Malformed inline fare reference",
                        fix_hint="Use the exact :fare[fare_id] syntax with a verified fare_id in a prose field.",
                    ))
                if not skip_price and path not in scanned_paths:
                    check_bare_text(obj, path)

        _walk_catchall(doc.model_dump(mode="python"), "")

        if not refusals:
            return GuardResult(
                ok=True,
                refusals=[],
                privacy_findings=[],
                degraded=False,
                contains_assumption=contains_assumption,
                stale_evidence_ids=sorted(stale_ids),
            )

        # Repeated price failures can degrade to a ledger. Malformed references and ratios need correction.
        if consecutive_failures >= 2 and not any(
            r.code in {"invalid_inline_fare", "invalid_verified_ratio"} or ".inline_fare." in r.field_path
            for r in refusals
        ):
            return GuardResult(
                ok=True,
                refusals=refusals,
                privacy_findings=[],
                degraded=True,
                contains_assumption=False,
                stale_evidence_ids=sorted(stale_ids),
            )

        return GuardResult(
            ok=False,
            refusals=refusals,
            privacy_findings=[],
            degraded=False,
            contains_assumption=contains_assumption,
            stale_evidence_ids=sorted(stale_ids),
        )
