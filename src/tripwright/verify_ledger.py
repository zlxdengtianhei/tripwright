"""R-30 server-side verification ledger helpers: priority tiers, closing-window sorting, lazy-schedule checks,
and deterministic `propose` auto-scan of unverified notes.

Keeps verification-todo policy in one deterministic module without touching `src/tripwright/guidance/`:
- `resolver="agent"` (official-site verifiable) and due `resolver="unreleased"` enter `turn.verify_todo` and
  trigger background `tripwright-researcher` dispatch, NEVER `turn.ask`.
- `resolver="user"` (only the user knows) enters `turn.ask` once and renders under "Needs your input".
- `resolver="unreleased"` stays silent until `recheck_on`, rendering under "We're checking" on the trip page.
"""
from __future__ import annotations

import re
from datetime import date, datetime, timedelta, timezone
from typing import Any

from tripwright import policy
from tripwright.storage import identifier
from tripwright.trip import aware

# Aligned with guidance_pack_v1.md §3.4 `[guards].unverified_scan_regex`.
UNVERIFIED_RE = re.compile(r"没核|未核|待核|\bunchecked\b|\bunverified\b", re.IGNORECASE)

_TIER1_RE = re.compile(
    r"通票|办卡|学生卡|青年卡|折扣卡|卡券|资格|在读证明|签证|审核|预约|预订|退改|免费退|"
    r"机票|火车票|夜车|卧铺|雪票|门票|票价|住宿|酒店|青旅|民宿|"
    r"\b(?:pass|card|visa|eligib|review|application|book|booking|reserv|ticket|fare|price|cancel|refund|hotel|flight|train|lodging)\b",
    re.IGNORECASE,
)
_TIER2_RE = re.compile(
    r"时刻表|班次|缆车|营业|开放|关门|节假日|接驳|巴士|公交|渡轮|末班|首班|交通|"
    r"\b(?:timetable|schedule|bus|shuttle|lift|gondola|cable|hours|opening|closing|holiday|ferry|transit)\b",
    re.IGNORECASE,
)
_TIER3_RE = re.compile(
    r"天气|雪况|装备|租雪具|雪板|徒步|路线|雨天|"
    r"\b(?:weather|snow|gear|rent|rental|ski|trail|hike|rain)\b",
    re.IGNORECASE,
)

_PRICE_NOTE_RE = re.compile(r"票价|门票|雪票|价格|收费|费用|\b(?:price|fare|ticket|fee|cost)\b", re.IGNORECASE)
_HOURS_NOTE_RE = re.compile(r"营业|开放|关门|闭馆|时间|几点|\b(?:hours|open|opening|closing)\b", re.IGNORECASE)
_ISO_DATE_RE = re.compile(r"\d{4}-\d{2}-\d{2}")


def parse_date_or_time(raw: str | None, *, end_of_day: bool = True) -> datetime | None:
    """Parse an ISO date (`YYYY-MM-DD`) or timezone-aware ISO datetime into a UTC-comparable aware datetime."""
    if not raw or not isinstance(raw, str):
        return None
    text = raw.strip()
    if not text:
        return None
    if len(text) == 10 and re.fullmatch(r"\d{4}-\d{2}-\d{2}", text):
        parsed = date.fromisoformat(text)
        if end_of_day:
            return datetime(parsed.year, parsed.month, parsed.day, 23, 59, 59, tzinfo=timezone.utc)
        return datetime(parsed.year, parsed.month, parsed.day, 0, 0, 0, tzinfo=timezone.utc)
    return aware(text)


def infer_priority_tier(question: str, consequence: str = "") -> int:
    """Infer priority tier 1..4 from check wording when host did not explicitly set `priority_tier`."""
    combined = f"{question or ''} {consequence or ''}"
    if _TIER1_RE.search(combined):
        return 1
    if _TIER2_RE.search(combined):
        return 2
    if _TIER3_RE.search(combined):
        return 3
    return 4


def _target_date(pending: dict, plan: dict | None) -> date | None:
    scope = pending.get("scope") or {}
    if scope.get("start"):
        try:
            return date.fromisoformat(str(scope["start"])[:10])
        except ValueError:
            pass
    if isinstance(plan, dict):
        if plan.get("start"):
            try:
                return date.fromisoformat(str(plan["start"])[:10])
            except ValueError:
                pass
        days = sorted(str(d.get("date")) for d in (plan.get("days") or []) if d.get("date"))
        if days:
            try:
                return date.fromisoformat(days[0][:10])
            except ValueError:
                pass
    return None


def lazy_schedule_warning(pending: dict, *, plan: dict | None, at: str, language: str = "zh") -> dict | None:
    """Detect lazy day-before-trip or post-deadline scheduling on `resolver="agent"` checks.

    Non-blocking: returns a readable warning dict for the receipt rather than rejecting the write.
    """
    if pending.get("resolver") != "agent":
        return None
    en = language == "en"
    dl_raw = pending.get("deadline")
    sched_raw = pending.get("recheck_on") or pending.get("due_at")
    if not sched_raw:
        return None
    try:
        sched_dt = parse_date_or_time(sched_raw, end_of_day=False)
        dl_dt = parse_date_or_time(dl_raw, end_of_day=True) if dl_raw else None
        now_dt = aware(at)
    except ValueError:
        return None
    if sched_dt is None:
        return None

    # 1. Scheduled strictly after the explicit closing deadline
    if dl_dt is not None and sched_dt > dl_dt:
        return dict(
            id=pending["id"],
            code="schedule_after_deadline",
            reason=(
                f"Scheduled check ({sched_raw}) is after closing deadline ({dl_raw})."
                if en else f"排核时间（{sched_raw}）晚于最早关窗截止日（{dl_raw}）。"
            ),
            fix=(
                f"Move verification ahead of {dl_raw} (earliest application/booking/cancellation closing window)."
                if en else f"请改按最早关窗日（{dl_raw}）之前核实，不要拖到截止之后。"
            ),
        )

    # 2. Tier-1 pass/card/eligibility/booking check lazily pushed to day-before-trip when trip is >2 days away
    tier = pending.get("priority_tier") or infer_priority_tier(pending.get("question", ""), pending.get("consequence", ""))
    target = _target_date(pending, plan)
    if tier == 1 and target is not None and (target - now_dt.date()).days > 2:
        sched_date = sched_dt.date()
        # Only warn if not anchored to an explicit earlier deadline
        explicit_same_dl = dl_dt is not None and dl_dt.date() == sched_date
        if not explicit_same_dl and (target - sched_date).days <= 1:
            return dict(
                id=pending["id"],
                code="lazy_day_before_schedule",
                reason=(
                    f"Ticket/card/eligibility check is scheduled on {sched_date.isoformat()} "
                    f"(day before {target.isoformat()}), which risks missing review or booking cutoffs."
                    if en else
                    f"票卡/资格/预约类待核项排在 {sched_date.isoformat()}（出行日 {target.isoformat()} 前一天），"
                    "可能错过办卡审核、预约或免费退改关窗。"
                ),
                fix=(
                    "Set deadline to the earliest closing window (review/booking/cancel cutoff) and verify now."
                    if en else
                    "请查明并按最早关窗日（办卡审核/预约/退改截止）写 deadline 并提前核，不要写“出发前一天再核”。"
                ),
            )
    return None


def build_verify_todos(store, owner: str, at: str, *, subject: list[str] | None = None,
                       scope: dict | None = None, limit: int | None = None) -> list[dict]:
    """Build the compact `turn.verify_todo` list for the host & background researcher (NEVER mixed into `turn.ask`).

    Includes:
    - open `resolver == "agent"` checks (whose `recheck_on`, if set, is <= `at`);
    - open `resolver == "unreleased"` checks whose `recheck_on` has arrived (`<= at`).
    Sorted by: (deadline <= at + 72h first, priority_tier 1..4 ASC, effective deadline ASC, id ASC).
    """
    from tripwright.ledger import Scope, overlaps, people_overlap

    now_dt = aware(at)
    subjects = subject or ["*"]
    req_scope = Scope.model_validate(scope or {})
    cap = policy.VERIFY_TODO_LIMIT if limit is None else limit
    urgent_cutoff = now_dt + policy.VERIFY_URGENT_WINDOW
    far_future = datetime.max.replace(tzinfo=timezone.utc)

    rows: list[tuple[tuple[bool, int, datetime, str], dict[str, Any]]] = []
    for check in store.all("pending_checks", owner):
        if check.get("status") != "open":
            continue
        resolver = check.get("resolver")
        if resolver not in ("agent", "unreleased"):
            continue
        if not people_overlap(check.get("subject") or ["*"], subjects):
            continue
        if not overlaps(Scope.model_validate(check.get("scope") or {}), req_scope):
            continue
        recheck_raw = check.get("recheck_on")
        if resolver == "unreleased":
            if not recheck_raw:
                continue
            recheck_dt = parse_date_or_time(recheck_raw, end_of_day=False)
            if recheck_dt is None or recheck_dt > now_dt:
                continue
        elif recheck_raw:
            recheck_dt = parse_date_or_time(recheck_raw, end_of_day=False)
            if recheck_dt is not None and recheck_dt > now_dt:
                continue

        eff_deadline = check.get("deadline") or check.get("due_at")
        eff_dt = parse_date_or_time(eff_deadline, end_of_day=True) if eff_deadline else None
        urgent_72h = bool(eff_dt is not None and eff_dt <= urgent_cutoff)
        tier = int(check.get("priority_tier") or infer_priority_tier(check.get("question", ""), check.get("consequence", "")))
        entry: dict[str, Any] = {
            "id": check["id"],
            "what": check.get("question") or "",
            "tier": tier,
            "resolver": resolver,
            "urgent_72h": urgent_72h,
        }
        if eff_deadline:
            entry["deadline"] = eff_deadline
        if recheck_raw:
            entry["recheck_on"] = recheck_raw
        if check.get("source_ref"):
            entry["ref"] = check["source_ref"]
        rows.append(((not urgent_72h, tier, eff_dt or far_future, check["id"]), entry))

    rows.sort(key=lambda item: item[0])
    return [entry for _, entry in rows[:cap]]


def verify_todo_guide(todos: list[dict], *, language: str = "zh") -> str | None:
    """Compact M3 guidance sentence for `after_first_part` when `verify_todo` is non-empty (0 chars when empty)."""
    if not todos:
        return None
    n = len(todos)
    if language == "en":
        return (
            f"verify_todo lists {n} item(s) sorted by closing deadline and tier (1-4): "
            "resolve in part 2 via official verification, one user question (if private), or official release date."
        )
    return (
        f"verify_todo 列出了 {n} 项待核（已按关窗截止与 1—4 级排好）："
        "第二段逐项收口为官网实核、仅用户知的问 1 次、或记明公布日。"
    )


def _evidence_active(rec: dict, at_dt: datetime) -> bool:
    if rec.get("stale") or rec.get("synthetic") or str(rec.get("source") or "").startswith("demo:"):
        return False
    if rec.get("kind") == "web" and not rec.get("counts_as_checked"):
        return False
    valid_until = rec.get("valid_until")
    if not valid_until:
        return False
    try:
        return aware(rec["fetched_at"]) <= at_dt < aware(valid_until)
    except (KeyError, ValueError):
        return False


def _place_has_hours_evidence(store, owner: str, place_id: str | None, *, at_dt: datetime) -> bool:
    if not place_id:
        return False
    for rec in store.where("evidence", owner, "kind", ["web"]):
        if rec.get("type") == "opening_hours" and rec.get("place_id") == place_id and _evidence_active(rec, at_dt):
            return True
    return False


def _block_or_place_verified(
    store,
    owner: str,
    *,
    note: str,
    place_id: str | None,
    block_evidence_ids: list[str] | None,
    at: str,
    at_dt: datetime,
) -> bool:
    """True when active `counts_as_checked` evidence already verifies the aspect mentioned in `note`."""
    from tripwright.evidence import place_has_price_evidence

    mentions_price = bool(_PRICE_NOTE_RE.search(note))
    mentions_hours = bool(_HOURS_NOTE_RE.search(note))
    has_price = place_has_price_evidence(store, owner, place_id, at=at) if place_id else False
    has_hours = _place_has_hours_evidence(store, owner, place_id, at_dt=at_dt) if place_id else False

    has_block_ev = False
    for eid in block_evidence_ids or ():
        try:
            rec = store.get("evidence", owner, eid)
        except ValueError:
            continue
        if _evidence_active(rec, at_dt):
            has_block_ev = True
            break

    if mentions_price and mentions_hours:
        return has_price and has_hours
    if mentions_price:
        return has_price
    if mentions_hours:
        return has_hours or has_block_ev
    return has_block_ev or (has_price and has_hours)


def _snippet(text: str, limit: int = 80) -> str:
    clean = " ".join(str(text).split())
    return clean if len(clean) <= limit else clean[: limit - 1] + "…"


def _valid_iso_date(raw: Any) -> str | None:
    text = str(raw or "").strip()[:10]
    if not _ISO_DATE_RE.fullmatch(text):
        return None
    try:
        date.fromisoformat(text)
    except ValueError:
        return None
    return text


def _trip_start_date(plan: dict) -> str | None:
    """Return 10-char ISO start date from `plan["start"]` or earliest `days[].date`, else None."""
    start = _valid_iso_date(plan.get("start"))
    if start:
        return start
    day_dates = sorted(
        d
        for day in (plan.get("days") or [])
        if isinstance(day, dict)
        for d in (_valid_iso_date(day.get("date")),)
        if d is not None
    )
    return day_dates[0] if day_dates else None


def scan_plan_unverified(
    store,
    owner: str,
    plan: dict | None,
    *,
    event_id: str,
    at: str,
    language: str = "zh",
    extra_existing_refs: set[str] | None = None,
) -> tuple[list[str], str | None]:
    """Scan plan notes (`days[].notes`, `days[].rain_plan`, `days[].plans[].note`, `blocks[].note`,
    `places[].notes`, `places[].price.note`) for unverified markers and auto-log missing checks idempotently.

    Writes directly to `pending_checks` without touching `journal` so `draft["snapshot"]` ledger digest stays fresh
    for `commit()`. Returns `(created_ids, verify_triage_text_or_None)`.
    """
    if not isinstance(plan, dict):
        return [], None

    at_dt = aware(at)
    existing_open = [c for c in store.all("pending_checks", owner) if c.get("status") == "open"]
    existing_refs = {c["source_ref"] for c in existing_open if c.get("source_ref")} | set(extra_existing_refs or ())
    existing_questions = {str(c.get("question") or "").strip().casefold() for c in existing_open}
    places_by_id = {p["id"]: p for p in (plan.get("places") or []) if isinstance(p, dict) and p.get("id")}
    trip_start = _trip_start_date(plan)

    # Candidate entries: (source_ref, label, text, day_date, place_id, subject, block_evidence_ids)
    candidates: list[tuple[str, str, str, str | None, str | None, list[str], list[str]]] = []
    for day in plan.get("days") or []:
        day_date = str(day.get("date") or "") or None
        if day.get("notes"):
            candidates.append((f"plan:day:{day_date}:notes", f"{day_date or 'day'} 备注", str(day["notes"]),
                               day_date, None, ["*"], []))
        if day.get("rain_plan"):
            candidates.append((f"plan:day:{day_date}:rain_plan", f"{day_date or 'day'} 雨天备选", str(day["rain_plan"]),
                               day_date, None, ["*"], []))
        for candidate_plan in day.get("plans") or []:
            pid = str(candidate_plan.get("id") or candidate_plan.get("name") or "plan")
            if candidate_plan.get("note"):
                candidates.append((f"plan:day:{day_date}:plan:{pid}:note", f"{day_date or 'day'} {pid}",
                                   str(candidate_plan["note"]), day_date, None, ["*"], []))
            for track in candidate_plan.get("tracks") or []:
                subj = list(track.get("subject") or ["*"])
                for block in track.get("blocks") or []:
                    if block.get("note"):
                        bid = str(block.get("id") or "block")
                        b_place = block.get("place")
                        b_title = str(block.get("text") or block.get("title") or (places_by_id.get(b_place) or {}).get("name") or bid)
                        candidates.append((f"plan:block:{bid}:note", b_title, str(block["note"]),
                                           day_date, b_place, subj, list(block.get("evidence_ids") or [])))
    for place in plan.get("places") or []:
        if not isinstance(place, dict) or not place.get("id"):
            continue
        pid = str(place["id"])
        pname = str(place.get("name") or place.get("name_local") or pid)
        if place.get("notes"):
            candidates.append((f"plan:place:{pid}:notes", pname, str(place["notes"]), None, pid, ["*"], []))
        price = place.get("price")
        if isinstance(price, dict) and price.get("note"):
            candidates.append((f"plan:place:{pid}:price_note", f"{pname} 票价", str(price["note"]), None, pid, ["*"], []))

    created_ids: list[str] = []
    for ref, label, text, day_date, place_id, subj, ev_ids in candidates:
        if not UNVERIFIED_RE.search(text):
            continue
        if ref in existing_refs:
            continue
        if _block_or_place_verified(store, owner, note=text, place_id=place_id,
                                    block_evidence_ids=ev_ids, at=at, at_dt=at_dt):
            continue
        question = f"{label}：{_snippet(text)}" if language != "en" else f"{label}: {_snippet(text)}"
        if question.strip().casefold() in existing_questions:
            continue
        check_id = identifier("P")
        scope = {
            "start": day_date,
            "end": day_date,
            "time_from": None,
            "time_to": None,
            "place": place_id or "*",
            "channel": "*",
        }
        effective_day = _valid_iso_date(day_date) or trip_start
        due_iso = f"{effective_day}T09:00:00+00:00" if effective_day else None
        record = {
            "id": check_id,
            "question": question,
            "due_at": due_iso,
            "responsible": "agent",
            "deadline": None,
            "recheck_on": None,
            "resolver": "agent",
            "priority_tier": infer_priority_tier(text),
            "source_ref": ref,
            "subject": subj or ["*"],
            "scope": scope,
            "source": {"event": event_id, "nature": "agent_inference", "basis": "agent_inference"},
            "status": "open",
            "result": None,
            "evidence_ids": [],
            "consequence": (
                "计划正文标了未核，出行或购票前须核实收口。"
                if language != "en" else
                "Marked unverified in plan text; resolve before relying on it."
            ),
            "alternative": (
                "官网核实补 web_evidence、仅用户知的问 1 次、或记明官方公布日。"
                if language != "en" else
                "Verify via web_evidence, ask user once if private, or record official release date."
            ),
            "names": [],
            "asks": [],
            "urgency": None,
            "cost_of_delay": False,
            "ask_after": None,
            "asked_count": 0,
            "asked_at": None,
            "default_choice": None,
            "topic": None,
            "facts": {},
            "asked_facts": None,
            "asked_due_at": None,
            "deadline_reminded": False,
        }
        store.put("pending_checks", owner, record, insert=True)
        existing_refs.add(ref)
        existing_questions.add(question.strip().casefold())
        created_ids.append(check_id)

    if not created_ids:
        return [], None
    shown = ",".join(created_ids[:2]) + (f"+{len(created_ids) - 2}" if len(created_ids) > 2 else "")
    if language == "en":
        triage = (
            f"Logged {len(created_ids)} unverified note(s) ({shown}): "
            "resolve via web_evidence, one user question, or recheck_on."
        )
    else:
        triage = (
            f"扫到 {len(created_ids)} 处未核已入待核账（{shown}）：发第二段前按三态收口"
            "（查官网补 web_evidence／仅用户知的问 1 次／未公布标 recheck_on），勿写出发前一天再核。"
        )
    return created_ids, triage
