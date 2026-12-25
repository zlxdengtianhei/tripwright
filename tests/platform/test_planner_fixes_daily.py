"""Daily limits shorten the answer to what is left; only below the fewest output tokens do they stop."""
from __future__ import annotations

from plan_fakes import chart, planning  # noqa: F401
from test_planner import Traveler, ended, press, ready, rows, boot  # noqa: F401


def test_daily_limit_shortens_the_answer_and_stops_below_the_fewest_tokens(boot, planning, chart, tmp_path, monkeypatch):  # noqa: F811
    monkeypatch.setenv("TRIPWRIGHT_MODEL_DAILY_USD", "0.06")
    monkeypatch.setenv("TRIPWRIGHT_MODEL_DAILY_USD_ACCOUNT", "0.06")
    planning.tokens = (3000, 6000)
    with boot() as client:
        who = ready(Traveler(client, "lea"))
        press(who)
        assert ended(who)["error"] == "budget_spent" and planning.asked == ["requests"]
        spent = rows(tmp_path / "site", "spend.sqlite", "SELECT coalesce(sum(amount), 0) FROM receipts WHERE run <> ''")[0][0]
        assert 0 < spent < 0.06


def test_the_account_daily_limit_also_shortens_the_answer_before_sending(boot, planning, chart, tmp_path, monkeypatch):  # noqa: F811
    monkeypatch.setenv("TRIPWRIGHT_MODEL_DAILY_USD", "5")
    monkeypatch.setenv("TRIPWRIGHT_MODEL_DAILY_USD_ACCOUNT", "0.06")
    planning.tokens = (3000, 6000)
    with boot() as client:
        who = ready(Traveler(client, "lea"))
        press(who)
        assert ended(who)["error"] == "your_day_spent" and planning.asked == ["requests"]
        spent = rows(tmp_path / "site", "spend.sqlite", "SELECT coalesce(sum(amount), 0) FROM receipts WHERE run <> ''")[0][0]
        assert 0 < spent < 0.06


def test_a_small_remaining_share_plans_a_shorter_answer(boot, planning, chart, tmp_path):  # noqa: F811
    with boot() as client:
        who = ready(Traveler(client, "lea"))
        from tripwright.platform.model_router import SpendLedger
        ledger = next(counter for counter in client.app.state.erasure.counters if isinstance(counter, SpendLedger))
        ledger.check_and_reserve(who.user_id, 0.85)
        press(who)
        result = ended(who)
        assert result["state"] == "done" and result["error"] is None
        assert planning.asked == ["requests", "plan", "check"]


def test_an_old_account_total_key_does_not_count_toward_the_persons_limit_today(boot, planning, chart):  # noqa: F811
    with boot() as client:
        who = ready(Traveler(client, "lea"))
        user = who.user_id
        from tripwright.platform.model_router import SpendLedger
        ledger = next(counter for counter in client.app.state.erasure.counters if isinstance(counter, SpendLedger))
        ledger.backend.increment(ledger._account_keys(user)[0], 1.0)
        press(who)
        result = ended(who)
        assert result["state"] == "done" and result["error"] is None
        assert planning.asked == ["requests", "plan", "check"]
