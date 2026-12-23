"""Zero-AI deterministic clipboard bridge for restricted clients (e.g. personal WeChat Mini Programs):
export trip context for external AI, safely parse pasted replies into pending review drafts,
strip HTML/scripts, and enforce TripWright privacy redlines."""
from __future__ import annotations

import html
import json
import re
import secrets
from dataclasses import dataclass
from datetime import date, datetime, timezone
from typing import Any, Literal

import yaml

from tripwright.platform.copy_bridge_store import (
    BridgeProposalItem,
    CopyBridgeStorePort,
    InMemoryCopyBridgeStore,
    ParsedBridgeImport,
    PendingImportRecord,
    ProposalKind as ProposalKind,
    ReviewedImportRecord,
)
from tripwright.site.privacy import PUBLIC_BLOCKS, Policy, PrivacyError, scan_text

REPLY_BEGIN_MARKER = "---TRIPWRIGHT-REPLY-BEGIN---"
REPLY_END_MARKER = "---TRIPWRIGHT-REPLY-END---"
MAX_IMPORT_CHARS = 50_000

_ENVELOPE_RE = re.compile(
    re.escape(REPLY_BEGIN_MARKER) + r"\s*(.*?)\s*" + re.escape(REPLY_END_MARKER),
    re.DOTALL,
)
_FENCE_RE = re.compile(r"^\s*```(?:json|yaml|yml)?\s*\n?(.*?)\n?\s*```\s*$", re.DOTALL | re.IGNORECASE)
_DANGEROUS_BLOCK_RE = re.compile(
    r"<\s*(script|style|iframe|object|embed|svg|math)\b[^>]*>.*?<\s*/\s*\1\s*>",
    re.DOTALL | re.IGNORECASE,
)
_UNCLOSED_DANGEROUS_RE = re.compile(
    r"<\s*(script|style|iframe|object|embed)\b[^>]*>.*$",
    re.DOTALL | re.IGNORECASE,
)
_HTML_TAG_RE = re.compile(r"</?[a-zA-Z][a-zA-Z0-9:-]*(?:\s+[^<>]*)?/?>")
_DANGEROUS_URI_RE = re.compile(r"(?:javascript|vbscript|data\s*:\s*text/html)\s*:", re.IGNORECASE)
_EVENT_HANDLER_RE = re.compile(r"\bon[a-z]{2,20}\s*=", re.IGNORECASE)

def default_bridge_policy() -> Policy:
    """Default privacy policy matching TripWright's public hard blocks (credentials, cards, IDs, booking refs)."""
    return Policy(blocks=PUBLIC_BLOCKS)


class BridgePrivacyBlockedError(PrivacyError):
    """Raised when clipboard export would leak privacy-blocked content; sensitive values are never echoed."""

    def __init__(self, findings: list[tuple[int, str]]):
        self.findings = list(findings)
        categories = ", ".join(dict.fromkeys(category for _, category in self.findings))
        super().__init__(
            f"Clipboard bundle blocked by privacy scan: {len(self.findings)} finding(s) ({categories}); values omitted"
        )


@dataclass(frozen=True)
class CopyBundle:
    trip_id: str
    lang: str
    prompt_text: str
    char_count: int
    reply_markers: tuple[str, str] = (REPLY_BEGIN_MARKER, REPLY_END_MARKER)
    privacy_checked: bool = True

    def to_dict(self) -> dict[str, Any]:
        return {
            "trip_id": self.trip_id,
            "lang": self.lang,
            "prompt_text": self.prompt_text,
            "char_count": self.char_count,
            "reply_markers": list(self.reply_markers),
            "privacy_checked": self.privacy_checked,
        }


def sanitize_text(text: str) -> tuple[str, bool]:
    """Deterministically remove executable HTML/script blocks, tags, event handlers, and dangerous URI schemes."""
    original = text
    cleaned = text
    for _ in range(64):
        prev = cleaned
        # Strip paired dangerous blocks until fixed point so deeply nested tags cannot re-assemble.
        for _ in range(64):
            next_cleaned = _DANGEROUS_BLOCK_RE.sub("", cleaned)
            if next_cleaned == cleaned:
                break
            cleaned = next_cleaned
        cleaned = _UNCLOSED_DANGEROUS_RE.sub("", cleaned)
        cleaned = _HTML_TAG_RE.sub("", cleaned)
        cleaned = _DANGEROUS_URI_RE.sub("", cleaned)
        cleaned = _EVENT_HANDLER_RE.sub("", cleaned)
        unescaped = html.unescape(cleaned)
        if unescaped != cleaned and (
            _DANGEROUS_BLOCK_RE.search(unescaped)
            or _UNCLOSED_DANGEROUS_RE.search(unescaped)
            or _HTML_TAG_RE.search(unescaped)
        ):
            cleaned = unescaped
            continue
        if cleaned == prev:
            break
    # Strip any residual malformed partial tag fragments such as repeated '<scr' prefixes.
    cleaned = re.sub(r"<\s*/?\s*scr(?:ipt)?\b[^>\n]*", "", cleaned, flags=re.IGNORECASE)
    cleaned = re.sub(r"\n{3,}", "\n\n", cleaned).strip()
    return cleaned, (cleaned != original.strip())


def _sanitize_value(value: Any) -> tuple[Any, bool]:
    if isinstance(value, str):
        return sanitize_text(value)
    if isinstance(value, (datetime, date)):
        return value.isoformat(), False
    if isinstance(value, list):
        changed = False
        out = []
        for item in value:
            clean_item, item_changed = _sanitize_value(item)
            out.append(clean_item)
            changed = changed or item_changed
        return out, changed
    if isinstance(value, dict):
        changed = False
        out_dict: dict[str, Any] = {}
        for k, v in value.items():
            clean_k, k_changed = sanitize_text(str(k))
            clean_v, v_changed = _sanitize_value(v)
            out_dict[clean_k] = clean_v
            changed = changed or k_changed or v_changed
        return out_dict, changed
    return value, False


def _format_list(items: Any, *, max_items: int = 12) -> list[str]:
    if not isinstance(items, list):
        return []
    rendered: list[str] = []
    for raw in items[:max_items]:
        if isinstance(raw, str) and raw.strip():
            rendered.append(raw.strip())
        elif isinstance(raw, dict):
            label = raw.get("title") or raw.get("text") or raw.get("summary") or raw.get("name") or ""
            date = raw.get("date") or raw.get("day") or ""
            extra = raw.get("note") or raw.get("highlights") or ""
            if isinstance(extra, list):
                extra = " / ".join(str(x) for x in extra[:4] if x)
            pieces = [str(p).strip() for p in (date, label, extra) if str(p).strip()]
            if pieces:
                rendered.append(" · ".join(pieces))
    return rendered


def export_prompt_bundle(
    trip_summary: dict[str, Any],
    *,
    user_question: str = "",
    lang: str = "zh",
    policy: Policy | None = None,
) -> CopyBundle:
    """Deterministically pack trip context into a compact external-AI prompt and run TripWright privacy scan."""
    if not isinstance(trip_summary, dict):
        raise ValueError("trip_summary must be a dict")

    use_lang = "en" if str(lang or "zh").lower().startswith("en") else "zh"
    trip_id = str(trip_summary.get("trip_id") or trip_summary.get("id") or "trip-draft").strip()
    title = str(trip_summary.get("title") or trip_id).strip()
    start = str(trip_summary.get("start") or "").strip()
    end = str(trip_summary.get("end") or "").strip()
    dates = str(trip_summary.get("dates") or (f"{start} ~ {end}" if start and end else start or end)).strip()
    areas_raw = trip_summary.get("areas") or trip_summary.get("destinations") or []
    areas = ", ".join(str(a).strip() for a in areas_raw if str(a).strip()) if isinstance(areas_raw, list) else str(areas_raw).strip()
    travelers = trip_summary.get("travelers") or trip_summary.get("party") or ""
    constraints = _format_list(trip_summary.get("constraints") or trip_summary.get("requirements") or [],
                               max_items=15 if trip_summary.get("preview") else 12)
    days = _format_list(trip_summary.get("days") or [])
    open_items = _format_list(trip_summary.get("open_questions") or trip_summary.get("unverified") or [])
    question = user_question.strip()

    reply_template = json.dumps(
        {
            "trip_id": trip_id,
            "summary": "One-sentence takeaway" if use_lang == "en" else "一句话结论",
            "requirements": ["New preference or constraint"] if use_lang == "en" else ["新增偏好或硬约束"],
            "todos": ["Fact to verify on official site"] if use_lang == "en" else ["需要去官网核验的事项"],
            "places": [{"name": "Candidate spot", "note": "Why it fits"}] if use_lang == "en" else [{"name": "候选地点", "note": "推荐理由"}],
            "schedule_suggestions": [{"day": start or "YYYY-MM-DD", "change": "Suggested adjustment"}]
            if use_lang == "en"
            else [{"day": start or "YYYY-MM-DD", "change": "建议调整内容"}],
        },
        ensure_ascii=False,
        indent=2,
    )

    lines: list[str] = []
    if use_lang == "zh":
        lines.append(f"【TripWright 行程上下文｜{title}】")
        lines.append(f"- 行程 ID：{trip_id}")
        if dates:
            lines.append(f"- 日期：{dates}")
        if areas:
            lines.append(f"- 区域：{areas}")
        if travelers:
            lines.append(f"- 同行概况：{travelers}")
        if constraints:
            lines.append("\n【已确认约束与偏好】")
            lines.extend(f"- {item}" for item in constraints)
        if days:
            lines.append("\n【当前日程摘要】")
            lines.extend(f"- {item}" for item in days)
        if open_items:
            lines.append("\n【待核实事项】")
            lines.extend(f"- {item}" for item in open_items)
        if question:
            lines.append(f"\n【我这次想问的问题】\n{question}")
        lines.append(
            "\n【回复格式提示（可选）】\n"
            "请先用自然语言回答我的问题。若方便回填到 TripWright 待审草稿，请在回答末尾附上下列标记块（不要包含证件号、银行卡或订单确认码）：\n"
            f"{REPLY_BEGIN_MARKER}\n"
            f"```json\n{reply_template}\n```\n"
            f"{REPLY_END_MARKER}"
        )
    else:
        lines.append(f"[TripWright Trip Context | {title}]")
        lines.append(f"- Trip ID: {trip_id}")
        if dates:
            lines.append(f"- Dates: {dates}")
        if areas:
            lines.append(f"- Areas: {areas}")
        if travelers:
            lines.append(f"- Party: {travelers}")
        if constraints:
            lines.append("\n[Confirmed Constraints & Preferences]")
            lines.extend(f"- {item}" for item in constraints)
        if days:
            lines.append("\n[Current Day Summary]")
            lines.extend(f"- {item}" for item in days)
        if open_items:
            lines.append("\n[Open Verification Items]")
            lines.extend(f"- {item}" for item in open_items)
        if question:
            lines.append(f"\n[My Question]\n{question}")
        lines.append(
            "\n[Optional Reply Format]\n"
            "Please answer naturally first. To let me import suggestions into TripWright's review queue, "
            "optionally append the block below (never include IDs, payment cards, or booking confirmation codes):\n"
            f"{REPLY_BEGIN_MARKER}\n"
            f"```json\n{reply_template}\n```\n"
            f"{REPLY_END_MARKER}"
        )

    prompt_text = "\n".join(lines).strip()
    active_policy = policy or default_bridge_policy()
    findings = scan_text(prompt_text, active_policy)
    if findings:
        raise BridgePrivacyBlockedError(findings)

    return CopyBundle(
        trip_id=trip_id,
        lang=use_lang,
        prompt_text=prompt_text,
        char_count=len(prompt_text),
        privacy_checked=True,
    )


def _extract_structured_items(payload: dict[str, Any]) -> list[BridgeProposalItem]:
    items: list[BridgeProposalItem] = []

    def _as_list(keys: tuple[str, ...]) -> list[Any]:
        collected: list[Any] = []
        for key in keys:
            val = payload.get(key)
            if isinstance(val, list):
                collected.extend(val)
            elif isinstance(val, str) and val.strip():
                collected.append(val)
        return collected

    for raw in _as_list(("requirements", "new_requirements", "constraints")):
        if isinstance(raw, str) and raw.strip():
            items.append(BridgeProposalItem(kind="requirement", summary=raw.strip()))
        elif isinstance(raw, dict):
            summary = str(raw.get("summary") or raw.get("text") or raw.get("rule") or "").strip()
            if summary:
                items.append(BridgeProposalItem(kind="requirement", summary=summary, details=raw))

    for raw in _as_list(("todos", "verification_todos", "checks", "open_questions")):
        if isinstance(raw, str) and raw.strip():
            items.append(BridgeProposalItem(kind="verification_todo", summary=raw.strip()))
        elif isinstance(raw, dict):
            summary = str(raw.get("summary") or raw.get("text") or raw.get("item") or raw.get("question") or "").strip()
            if summary:
                items.append(BridgeProposalItem(kind="verification_todo", summary=summary, details=raw))

    for raw in _as_list(("places", "candidate_places", "candidates")):
        if isinstance(raw, str) and raw.strip():
            items.append(BridgeProposalItem(kind="candidate_place", summary=raw.strip()))
        elif isinstance(raw, dict):
            name = str(raw.get("name") or raw.get("title") or raw.get("place") or "").strip()
            note = str(raw.get("note") or raw.get("reason") or "").strip()
            summary = f"{name}: {note}" if name and note else (name or note)
            if summary:
                items.append(BridgeProposalItem(kind="candidate_place", summary=summary, details=raw))

    for raw in _as_list(("schedule_suggestions", "itinerary_changes", "changes", "suggestions")):
        if isinstance(raw, str) and raw.strip():
            items.append(BridgeProposalItem(kind="schedule_suggestion", summary=raw.strip()))
        elif isinstance(raw, dict):
            day = str(raw.get("day") or raw.get("date") or "").strip() or None
            summary = str(raw.get("change") or raw.get("summary") or raw.get("text") or raw.get("suggestion") or "").strip()
            if summary:
                items.append(BridgeProposalItem(kind="schedule_suggestion", summary=summary, day=day, details=raw))

    if not items:
        fallback_note = str(payload.get("summary") or payload.get("note") or "").strip()
        if fallback_note:
            items.append(BridgeProposalItem(kind="raw_note_requirement", summary=fallback_note, details=payload))
    return items


def _parse_envelope_body(body: str) -> tuple[dict[str, Any] | None, Literal["structured_json", "structured_yaml"] | None]:
    inner = body.strip()
    fenced = _FENCE_RE.match(inner)
    if fenced:
        inner = fenced.group(1).strip()
    if not inner:
        return None, None
    try:
        parsed_json = json.loads(inner)
        if isinstance(parsed_json, dict):
            return parsed_json, "structured_json"
    except json.JSONDecodeError:
        pass
    try:
        parsed_yaml = yaml.safe_load(inner)
        if isinstance(parsed_yaml, dict):
            return parsed_yaml, "structured_yaml"
    except yaml.YAMLError:
        pass
    return None, None


def parse_pasted_reply(
    raw_text: str,
    *,
    expected_trip_id: str | None = None,
    policy: Policy | None = None,
    block_on_privacy: bool = True,
) -> ParsedBridgeImport:
    """Deterministically parse pasted external AI output into pending review records (0 model calls).

    Always sanitizes HTML/scripts, enforces privacy scanning, never crashes on arbitrary text,
    and never auto-applies changes onto locked itineraries.
    """
    warnings: list[str] = []
    text = raw_text if isinstance(raw_text, str) else str(raw_text or "")
    text = text.replace("\r\n", "\n").replace("\r", "\n")
    if len(text) > MAX_IMPORT_CHARS:
        text = text[:MAX_IMPORT_CHARS]
        warnings.append("input_truncated")

    active_policy = policy or default_bridge_policy()
    raw_findings = scan_text(text, active_policy)
    sanitized_full, full_changed = sanitize_text(text)
    if full_changed:
        warnings.append("html_sanitized")
    sanitized_findings = scan_text(sanitized_full, active_policy)
    combined_findings = list(dict.fromkeys([*raw_findings, *sanitized_findings]))

    if combined_findings and block_on_privacy:
        return ParsedBridgeImport(
            trip_id=expected_trip_id,
            mode="raw_note_fallback",
            status="blocked_privacy",
            items=[],
            summary="Import blocked by privacy scan; sensitive values omitted",
            sanitized_text="",
            warnings=[*warnings, "privacy_blocked"],
            privacy_findings=combined_findings,
            auto_applied=False,
        )

    if not sanitized_full:
        return ParsedBridgeImport(
            trip_id=expected_trip_id,
            mode="raw_note_fallback",
            status="pending_review",
            items=[],
            summary="",
            sanitized_text="",
            warnings=[*warnings, "empty_reply"],
            privacy_findings=combined_findings,
            auto_applied=False,
        )

    match = _ENVELOPE_RE.search(text)
    if match:
        parsed_payload, parsed_mode = _parse_envelope_body(match.group(1))
        if parsed_payload is not None and parsed_mode is not None:
            # Re-scan decoded JSON/YAML values to defeat unicode-escaped credentials or card numbers.
            decoded_blob = json.dumps(parsed_payload, ensure_ascii=False, default=str)
            decoded_findings = scan_text(decoded_blob, active_policy)
            all_findings = list(dict.fromkeys([*combined_findings, *decoded_findings]))
            if all_findings and block_on_privacy:
                return ParsedBridgeImport(
                    trip_id=expected_trip_id,
                    mode=parsed_mode,
                    status="blocked_privacy",
                    items=[],
                    summary="Import blocked by privacy scan; sensitive values omitted",
                    sanitized_text="",
                    warnings=[*warnings, "privacy_blocked"],
                    privacy_findings=all_findings,
                    auto_applied=False,
                )

            cleaned_payload, payload_changed = _sanitize_value(parsed_payload)
            if payload_changed and "html_sanitized" not in warnings:
                warnings.append("html_sanitized")

            payload_trip_id = str(cleaned_payload.get("trip_id") or "").strip() or None
            resolved_trip_id = expected_trip_id or payload_trip_id
            if expected_trip_id and payload_trip_id and payload_trip_id != expected_trip_id:
                warnings.append("trip_id_mismatch")

            items = _extract_structured_items(cleaned_payload)
            summary = str(cleaned_payload.get("summary") or "").strip()
            if not summary and items:
                summary = items[0].summary
            return ParsedBridgeImport(
                trip_id=resolved_trip_id,
                mode=parsed_mode,
                status="pending_review",
                items=items,
                summary=summary,
                sanitized_text=sanitized_full,
                warnings=warnings,
                privacy_findings=all_findings,
                auto_applied=False,
            )
        warnings.append("envelope_parse_fallback")

    first_line = next((line.strip() for line in sanitized_full.splitlines() if line.strip()), "")
    short_summary = first_line[:140] + ("..." if len(first_line) > 140 else "")
    fallback_item = BridgeProposalItem(
        kind="raw_note_requirement",
        summary=short_summary,
        details={"raw_text": sanitized_full},
    )
    return ParsedBridgeImport(
        trip_id=expected_trip_id,
        mode="raw_note_fallback",
        status="pending_review",
        items=[fallback_item],
        summary=short_summary,
        sanitized_text=sanitized_full,
        warnings=warnings,
        privacy_findings=combined_findings,
        auto_applied=False,
    )


class CopyBridge:
    """Stateful facade combining deterministic clipboard export/import with a per-user pending review queue."""

    def __init__(self, *, policy: Policy | None = None, store: CopyBridgeStorePort | None = None) -> None:
        self.policy = policy or default_bridge_policy()
        self._store = store if store is not None else InMemoryCopyBridgeStore()

    def export_prompt_bundle(
        self,
        trip_summary: dict[str, Any],
        *,
        user_question: str = "",
        lang: str = "zh",
    ) -> CopyBundle:
        return export_prompt_bundle(trip_summary, user_question=user_question, lang=lang, policy=self.policy)

    def parse_pasted_reply(
        self,
        raw_text: str,
        *,
        expected_trip_id: str | None = None,
        block_on_privacy: bool = True,
    ) -> ParsedBridgeImport:
        return parse_pasted_reply(
            raw_text,
            expected_trip_id=expected_trip_id,
            policy=self.policy,
            block_on_privacy=block_on_privacy,
        )

    def record_import(self, user_id: str, trip_id: str, raw_text: str) -> tuple[ParsedBridgeImport, PendingImportRecord | None]:
        """Parse pasted reply and enqueue into the user's pending review queue if privacy-clean."""
        parsed = self.parse_pasted_reply(raw_text, expected_trip_id=trip_id, block_on_privacy=True)
        if parsed.status == "blocked_privacy":
            return parsed, None
        record = PendingImportRecord(
            import_id=f"imp_{secrets.token_hex(6)}",
            user_id=user_id,
            trip_id=trip_id,
            created_at=datetime.now(timezone.utc).isoformat(),
            parsed=parsed,
        )
        self._store.record_import(record)
        return parsed, record

    def list_pending(self, user_id: str, trip_id: str | None = None) -> list[PendingImportRecord]:
        return self._store.list_pending(user_id, trip_id)

    def count_pending(self) -> int:
        return self._store.count_pending()

    def review_pending(
        self,
        user_id: str,
        trip_id: str,
        import_id: str,
        decision: Literal["approve", "reject"],
    ) -> dict[str, Any] | None:
        """Explicitly approve or reject a queued bridge import (never auto-applied)."""
        reviewed = self._store.review_pending(user_id, trip_id, import_id, decision)
        if reviewed is None:
            return None
        return {
            "import_id": reviewed.import_id,
            "trip_id": reviewed.trip_id,
            "decision": reviewed.decision,
            "status": reviewed.status,
            "reviewed_at": reviewed.reviewed_at,
            "items": [item.to_dict() for item in reviewed.parsed.items],
        }

    def list_history(
        self, user_id: str, trip_id: str | None = None, *, status: Literal["approved", "rejected"] | None = None,
    ) -> list[ReviewedImportRecord]:
        return self._store.list_history(user_id, trip_id, status=status)

    def pending(self, user_id: str, trip_id: str, import_id: str) -> PendingImportRecord | None:
        return next((record for record in self.list_pending(user_id, trip_id) if record.import_id == import_id), None)

    def rename_trip(self, user_id: str, trip_id: str, new_trip_id: str) -> int:
        return self._store.rename_trip(user_id, trip_id, new_trip_id)

    def erase(self, user_id: str, trip_id: str | None = None, **limits: str) -> None:
        self._store.erase(user_id, trip_id, **limits)

    def reassign_owner(self, from_user_id: str, to_user_id: str) -> int:
        """Move both pending and reviewed imports and report their combined count."""
        return self._store.reassign_owner(from_user_id, to_user_id)
