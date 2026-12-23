"""What approving another AI's pasted reply does to the trip.

The reply was written for a person, so its lines become what a person could have said: requests, places they would like
to see, and things to check. A line about moving the itinerary is kept as a request for that day. It cannot be carried
out here, because it says what to change and not which plan results; the answer names those lines so the page can say so.
"""
from __future__ import annotations

from datetime import date, datetime, timedelta, timezone
from typing import Any
from zoneinfo import ZoneInfo

from tripwright.genui.bridge import handle_commit, handle_propose, handle_turn
from tripwright.platform.copy_bridge_store import BridgeProposalItem, PendingImportRecord
from tripwright.platform.typed_requests import recorded
from tripwright.service import Tripwright

KEY = "adopt"  # opens the idempotency key of a version made here

_WORDS = {
    "adopted": ("采用了另一个 AI 回复里的这几条：", "Adopted from another AI's reply:"),
    "consequence": ("没核实之前，靠它的安排可能不成立。", "Until it is checked, plans that rely on it may not hold."),
    "alternative": ("出发前到官网或打电话确认。", "Confirm on the official site or by phone before leaving."),
}


def _line(item: BridgeProposalItem) -> str:
    text = str(item.details.get("raw_text") or item.summary) if item.kind == "raw_note_requirement" else item.summary
    return " ".join(text.split())[:2000]


def _in_plan(day: str | None, plan: dict[str, Any]) -> str | None:
    return day if day in {str(entry.get("date")) for entry in plan.get("days") or []} else None


def _before_departure(plan: dict[str, Any]) -> str:
    zone = ZoneInfo(plan.get("timezone") or "UTC")
    soon = datetime.now(timezone.utc) + timedelta(days=1)
    if plan.get("start"):
        start = datetime.combine(date.fromisoformat(str(plan["start"])), datetime.min.time(), zone)
        return max(start - timedelta(days=1), soon.astimezone(zone)).isoformat(timespec="seconds")
    return soon.isoformat(timespec="seconds")


def adopted_requests(service: Tripwright, ledger: str) -> set[str]:
    """The messages through which approved replies came into this trip; a request names its message as its source."""
    return {version["source_event"] for version in service.store.all("versions", ledger)
            if str(version.get("idempotency_key") or "").startswith(f"{KEY}:")}


def adopt_reply(service: Tripwright, ledger: str, reply: PendingImportRecord, *, lang: str) -> dict[str, Any]:
    """Save the reply's lines as one new version. Approving the same reply again finds that version and adds nothing."""
    column = 0 if lang == "zh" else 1
    lines = [(item, _line(item)) for item in reply.parsed.items]
    lines = [(item, line) for item, line in lines if line]
    moves = [{"summary": line, "day": item.day} for item, line in lines if item.kind == "schedule_suggestion"]
    key = f"{KEY}:{reply.import_id}"
    done = next((version["number"] for version in service.store.all("versions", ledger) if version.get("idempotency_key") == key), None)
    if done is not None or not lines:
        return {"version": done, "saved": len(lines) if done else 0, "left_to_plan": moves}

    plan = service.versions.current(ledger)["plan"] or {}
    message = "\n".join([_WORDS["adopted"][column], *(f"- {f'{item.day} ' if item.day else ''}{line}" for item, line in lines)])
    turn = handle_turn(service, ledger, message, scenario="requirements")
    source = {"event": turn["receipt"]["event_id"], "basis": "user_explicit"}
    items: list[dict[str, Any]] = []
    checks = []
    for item, line in lines:
        if item.kind == "verification_todo":
            checks.append({
                "question": line, "due_at": _before_departure(plan), "responsible": "agent", "subject": ["*"], "source": source,
                "consequence": _WORDS["consequence"][column], "alternative": _WORDS["alternative"][column],
            })
            continue
        for entry in (recorded([line], turn, day=_in_plan(item.day, plan)) or {}).get("items", []):
            items.append({**entry, "kind": "goal", "strength": "optional"} if item.kind == "candidate_place" else entry)
    changes = {name: entries for name, entries in (("items", items), ("pending_checks", checks)) if entries}
    if not changes:
        return {"version": None, "saved": len(lines), "left_to_plan": moves}  # the turn recorded all of it as standing rules
    draft = handle_propose(service, ledger, ctx_id=turn["ctx_id"], base_version=turn["base_version"], changes=changes)
    if not draft.get("draft_id") or draft.get("refusals") or draft.get("not_recorded"):
        raise ValueError(f"The reply could not be saved: {draft.get('refusals') or draft.get('not_recorded') or draft.get('notice')}")
    version = handle_commit(service, ledger, draft["draft_id"], key, accept_unverified=True)
    return {"version": version["number"], "saved": len(lines), "left_to_plan": moves}
