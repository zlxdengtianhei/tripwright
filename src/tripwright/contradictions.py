"""Deterministic contradiction detection for direct opposite facts and compact contradiction notices.

Covers two cases without free-text guessing (D-74):
1. Same-message undeclared overlapping items (wired via `possible_contradiction_with` in `ledger.py`).
2. Cross-message direct opposite-polarity facts/items on the same concrete entity/topic (e.g. earlier
   "cannot get Pass X" vs later "already have Pass X", or "lift closed" vs "lift open" on overlapping
   scopes and people) when the host did not link them with `same_object_as` / `exclusive_with`.

Also formats compact per-notice entries and one shared outer resolution note so large contradiction
lists stay small in `turn` responses.
"""
from __future__ import annotations

import re
from typing import Any

# System settings that control service behavior rather than trip facts/passes.
SYSTEM_SETTING_KEYS = frozenset({"must_go", "save_mode", "ask_languages", "app:timetable", "share_page"})
SYSTEM_SETTING_PREFIXES = ("source:", "stability:")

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

# Idiomatic phrases containing negation characters that do NOT express factual absence/closure.
_IDIOM_RE = re.compile(
    r"没有问题|没问题|没关系|不用担心|不用谢|不客气|不一定|不知道|不清楚|"
    r"还没核|没核|未核|待核|"
    r"\b(?:no\s+problem|no\s+worries|not\s+sure|not\s+checked|unchecked|unverified)\b",
    re.IGNORECASE,
)

# Date/time boilerplate removed before entity extraction (scope carries dates).
_DATETIME_RE = re.compile(
    r"\b\d{4}-\d{2}-\d{2}(?:[T ]\d{2}:\d{2}(?::\d{2})?(?:Z|[+-]\d{2}:\d{2})?)?\b|"
    r"\b\d{1,2}:\d{2}\b|\d{1,2}\s*月\s*\d{1,2}\s*[日号]|\b\d{1,2}/\d{1,2}\b"
)

# Category -> (negative_cues_regex, positive_cues_regex). Longest phrases first.
_POLARITY_PATTERNS: tuple[tuple[str, re.Pattern[str], re.Pattern[str]], ...] = (
    (
        "possession",
        re.compile(
            r"拿不到|办不了|办不到|买不到|领不到|用不了|不能用|不可用|"
            r"没拿到|没办到|没办下来|没买到|不再持有|未持有|还没有|没有|不具备|不符合|"
            r"已失效|失效了|失效|已过期|过期了|作废|无资格|无此|"
            r"\b(?:cannot\s+get|can't\s+get|unable\s+to\s+get|could\s+not\s+get|couldn't\s+get|"
            r"don't\s+have|do\s+not\s+have|doesn't\s+have|does\s+not\s+have|no\s+longer\s+have|"
            r"don't\s+hold|do\s+not\s+hold|not\s+eligible(?:\s+for)?|ineligible(?:\s+for)?|"
            r"cannot\s+use|can't\s+use|unavailable|expired|without)\b",
            re.IGNORECASE,
        ),
        re.compile(
            r"已经有了|已经有|已有|已经拿到|已拿到|拿到了|拿到|"
            r"已经办好|已办好|办好了|办下来了|已办到|已经买到|已买到|买到了|已购|"
            r"已经持有|持有|手头有|手上有|拥有|具备|符合|能用|可用|有效|"
            r"有(?![点些]|可能|没有|时候|时|人|趣|意思|空|关|助|待|必要|问题|车|班)|"
            r"\b(?:already\s+(?:have|has|got|hold|holds|obtained)|obtained|holding|"
            r"(?:have|has|got|hold|holds)(?!\s+(?:to|been|gone|seen|done|made|booked|checked|not|no)\b)|"
            r"eligible(?:\s+for)?|can\s+use|available|valid)\b",
            re.IGNORECASE,
        ),
    ),
    (
        "open_closed",
        re.compile(
            r"不开放|未开放|不开门|不开|不营业|未营业|关闭|关门|歇业|休馆|闭馆|"
            r"停运|停开|暂停运行|暂停营业|暂停开放|停驶|取消运营|"
            r"\b(?:not\s+open|not\s+operating|not\s+running|does\s+not\s+run|doesn't\s+run|"
            r"closed|shut|suspended|out\s+of\s+service|cancelled|canceled)\b",
            re.IGNORECASE,
        ),
        re.compile(
            r"正常开放|照常开放|开放|正常开门|开门|正常营业|照常营业|营业|"
            r"正常运行|照常运行|运行|正常开行|开行|通车|正常运营|运营|有车|"
            r"\b(?:opens?|operating|running|in\s+service|runs)\b",
            re.IGNORECASE,
        ),
    ),
    (
        "action",
        re.compile(
            r"不去了|不去|不带了|不带|不参加|不买了|放弃|"
            r"\b(?:not\s+going(?:\s+to)?|won't\s+go(?:\s+to)?|will\s+not\s+go(?:\s+to)?|"
            r"skip(?:ping)?|not\s+bringing)\b",
            re.IGNORECASE,
        ),
        re.compile(
            r"要去|准备去|打算去|会带|带着|参加|"
            r"\b(?:going\s+to|will\s+go(?:\s+to)?|bringing)\b",
            re.IGNORECASE,
        ),
    ),
)

_EN_STOP = frozenset({
    "the", "a", "an", "my", "our", "your", "his", "her", "their", "this", "that", "these", "those",
    "i", "we", "you", "they", "it", "is", "are", "was", "were", "be", "been", "will", "would",
    "can", "could", "should", "on", "in", "at", "for", "of", "to", "with", "from", "by", "as",
    "and", "or", "but", "now", "already", "still", "yet", "today", "tomorrow", "day", "trip",
    "get", "got", "use", "item", "fact", "rule", "status", "ok", "yes", "no", "not",
})

_ZH_FILLER_RE = re.compile(
    r"我们|你们|他们|她们|本人|自己|已经|现在|目前|今天|明天|后天|当天|该日|这天|那一天|那天|"
    r"这趟|行程|这次|以后|应该|可以|还是|但是|因为|所以|原来|后来|其实|发现|确认|听说|"
    r"那个|这个|这张|那张|一张|一个|一项|一条|这份|那份|该|其|的|了|着|过|吧|呢|啊|吗|哦|呀|"
    r"我|你|他|她|它|还|也|都|就|很|太|是|在|对|把|被|给|跟|和|与"
)

_PUNCT_RE = re.compile(r"[\s,，。！？!?、；;：:（）()\[\]【】「」『』“”\"'—–\-_/\\|·•]+")
_CODE_RE = re.compile(r"(?<![A-Za-z0-9])(?:[A-Za-z]{1,2}\d*|\d+[A-Za-z]?)(?![A-Za-z0-9])")
_LATIN_WORD_RE = re.compile(r"[A-Za-z0-9]+")
_CJK_RUN_RE = re.compile(r"[\u3400-\u9fff]+")

# Polarity words stripped from ledger keys when checking key-stem alignment.
_KEY_POLARITY_TOKENS = frozenset({
    "no", "not", "without", "missing", "unavailable", "unavail", "ineligible", "closed", "cant", "cannot",
    "has", "have", "held", "hold", "owned", "own", "got", "available", "avail", "eligible", "open", "valid",
    "status", "state", "check", "fact", "rule", "pref", "preference", "note", "card", "setting",
    "yes", "true", "false", "denied", "granted", "active", "inactive", "expired",
})

# Overly generic single words that alone are too broad to anchor a contradiction without a qualifier.
_GENERIC_ENTITIES = frozenset({
    "通票", "票", "卡", "资格", "证明", "时间", "日期", "地方", "景点", "活动", "方案", "安排", "计划", "行程",
    "pass", "card", "ticket", "tickets", "time", "date", "place", "plan", "trip", "option", "day",
})


def is_system_setting(record: dict) -> bool:
    """True for TripWright configuration settings (save_mode, share_page, etc.), False for facts/notes/rules."""
    if record.get("kind") != "setting":
        return False
    key = str(record.get("key") or "")
    return key in SYSTEM_SETTING_KEYS or any(key.startswith(prefix) for prefix in SYSTEM_SETTING_PREFIXES)


def _record_text(record: dict) -> str:
    quote = str(record.get("quote") or "").strip()
    text = str(record.get("text") or "").strip()
    if quote and text and quote != text:
        return f"{text} {quote}"
    return text or quote


def _clean_for_polarity(raw: str) -> str:
    cleaned = _IDIOM_RE.sub(" ", raw)
    cleaned = _DATETIME_RE.sub(" ", cleaned)
    return cleaned


def _extract_codes(raw: str) -> set[str]:
    """Extract distinguishing short codes/identifiers (e.g. X, Y, A, B, 590, R40) from entity text."""
    cleaned = _DATETIME_RE.sub(" ", raw)
    out: set[str] = set()
    for token in _CODE_RE.findall(cleaned):
        low = token.casefold()
        if low in _EN_STOP:
            continue
        # Single English letter ("a" excluded via _EN_STOP) or short alphanumeric code (e.g. X, Y, 590, B2)
        if len(low) == 1 or any(ch.isdigit() for ch in low):
            out.add(low)
    return out


def _entity_tokens(raw: str) -> tuple[str, set[str], set[str]]:
    """Return (compact_entity_string, semantic_tokens, distinguishing_codes)."""
    codes = _extract_codes(raw)
    stripped = _ZH_FILLER_RE.sub(" ", raw)
    latin_words = [w.casefold() for w in _LATIN_WORD_RE.findall(stripped) if w.casefold() not in _EN_STOP]
    cjk_runs = _CJK_RUN_RE.findall(stripped)
    tokens: set[str] = set()
    for word in latin_words:
        if len(word) >= 2 or word in codes:
            tokens.add(word)
    for run in cjk_runs:
        if len(run) >= 2:
            tokens.add(run)
            for idx in range(len(run) - 1):
                tokens.add(run[idx : idx + 2])
    compact = "".join(cjk_runs) + "".join(latin_words)
    return compact, tokens, codes


def _key_stem_tokens(key: str | None) -> set[str]:
    if not key:
        return set()
    parts = [p.casefold() for p in re.split(r"[:_\-./\s]+", str(key)) if p]
    return {p for p in parts if len(p) >= 2 and p not in _KEY_POLARITY_TOKENS and p not in _EN_STOP}


def _extract_polarity(record: dict) -> tuple[str, int, str, set[str], set[str]] | None:
    """Return (category, polarity (-1|+1), compact_entity, tokens, codes) or None when ambiguous/absent."""
    raw_text = _record_text(record)
    cleaned = _clean_for_polarity(raw_text)
    for category, neg_re, pos_re in _POLARITY_PATTERNS:
        neg_matches = list(neg_re.finditer(cleaned))
        after_neg = neg_re.sub(" ", cleaned) if neg_matches else cleaned
        pos_matches = list(pos_re.finditer(after_neg))
        if neg_matches and pos_matches:
            # Ambiguous dual polarity in a single clause: abstain (D-74) to keep false positives near zero.
            continue
        if neg_matches:
            compact, tokens, codes = _entity_tokens(after_neg)
            return category, -1, compact, tokens, codes
        if pos_matches:
            residual = pos_re.sub(" ", cleaned)
            compact, tokens, codes = _entity_tokens(residual)
            return category, 1, compact, tokens, codes
    return None


def _names_overlap(first: dict, second: dict) -> bool:
    n1 = {str(n).strip().casefold() for n in (first.get("names") or []) if str(n).strip()}
    n2 = {str(n).strip().casefold() for n in (second.get("names") or []) if str(n).strip()}
    return bool(n1 and n2 and (n1 & n2))


def _entities_match(
    first: dict,
    second: dict,
    ent1: str,
    tok1: set[str],
    codes1: set[str],
    ent2: str,
    tok2: set[str],
    codes2: set[str],
) -> bool:
    # Distinguishing codes (e.g. Pass X vs Pass Y, Bus 590 vs Bus 420) must never disagree.
    if codes1 and codes2 and codes1 != codes2:
        return False
    if bool(codes1) != bool(codes2):
        # One qualifies an item with a code ("通票 X") and the other is an unqualified generic ("通票").
        # Only match if they share an explicit place ID or explicit `names` match.
        p1 = str((first.get("scope") or {}).get("place") or "*")
        p2 = str((second.get("scope") or {}).get("place") or "*")
        if not ((p1 != "*" and p1 == p2) or _names_overlap(first, second)):
            return False

    # 1. Explicit shared non-wildcard place ID in scope
    p1 = str((first.get("scope") or {}).get("place") or "*")
    p2 = str((second.get("scope") or {}).get("place") or "*")
    if p1 != "*" and p1 == p2:
        return True

    # 2. Explicit shared `names` entry supplied by host
    if _names_overlap(first, second):
        return True

    # 3. Exact compact entity match (non-generic, at least 2 chars)
    if ent1 and ent2 and ent1 == ent2 and len(ent1) >= 2 and ent1 not in _GENERIC_ENTITIES:
        return True

    # 4. Containment on concrete non-generic entity phrases
    if ent1 and ent2 and ent1 not in _GENERIC_ENTITIES and ent2 not in _GENERIC_ENTITIES:
        shorter, longer = (ent1, ent2) if len(ent1) <= len(ent2) else (ent2, ent1)
        min_len = 2 if _CJK_RUN_RE.search(shorter) else 4
        if len(shorter) >= min_len and shorter in longer:
            return True

    # 5. High token overlap (excluding pure generic single tokens)
    t1 = tok1 - _GENERIC_ENTITIES
    t2 = tok2 - _GENERIC_ENTITIES
    if t1 and t2:
        shared = t1 & t2
        if shared:
            overlap_min = len(shared) / min(len(t1), len(t2))
            jaccard = len(shared) / len(t1 | t2)
            # Require either >=2 shared tokens/bigrams with solid overlap, or 1 exact multi-char non-generic word >=3 chars
            if (len(shared) >= 2 and overlap_min >= 0.6 and jaccard >= 0.4) or (
                len(shared) == 1 and overlap_min >= 0.75 and any(len(s) >= 3 for s in shared)
            ):
                return True

    # 6. Structured key-stem match (e.g. `nordic_pass_missing` vs `nordic_pass_held`)
    k1 = _key_stem_tokens(first.get("key")) - _GENERIC_ENTITIES
    k2 = _key_stem_tokens(second.get("key")) - _GENERIC_ENTITIES
    if k1 and k2 and (k1 == k2 or (len(k1 & k2) >= 2 and len(k1 & k2) / min(len(k1), len(k2)) >= 0.8)):
        return True

    return False


def is_direct_opposite(first: dict, second: dict) -> bool:
    """True when two active records from different messages make directly opposite factual claims
    about the same concrete entity/topic (D-74 conservative rules, low false positives)."""
    if is_system_setting(first) or is_system_setting(second):
        return False
    # Structured boolean value flip (e.g. value=False vs value=True) on same entity/key stem
    v1, v2 = first.get("value"), second.get("value")
    if isinstance(v1, bool) and isinstance(v2, bool) and v1 != v2:
        ent1, tok1, codes1 = _entity_tokens(_clean_for_polarity(_record_text(first)))
        ent2, tok2, codes2 = _entity_tokens(_clean_for_polarity(_record_text(second)))
        if _entities_match(first, second, ent1, tok1, codes1, ent2, tok2, codes2):
            return True
    p1 = _extract_polarity(first)
    p2 = _extract_polarity(second)
    if p1 is None or p2 is None:
        return False
    cat1, pol1, ent1, tok1, codes1 = p1
    cat2, pol2, ent2, tok2, codes2 = p2
    if cat1 != cat2 or pol1 * pol2 != -1:
        return False
    return _entities_match(first, second, ent1, tok1, codes1, ent2, tok2, codes2)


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
