"""Centralized defaults for user-adjustable two-stage and urgency settings (W-1 / W-2 / W-3).

Edit one value here so both runtime service rules (`consider.py`, `ledger.py`, `service.py`) and
assembled host/subagent guides (`python -m tripwright.agents build`) update together.
"""
from __future__ import annotations

from datetime import timedelta

# --- W-1 (recommended branch A): background researcher time budgets ---------------------------------
TIER1_BG_RANGE_ZH = "90—120 秒"
TIER1_BG_RANGE_EN = "90–120 seconds"
TIER2_BG_RANGE_ZH = "3—5 分钟"
TIER2_BG_RANGE_EN = "3–5 minutes"
TIER2_BG_HARD_STOP_SECONDS = 300

# --- W-2 (revised 2026-12-17: cost-of-delay asks immediately; re-ask on fact change or <48 h) -------
COST_OF_DELAY_DEFER = timedelta(hours=0)        # no deferral: ask_after defaults to now
DEADLINE_REASK_WINDOW = timedelta(hours=48)     # re-ask once inside 48 h before free-cancel / hard deadline
DEADLINE_REASK_HOURS = int(DEADLINE_REASK_WINDOW.total_seconds() // 3600)
SCHEDULED_DEFAULT_LEAD = timedelta(hours=48)    # non-cost-of-delay scheduled default ask_after = due_at - 48 h
SCHEDULED_DEFAULT_LEAD_HOURS = int(SCHEDULED_DEFAULT_LEAD.total_seconds() // 3600)
NOW_LAST_CALL_WINDOW = timedelta(hours=24)      # one final reminder inside 24 h before due_at for unanswered `now`
ASKS_PER_TURN = 2                               # max pending-check asks per user turn

# --- W-3 (recommended branch A): zero-archive first-part quick lookup budget ------------------------
ZERO_ARCHIVE_MAX_LOOKUPS = 1
ZERO_ARCHIVE_LOOKUP_SECONDS = 20

# --- Turn size diet & R-30 verification ledger ------------------------------------------------------
POSSIBLE_CONTRADICTIONS_LIMIT = 10
VERIFY_TODO_LIMIT = 6
VERIFY_URGENT_WINDOW = timedelta(hours=72)

# --- Prompt template placeholders (`{{policy.NAME}}`, expanded by `tripwright.agents.assemble`) -----
PROMPT_TOKENS: dict[str, str] = {
    "TIER1_BG_RANGE_ZH": TIER1_BG_RANGE_ZH,
    "TIER1_BG_RANGE_EN": TIER1_BG_RANGE_EN,
    "TIER2_BG_RANGE_ZH": TIER2_BG_RANGE_ZH,
    "TIER2_BG_RANGE_EN": TIER2_BG_RANGE_EN,
    "TIER2_BG_HARD_STOP_SECONDS": str(TIER2_BG_HARD_STOP_SECONDS),
    "DEADLINE_REASK_HOURS": str(DEADLINE_REASK_HOURS),
    "SCHEDULED_DEFAULT_LEAD_HOURS": str(SCHEDULED_DEFAULT_LEAD_HOURS),
    "ASKS_PER_TURN": str(ASKS_PER_TURN),
    "ZERO_ARCHIVE_MAX_LOOKUPS": str(ZERO_ARCHIVE_MAX_LOOKUPS),
    "ZERO_ARCHIVE_LOOKUP_SECONDS": str(ZERO_ARCHIVE_LOOKUP_SECONDS),
}


def apply_policy_tokens(text: str) -> str:
    """Replace `{{policy.<KEY>}}` placeholders with centralized values from this module."""
    for key, value in PROMPT_TOKENS.items():
        text = text.replace(f"{{{{policy.{key}}}}}", value)
    return text
