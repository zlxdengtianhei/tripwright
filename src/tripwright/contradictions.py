"""Deterministic contradiction detection for direct opposite facts and compact contradiction notices.

Covers two cases strictly without free-text guessing (D-74 / D-107):
1. Same-message undeclared overlapping items (wired via `possible_contradiction_with` in `ledger.py`).
2. Cross-message direct opposite-polarity facts/items identified solely by structured signals:
   - same explicit object: exact normalized `key` or overlapping host-supplied `names` (never `scope.place` alone),
   - opposite structured `value`: boolean flip (`True` vs `False`) or exact whole-string closed-set enum pair
     in `OPPOSITE_VALUE_PAIRS` (outer `ledger.py` already enforces distinct messages, undeclared relation,
     overlapping people, and overlapping scopes).

Explicit D-74 / D-107 trade-off:
Prose-only records without a structured `value` are intentionally left untouched by the server rather than
guessed with free-text regexes, avoiding false-positive follow-up questions on undecided clauses, idioms, or
different dates mentioned in prose (R-24). When cross-message opposite detection is desired, the host fills
structured `value` + `names`/`key`, or declares `same_object_as` / `exclusive_with` explicitly.

Also formats compact per-notice entries and one shared outer resolution note so large contradiction
lists stay small in `turn` responses.
"""
from __future__ import annotations

from typing import Any

# System settings that control service behavior rather than trip facts/passes.
SYSTEM_SETTING_KEYS = frozenset({"must_go", "save_mode", "ask_languages", "app:timetable", "share_page"})
SYSTEM_SETTING_PREFIXES = ("source:", "stability:")

# Closed set of whole-string opposite structured enum values (matched after strip + casefold, never substring regex).
OPPOSITE_VALUE_PAIRS: frozenset[frozenset[str]] = frozenset({
    frozenset({"open", "closed"}),
    frozenset({"available", "unavailable"}),
    frozenset({"eligible", "ineligible"}),
    frozenset({"valid", "expired"}),
    frozenset({"held", "missing"}),
    frozenset({"yes", "no"}),
    frozenset({"going", "not_going"}),
    frozenset({"active", "inactive"}),
    frozenset({"true", "false"}),
})

# Shared once-per-response resolution guidance (avoids repeating ~175 chars on every notice).
CONTRADICTIONS_NOTE = {
    "zh": (
        "possible_contradictions 不阻塞提交，默认两条先保留；拿不准就问用户。"
        "同消息两条用 changes.relate（exclusive_with / compatible_with）定关系；"
        "跨消息正反冲突按新旧核实后用 same_object_as / exclusive_with 或 changes.withdraw 收口。"
    ),
    "en": (
        "possible_contradictions are non-blocking (default: keep both active until clarified). "
        "For two items from one message, declare changes.relate (exclusive_with / compatible_with); "
        "for cross-message opposite facts, clarify and supersede with same_object_as / exclusive_with or changes.withdraw."
    ),
}


def is_system_setting(record: dict) -> bool:
    """True for TripWright configuration settings (save_mode, share_page, etc.), False for facts/notes/rules."""
    if record.get("kind") != "setting":
        return False
    key = str(record.get("key") or "")
    return key in SYSTEM_SETTING_KEYS or any(key.startswith(prefix) for prefix in SYSTEM_SETTING_PREFIXES)


def _normalized_names(record: dict) -> set[str]:
    raw = record.get("names")
    if not isinstance(raw, (list, tuple, set)):
        return set()
    return {str(n).strip().casefold() for n in raw if n is not None and str(n).strip()}


def _same_explicit_object(first: dict, second: dict) -> bool:
    """True only when two records share an exact non-empty normalized `key` or overlapping explicit `names`.
    Never treats `scope.place` alone as object identity."""
    k1 = str(first.get("key") or "").strip().casefold()
    k2 = str(second.get("key") or "").strip().casefold()
    if k1 and k1 == k2:
        return True
    n1 = _normalized_names(first)
    n2 = _normalized_names(second)
    return bool(n1 and n2 and (n1 & n2))


def _opposite_structured_values(first: dict, second: dict) -> bool:
    """True only for structured boolean flips or whole-string closed-set opposite enum pairs.
    Never reads `text` or `quote`."""
    v1, v2 = first.get("value"), second.get("value")
    if isinstance(v1, bool) and isinstance(v2, bool):
        return v1 != v2
    if isinstance(v1, str) and isinstance(v2, str):
        s1 = v1.strip().casefold()
        s2 = v2.strip().casefold()
        return s1 != s2 and frozenset({s1, s2}) in OPPOSITE_VALUE_PAIRS
    return False


def is_direct_opposite(first: dict, second: dict) -> bool:
    """True when two non-system records share an explicit structured object (`key` or `names`)
    and carry directly opposite structured values (bool flip or `OPPOSITE_VALUE_PAIRS`)."""
    if is_system_setting(first) or is_system_setting(second):
        return False
    return _same_explicit_object(first, second) and _opposite_structured_values(first, second)


def compact_scope(scope: dict | None) -> dict[str, Any]:
    """Drop default null / '*' fields from a scope dict to keep notices compact."""
    if not isinstance(scope, dict):
        return {}
    return {
        k: v
        for k, v in scope.items()
        if v is not None and not (k in ("place", "channel") and v == "*")
    }


def build_notice(first: dict, second: dict, *, direct_opposite: bool = False) -> dict[str, Any]:
    """Build a compact non-blocking contradiction notice preserving IDs, quotes, and source events.

    Shared resolution boilerplate is lifted out into `CONTRADICTIONS_NOTE` once per response.
    """
    q1 = first.get("quote") or first.get("text") or ""
    q2 = second.get("quote") or second.get("text") or ""
    e1 = (first.get("source") or {}).get("event")
    e2 = (second.get("source") or {}).get("event")
    readings = (
        ["Newer statement supersedes older", "Clarify with user which holds"]
        if direct_opposite
        else ["Both hold together", "Only one is meant"]
    )
    notice: dict[str, Any] = dict(
        kind="possible_contradiction",
        item_ids=[first["id"], second["id"]],
        quotes=[q1, q2],
        sources=[e1, e2],
        readings=readings,
        default="Keep both active",
        blocking=False,
        subject=sorted(set(first.get("subject") or ["*"]) | set(second.get("subject") or ["*"])),
        scope=compact_scope(first.get("scope")),
    )
    if direct_opposite:
        notice["basis"] = "direct_opposite_facts"
    return notice


def compact_turn_notice(notice: dict[str, Any]) -> dict[str, Any]:
    """Strip per-entry boilerplate already stated once in `possible_contradictions_note` for `turn` responses,
    keeping IDs, quotes, source events, people, non-default scope, and basis."""
    out: dict[str, Any] = {
        "item_ids": notice["item_ids"],
        "quotes": notice["quotes"],
    }
    if notice.get("sources"):
        out["sources"] = notice["sources"]
    if notice.get("subject") and notice["subject"] != ["*"]:
        out["subject"] = notice["subject"]
    if notice.get("scope"):
        out["scope"] = notice["scope"]
    if notice.get("basis"):
        out["basis"] = notice["basis"]
    return out
