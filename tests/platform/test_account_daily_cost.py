"""Each account has its own dollar limit for a UTC day, next to the site-wide one.

The limit is counted by the ways a person signs in, so deleting the account and signing in again the same day does not
give a new share. The same count holds for guides, planning and changes; unlimited accounts are exempt from both.
"""
from __future__ import annotations

import threading
from concurrent.futures import ThreadPoolExecutor

import pytest
from starlette.testclient import TestClient
from test_erasure import press as confirm_delete
from test_guides import MILL, now_in, until
from plan_fakes import chart, planning  # noqa: F401
from test_trip_changes import SWIM, answer, ask, claude, sea  # noqa: F401  (claude is a fixture)
from test_trip_space import ORIGIN, Traveler, boot  # noqa: F401  (boot is a fixture)

from tripwright.platform import pages
from tripwright.platform.guides import worker as guide_worker
from tripwright.platform.model_router import BudgetExceededError, MemorySpendBackend, SpendLedger
from tripwright.platform.planner import worker as plan_worker


def plan_status(who: Traveler, trip: str = "hills") -> dict:
    response = who.browser.get(f"/api/v1/trips/{trip}/plan")
    assert response.status_code == 200, response.text
    return response.json()


def test_two_requests_at_once_only_one_takes_the_last_of_an_accounts_share():
    ledger = SpendLedger(MemorySpendBackend(), site_daily_limit_usd=2.0, account_daily_limit_usd=0.01, user_rate_per_minute=100)
    ready = threading.Barrier(2)

    def take(_number):
        ready.wait()
        try:
            ledger.check_and_reserve("u1", 0.01)
            return "taken"
        except BudgetExceededError as error:
            return error.kind

    with ThreadPoolExecutor(2) as pool:
        got = list(pool.map(take, range(2)))
    assert sorted(got) == ["account_daily_cost", "taken"]
    assert ledger.backend.get(ledger._account_keys("u1")[0]) == 0
    assert ledger.left_limits("u1")["account_daily_cost"] == pytest.approx(0.0)


def test_one_account_at_its_limit_leaves_another_account_its_own_share():
    ledger = SpendLedger(MemorySpendBackend(), site_daily_limit_usd=2.0, account_daily_limit_usd=0.01, user_rate_per_minute=100)
    ledger.check_and_reserve("u1", 0.01)
    with pytest.raises(BudgetExceededError) as caught:
        ledger.check_and_reserve("u1", 0.005)
    assert caught.value.kind == "account_daily_cost"
    ledger.check_and_reserve("u2", 0.01)


def test_an_account_at_its_share_is_told_so_for_changes_guides_and_plans_and_others_still_use_it(boot, claude, monkeypatch):  # noqa: F811
    monkeypatch.setenv("TRIPWRIGHT_MODEL_DAILY_USD", "2")
    monkeypatch.setenv("TRIPWRIGHT_MODEL_DAILY_USD_ACCOUNT", "0.05")
    monkeypatch.setenv("TRIPWRIGHT_VERTEX_API_KEY", "test-key-of-the-site")
    monkeypatch.setattr(guide_worker, "LOOK_EVERY_S", 0.02)
    monkeypatch.setattr(plan_worker, "LOOK_EVERY_S", 0.02)
    with boot() as site:
        nora = Traveler(site, "nora")
        sea(nora)
        spend = next(counter for counter in site.app.state.erasure.counters if isinstance(counter, SpendLedger))
        spend.check_and_reserve(nora.user_id, 0.05)  # her share of the day is used up

        refused = ask(nora)
        assert (refused.status_code, refused.json()["error"]) == (429, "your_day_spent")
        assert "your share for today" in refused.json()["detail"] and claude.requests == []
        page = nora.browser.post("/trips/sea/changes", data={"sentence": "Swim"}, headers={"Accept": "text/html", "Accept-Language": "en"})
        assert page.status_code == 429 and "your share for today" in page.text and 'href="/connect">a connected AI app' in page.text
        page = nora.browser.post("/trips/sea/changes", data={"sentence": "Swim"}, headers={"Accept": "text/html", "Accept-Language": "zh"})
        assert page.status_code == 429 and "份额" in page.text

        made = nora.browser.post("/api/v1/trips/sea/guides/text", json={"text": MILL})
        assert made.status_code == 201
        waiting = until(lambda: next((page for page in now_in(nora)["pages"] if page["error"]), None))
        assert (waiting["state"], waiting["error"]) == ("waiting", "your_day_spent")
        assert until(lambda: now_in(nora)["files"][0]["error"] == "your_day_spent")
        assert "份额" in pages.guide_error("zh", "your_day_spent") and "your share for today" in pages.guide_error("en", "your_day_spent")

        nora.make("hills", requirements=["Something by the water"])
        for _ in range(2):  # start again and again: it still stops at her share and takes no free plan
            assert nora.browser.post("/api/v1/trips/hills/plan").status_code == 202
            failed = until(lambda: (status := plan_status(nora))["state"] == "failed" and status)
            assert failed["error"] == "your_day_spent" and "your share for today" in failed["detail"]
        assert nora.browser.get("/api/v1/account/allowance").json()["plans_left"] == 5

        omar = Traveler(site, "omar")
        sea(omar)
        claude.script = [answer(SWIM)]
        allowed = ask(omar)  # another account still has its own share
        assert allowed.status_code == 200 and allowed.json()["draft"]["outcome"] == "change"


def test_signing_in_again_with_the_same_identity_after_deleting_the_account_keeps_todays_spend(boot, claude, monkeypatch):  # noqa: F811
    monkeypatch.setenv("TRIPWRIGHT_MODEL_DAILY_USD", "2")
    monkeypatch.setenv("TRIPWRIGHT_MODEL_DAILY_USD_ACCOUNT", "0.05")
    with boot() as site:
        nora = Traveler(site, "nora")
        sea(nora)
        claude.usage = {"input_tokens": 1_000_000, "output_tokens": 100_000}  # 0.15 dollars on the default model
        claude.script = [answer(SWIM)]
        assert ask(nora).status_code == 200
        gone = nora.user_id
        confirm_delete(nora.browser, "/account/delete", words="delete my account")
        again = Traveler(site, "nora")  # same dev_local identity, a new account id
        assert again.user_id != gone
        sea(again)
        claude.usage = {"input_tokens": 1000, "output_tokens": 500}
        claude.script = [answer(SWIM)]
        refused = ask(again)
        assert (refused.status_code, refused.json()["error"]) == (429, "your_day_spent")
        assert len(claude.requests) == 1  # only the first account reached the model today


def test_an_unlimited_account_is_held_by_no_daily_limit(boot, claude, monkeypatch):  # noqa: F811
    monkeypatch.setenv("TRIPWRIGHT_MODEL_DAILY_USD", "0.05")
    monkeypatch.setenv("TRIPWRIGHT_MODEL_DAILY_USD_ACCOUNT", "0.04")
    monkeypatch.setenv("TRIPWRIGHT_MODEL_DAILY_ASKS", "1")
    monkeypatch.setenv("TRIPWRIGHT_UNLIMITED_ACCOUNTS", "dev_local:local:owner")
    with boot() as site:
        owner, visitor = Traveler(site, "owner"), Traveler(site, "visitor")
        sea(owner)
        sea(visitor)
        claude.usage = {"input_tokens": 1_000_000, "output_tokens": 100_000}  # 0.15 dollars, above the site limit too
        for _ in range(3):  # past the account share, the site limit and the one question a day
            claude.script = [answer(SWIM)]
            assert ask(owner).status_code == 200
        ledger = next(counter for counter in site.app.state.erasure.counters if isinstance(counter, SpendLedger))
        assert ledger.backend.get(ledger.keys(owner.user_id)[1]) == 0  # not taken from what visitors have today
        assert ledger.backend.get(ledger.keys(owner.user_id)[0]) > 0.4  # and still seen under the account
        claude.usage = {"input_tokens": 10, "output_tokens": 10}
        claude.script = [answer(SWIM)]
        assert ask(visitor).status_code == 200  # the site's money is all still there for them
        claude.script = [answer(SWIM)]
        refused = ask(visitor)
        assert (refused.status_code, refused.json()["error"]) == (429, "ask_limit")


def test_the_site_limit_still_holds_everyone_else_after_an_unlimited_account(boot, claude, monkeypatch):  # noqa: F811
    monkeypatch.setenv("TRIPWRIGHT_MODEL_DAILY_USD", "0.05")
    monkeypatch.setenv("TRIPWRIGHT_UNLIMITED_ACCOUNTS", "dev_local:local:owner")
    with boot() as site:
        owner, visitor = Traveler(site, "owner"), Traveler(site, "visitor")
        sea(owner)
        sea(visitor)
        ledger = next(counter for counter in site.app.state.erasure.counters if isinstance(counter, SpendLedger))
        ledger.backend.increment(ledger.keys(visitor.user_id)[1], 0.05)  # other people have spent the day's money
        claude.script = [answer(SWIM)]
        refused = ask(visitor)
        assert (refused.status_code, refused.json()["error"]) == (429, "budget_spent")
        assert not claude.requests
        claude.script = [answer(SWIM)]
        assert ask(owner).status_code == 200


def test_one_persons_share_used_up_only_delays_their_pages(boot, planning, chart, monkeypatch):  # noqa: F811
    from test_planner import ready
    monkeypatch.setattr(guide_worker, "NO_MONEY_S", 900.0)
    with boot() as site:
        first, second = [ready(Traveler(site, name)) for name in ("lea", "tom")]
        ledger = next(counter for counter in site.app.state.erasure.counters if isinstance(counter, SpendLedger))
        ledger.check_and_reserve(first.user_id, 1.0)
        assert first.browser.post("/api/v1/trips/sea/guides/text", json={"text": "Morning walk"}).status_code == 201
        until(lambda: any(page["error"] == "your_day_spent" for page in now_in(first)["pages"]), seconds=8)
        assert second.browser.post("/api/v1/trips/sea/guides/text", json={"text": "Afternoon walk"}).status_code == 201
        until(lambda: now_in(second)["pages"] and now_in(second)["pages"][0]["state"] == "done", seconds=8)
        reader = next(fn.__self__ for fn in site.app.state.guides.on_erase
                      if isinstance(getattr(fn, "__self__", None), guide_worker.GuideWorker))
        assert reader._pause_until == 0.0
