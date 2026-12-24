"""Daily limits reserve the highest possible cost before sending."""
from __future__ import annotations

from plan_fakes import chart, planning  # noqa: F401
from test_planner import Traveler, ended, press, ready, rows, boot  # noqa: F401


def test_daily_limit_reserves_the_worst_case_before_sending(boot, planning, chart, tmp_path, monkeypatch):  # noqa: F811
    monkeypatch.setenv("TRIPWRIGHT_MODEL_DAILY_USD", "0.183")
    monkeypatch.setenv("TRIPWRIGHT_MODEL_DAILY_USD_ACCOUNT", "0.183")
    planning.tokens = (3000, 24000)
    with boot() as client:
        who = ready(Traveler(client, "lea"))
        press(who)
        assert ended(who)["error"] == "budget_spent" and planning.asked == []
        spent = rows(tmp_path / "site", "spend.sqlite", "SELECT amount FROM totals WHERE key LIKE 'site:cost:%'")
        assert not spent or spent[0][0] < 0.183


def test_the_account_daily_limit_also_reserves_the_worst_case(boot, planning, chart, monkeypatch):  # noqa: F811
    monkeypatch.setenv("TRIPWRIGHT_MODEL_DAILY_USD", "5")
    monkeypatch.setenv("TRIPWRIGHT_MODEL_DAILY_USD_ACCOUNT", "0.183")
    planning.tokens = (3000, 24000)
    with boot() as client:
        who = ready(Traveler(client, "lea"))
        press(who)
        assert ended(who)["error"] == "your_day_spent" and planning.asked == []
