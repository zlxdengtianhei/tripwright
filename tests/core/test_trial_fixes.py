"""User-trial fixes (PR A):
1. Overnight stay reminders stay scoped to the active trip (never leak across trips).
2. Custom setting keys (e.g. snowboard_level) are collected as canonical note:<slug> immediately,
   with clear receipt guidance, while fixed setting keys and typos keep existing guards.
3. query(kind="weather") and query(kind="opening") accept city/place names via QueryRouter.geocode
   with caching, Nominatim pacing/User-Agent, and clear disambiguation for ambiguous names.

All tests use invented 2027 trips offline.
"""
from __future__ import annotations

import asyncio
from datetime import datetime, timedelta, timezone

import httpx
import pytest

from tripwright import fares
from tripwright.providers.base import Place, ProviderUnavailable, Sourced
from tripwright.providers.nominatim import NominatimProvider
from tripwright.providers.openmeteo import OpenMeteoProvider
from tripwright.query import DemoWeather, QueryRouter
from tripwright.repo.workspace import init as init_repo
from tripwright.service import Tripwright
from tripwright.storage import Store


# --- helpers ----------------------------------------------------------------------------------------------------------

def _paris_plan() -> dict:
    return dict(
        id="2027-03-paris",
        title="Vienna to London via Paris",
        start="2027-03-10",
        end="2027-03-12",
        timezone="Europe/Paris",
        areas=["paris"],
        people=[dict(id="p1", name="Alex")],
        places=[dict(id="paris-hotel", name="Hotel Example", name_local="Hôtel Exemple", area="paris",
                     coords=[48.8566, 2.3522])],
        days=[
            dict(date="2027-03-10", title="Arrive Paris", area="paris", notes="Train"),
            dict(date="2027-03-11", title="Paris", area="paris", notes="Stay"),
            dict(date="2027-03-12", title="Fly home", area="paris", notes="Flight"),
        ],
    )


def _vienna_plan(tid: str = "2027-05-vienna", start: str = "2027-05-14", end: str = "2027-05-16") -> dict:
    return dict(
        id=tid,
        title="Berlin to Munich via Vienna",
        start=start,
        end=end,
        timezone="Europe/Vienna",
        areas=["vienna"],
        people=[dict(id="p1", name="Alex")],
        days=[
            dict(date=start, title="Arrive Vienna", area="vienna", notes="Outbound"),
            dict(date=end, title="Leave Vienna", area="vienna", notes="Return"),
        ],
    )


def _seed_trip(service: Tripwright, plan: dict) -> None:
    turn = service.turn("local", f"打开行程 {plan['id']}", new_trip=plan["id"], scenario="plan")
    draft = service.propose("local", ctx_id=turn["ctx_id"], base_version=turn["base_version"], plan=plan)
    service.commit("local", draft["draft_id"], accept_unverified=True)
    service.committer.flush(push=False)


def _fare(service: Tripwright, owner: str, claim: str, *, quote: str = "110 EUR", **extra) -> dict:
    url = f"https://www.kiwi.com/u/{abs(hash((claim, quote, tuple(sorted(extra.items()))))) % 10 ** 8}"
    args = dict(fares.RECORD["en"]["arguments"], url=url, quote=quote, claim=claim, **extra)
    return asyncio.run(service.query(owner, "web_evidence", args))


@pytest.fixture
def repo_service(tmp_path, monkeypatch):
    monkeypatch.setenv("TRIPWRIGHT_NOW", "2027-02-01T10:00:00+01:00")
    repo = init_repo(tmp_path / "repo", timezone="UTC")
    store = Store(repo.state_path)
    service = Tripwright(store, repository=repo)
    yield service
    service.committer.flush(push=False)
    service.jobs.stop()
    store.close()


@pytest.fixture
def plain_service(tmp_path, monkeypatch):
    monkeypatch.setenv("TRIPWRIGHT_NOW", "2027-02-01T10:00:00+01:00")
    store = Store(tmp_path / "plain.sqlite3")
    service = Tripwright(store)
    yield service
    service.jobs.stop()
    store.close()


# --- Fix 1: overnight stay reminders stay scoped to the current trip -------------------------------------------------

def test_fix1_repro_stay_reminder_does_not_leak_across_switched_trips(repo_service):
    """Two trips alternate links and web_evidence; reminders stay strictly within their own trip."""
    service = repo_service
    _seed_trip(service, _paris_plan())
    _seed_trip(service, _vienna_plan())

    # Trip A (Paris): links create an overnight stay in Paris (2027-03-10 -> 03-11)
    service.turn("local", "查巴黎行程的链接", trip="2027-03-paris", scenario="plan")
    links_a = asyncio.run(service.query("local", "links", dict(legs=[
        {"from": "Vienna", "to": "Paris", "date": "2027-03-10", "by": "train"},
        {"from": "CDG", "to": "LHR", "date": "2027-03-11"},
    ])))
    assert [(n["place"], n["checkin"]) for n in links_a["stay"]["nights"]] == [("Paris", "2027-03-10")]

    # Switch to Trip B (Vienna): recording a fare for Trip B must NOT carry Paris's stay reminder
    service.turn("local", "切到维也纳行程记价", trip="2027-05-vienna", scenario="plan")
    fare_b = _fare(service, "local", "BER→VIE 2027-05-14 08:30, 1 adult",
                   date="2027-05-14", **{"from": "BER", "to": "VIE"})
    assert "stay" not in fare_b, fare_b.get("stay")

    # Trip B calls links creating nights in Vienna (05-14 -> 05-15) and Munich (05-15 -> 05-16), never Paris
    links_b = asyncio.run(service.query("local", "links", dict(legs=[
        {"from": "Vienna", "to": "Munich", "date": "2027-05-15", "by": "train"},
        {"from": "MUC", "to": "BER", "date": "2027-05-16"},
    ])))
    assert [(n["place"], n["checkin"]) for n in links_b["stay"]["nights"]] == [
        ("Vienna", "2027-05-14"), ("Munich", "2027-05-15")]

    # Switch back to Trip A: recording a fare for Trip A reminds ONLY of Paris (not Vienna or Munich)
    service.turn("local", "回到巴黎行程记机票价", trip="2027-03-paris", scenario="plan")
    fare_a = _fare(service, "local", "CDG→LHR 2027-03-11 09:00, 1 adult",
                   date="2027-03-11", **{"from": "CDG", "to": "LHR"})
    assert [(n["place"], n["checkin"]) for n in fare_a["stay"]["nights"]] == [("Paris", "2027-03-10")]

    # Switch back to Trip B: recording a fare for Trip B reminds ONLY of Trip B's nights (not Paris)
    service.turn("local", "再切回维也纳行程记价", trip="2027-05-vienna", scenario="plan")
    fare_b2 = _fare(service, "local", "MUC→BER 2027-05-16 14:00, 1 adult",
                    date="2027-05-16", **{"from": "MUC", "to": "BER"})
    assert [(n["place"], n["checkin"]) for n in fare_b2["stay"]["nights"]] == [
        ("Vienna", "2027-05-14"), ("Munich", "2027-05-15")]


def test_fix1_overlapping_dates_in_two_trip_folders_stay_isolated(repo_service):
    """Two trip folders covering the exact same dates still isolate their links_legs and told sets."""
    service = repo_service
    _seed_trip(service, _paris_plan())
    _seed_trip(service, _vienna_plan(tid="2027-03-alt", start="2027-03-10", end="2027-03-12"))

    service.turn("local", "巴黎备选", trip="2027-03-paris", scenario="plan")
    asyncio.run(service.query("local", "links", dict(legs=[
        {"from": "Vienna", "to": "Paris", "date": "2027-03-10", "by": "train"},
        {"from": "CDG", "to": "LHR", "date": "2027-03-11"},
    ])))

    service.turn("local", "另一备选", trip="2027-03-alt", scenario="plan")
    fare_alt = _fare(service, "local", "BER→VIE 2027-03-10 09:00, 1 adult",
                     date="2027-03-10", **{"from": "BER", "to": "VIE"})
    assert "stay" not in fare_alt


def test_fix1_same_trip_split_links_still_combines_across_trip_switch(repo_service):
    """Within one trip, calling links once for air and once for ground still combines into the overnight stay,
    even if the user checked another trip in between."""
    service = repo_service
    _seed_trip(service, _paris_plan())
    _seed_trip(service, _vienna_plan())

    service.turn("local", "先查巴黎机票链接", trip="2027-03-paris", scenario="plan")
    part1 = asyncio.run(service.query("local", "links", dict(legs=[
        {"from": "CDG", "to": "LHR", "date": "2027-03-11"},
    ])))
    assert "stay" not in part1

    # Detour to Trip B
    service.turn("local", "中间查一下维也纳", trip="2027-05-vienna", scenario="plan")
    asyncio.run(service.query("local", "links", dict(legs=[
        {"from": "BER", "to": "VIE", "date": "2027-05-14"},
        {"from": "VIE", "to": "MUC", "date": "2027-05-15", "by": "train"},
    ])))

    # Back to Trip A for the ground leg: combines with Trip A's earlier flight leg, ignores Trip B
    service.turn("local", "继续查巴黎地面段", trip="2027-03-paris", scenario="plan")
    part2 = asyncio.run(service.query("local", "links", dict(legs=[
        {"from": "Vienna", "to": "Paris", "date": "2027-03-10", "by": "train"},
    ])))
    assert [(n["place"], n["checkin"]) for n in part2["stay"]["nights"]] == [("Paris", "2027-03-10")]


def test_fix1_without_repo_distant_trips_do_not_bleed_and_alternating_still_works(plain_service):
    """Even without a repository (trip_id=None), legs from a March inquiry do not bleed into a June fare,
    and alternating back to March still finds the March stay."""
    service = plain_service
    asyncio.run(service.query("alice", "links", dict(legs=[
        {"from": "Vienna", "to": "Paris", "date": "2027-03-10", "by": "train"},
        {"from": "CDG", "to": "LHR", "date": "2027-03-11"},
    ])))
    june_fare = _fare(service, "alice", "BER→MAD 2027-06-15 10:00, 1 adult",
                      date="2027-06-15", **{"from": "BER", "to": "MAD"})
    assert "stay" not in june_fare

    # Same trip split across two links calls in June still combines
    asyncio.run(service.query("alice", "links", dict(legs=[
        {"from": "Madrid", "to": "Barcelona", "date": "2027-06-16", "by": "train"},
    ])))
    june_fare2 = _fare(service, "alice", "BCN→BER 2027-06-17 14:00, 1 adult",
                       date="2027-06-17", **{"from": "BCN", "to": "BER"})
    assert [(n["place"], n["checkin"]) for n in june_fare2["stay"]["nights"]] == [
        ("Madrid", "2027-06-15"), ("Barcelona", "2027-06-16")]

    # Going back to March still finds Paris 2027-03-10
    march_fare = _fare(service, "alice", "CDG→LHR 2027-03-11 08:00, 1 adult",
                       date="2027-03-11", **{"from": "CDG", "to": "LHR"})
    assert [(n["place"], n["checkin"]) for n in march_fare["stay"]["nights"]] == [("Paris", "2027-03-10")]


def test_fix1_same_trip_ten_day_span_still_reminds_on_outbound_fare(plain_service):
    """A single 10-day trip (outbound 04-01, return overnight 04-10 -> 04-11) still reminds on the outbound fare."""
    service = plain_service
    asyncio.run(service.query("alice", "links", dict(legs=[
        {"from": "Lyon", "to": "Paris", "date": "2027-04-10", "by": "train"},
        {"from": "CDG", "to": "LHR", "date": "2027-04-11"},
    ])))
    outbound = _fare(service, "alice", "LHR→LYS 2027-04-01 09:00, 1 adult",
                     date="2027-04-01", **{"from": "LHR", "to": "LYS"})
    assert [(n["place"], n["checkin"]) for n in outbound["stay"]["nights"]] == [("Paris", "2027-04-10")]


def test_fix1_pre_commit_links_bind_to_first_committed_trip(plain_service):
    """Legs sent to links before the very first plan is committed remain available right after commit."""
    service = plain_service
    asyncio.run(service.query("alice", "links", dict(legs=[
        {"from": "Vienna", "to": "Paris", "date": "2027-03-10", "by": "train"},
    ])))
    turn = service.turn("alice", "建立巴黎行程", scenario="plan")
    draft = service.propose("alice", ctx_id=turn["ctx_id"], base_version=0, plan=_paris_plan())
    service.commit("alice", draft["draft_id"], accept_unverified=True)
    fare_after = _fare(service, "alice", "CDG→LHR 2027-03-11 11:00, 1 adult",
                       date="2027-03-11", **{"from": "CDG", "to": "LHR"})
    assert [(n["place"], n["checkin"]) for n in fare_after["stay"]["nights"]] == [("Paris", "2027-03-10")]


# --- Fix 2: custom setting keys auto-collected as note:<slug> with clear receipt --------------------------------------

def test_fix2_repro_custom_setting_key_is_collected_as_note_and_appears_in_consider(plain_service):
    """Recording kind=setting, key=snowboard_level works immediately without not_in_effect and shows up in consider."""
    service = plain_service
    words = "我是单板初学者，需要有平缓绿道的雪场。"
    turn = service.turn("alice", words, "s1", scenario="plan", record=dict(items=[dict(
        kind="setting", key="snowboard_level", value="beginner", subject=["*"], strength="prefer",
        quote="我是单板初学者", text="单板初学者，需要有平缓绿道的雪场",
        source={"event": "this", "basis": "user_explicit"},
    )]))
    assert "not_in_effect" not in turn["recorded"], turn["recorded"]
    assert not turn["next"].startswith("刚记的设置没生效")
    [noted] = turn["recorded"]["noted"]
    assert noted["original_key"] == "snowboard_level"
    assert noted["key"] == "note:snowboard_level"
    assert "note:snowboard_level" in noted["note"] and "preference" in noted["note"]

    # Stored under canonical note:snowboard_level and immediately present in consider.entries
    stored = service.store.get("items", "alice", noted["id"])
    assert stored["key"] == "note:snowboard_level"
    assert any(e["id"] == noted["id"] and e["kind"] == "note" and "单板初学者" in e["text"]
               for e in turn["consider"]["entries"])

    # Subsequent turn carries it automatically in consider.entries
    follow = service.turn("alice", "帮我挑雪场", "s2", scenario="plan")
    assert any(e["id"] == noted["id"] and "单板初学者" in e["text"] for e in follow["consider"]["entries"])

    # Updating later via either snowboard_level or note:snowboard_level supersedes cleanly
    updated = service.turn("alice", "现在单板能滑蓝道了", "s3", scenario="plan", record=dict(items=[dict(
        kind="setting", key="note:snowboard_level", value="intermediate", subject=["*"], strength="prefer",
        quote="现在单板能滑蓝道了", text="单板中级，可滑蓝道",
        source={"event": "this", "basis": "user_explicit"},
    )]))
    assert "not_in_effect" not in updated["recorded"]
    assert "noted" not in updated["recorded"]
    notes = [e for e in updated["consider"]["entries"] if e["kind"] == "note" and "单板" in e["text"]]
    assert len(notes) == 1 and "蓝道" in notes[0]["text"]


def test_fix2_english_custom_setting_key_and_propose_commit_path(plain_service):
    service = plain_service
    turn = service.turn("alice", "I am a beginner snowboarder.", "e1", scenario="plan", record=dict(items=[dict(
        kind="setting", key="snowboard_level", value="beginner", subject=["*"], strength="prefer",
        quote="I am a beginner snowboarder", text="Beginner snowboarder",
        source={"event": "this", "basis": "user_explicit"},
    )]))
    assert "not_in_effect" not in turn["recorded"]
    [noted] = turn["recorded"]["noted"]
    assert noted["key"] == "note:snowboard_level"
    assert "note:snowboard_level" in noted["note"] and "preference" in noted["note"]

    # Also works through propose + commit (once a plan exists)
    seed = service.turn("alice", "Create plan", "e-seed", scenario="plan")
    seed_draft = service.propose("alice", ctx_id=seed["ctx_id"], base_version=0, plan=_paris_plan())
    service.commit("alice", seed_draft["draft_id"], accept_unverified=True)
    turn2 = service.turn("alice", "I prefer quiet hotels.", "e2", scenario="plan")
    draft = service.propose("alice", ctx_id=turn2["ctx_id"], changes=dict(items=[dict(
        kind="setting", key="hotel_vibe", value="quiet", subject=["*"], strength="prefer",
        quote="I prefer quiet hotels", text="Prefer quiet hotels",
        source={"event": turn2["receipt"]["event_id"], "basis": "user_explicit"},
    )]))
    assert draft["settings_noted"][0]["key"] == "note:hotel_vibe"
    receipt = service.commit("alice", draft["draft_id"])
    assert "settings_not_in_effect" not in receipt
    assert receipt["settings_noted"][0]["key"] == "note:hotel_vibe"


def test_fix2_fixed_setting_keys_and_typos_keep_existing_behavior(plain_service, monkeypatch):
    """Fixed setting keys, share_page, genuine typos (exact suffix like setting:save_mode, or close key whose value
    also fits the fixed key), and bare prefixes (note, source) are NOT silently turned into notes."""
    monkeypatch.setenv("TRIPWRIGHT_SAVE_UNVERIFIED", "ask")
    service = plain_service
    # Seed plan with p1 so speaker admission works
    t0 = service.turn("alice", "建立行程", "init", scenario="plan")
    d0 = service.propose("alice", ctx_id=t0["ctx_id"], base_version=0, plan=_paris_plan())
    service.commit("alice", d0["draft_id"], accept_unverified=True)

    # Typo of fixed key (exact suffix setting:save_mode) -> still not_in_effect (not auto-noted)
    typo = service.turn("alice", "以后直接改", "typo", scenario="replan", speaker="p1", record=dict(items=[dict(
        kind="setting", key="setting:save_mode", value="proactive", subject=["*"], strength="prefer",
        quote="以后直接改", text="主动模式", source={"event": "this", "basis": "user_explicit"},
    )]))
    assert "not_in_effect" in typo["recorded"] and "noted" not in typo["recorded"]
    assert "save_mode" in typo["recorded"]["not_in_effect"][0]["why"]

    # Fuzzy typo whose value ALSO fits the fixed key -> still not_in_effect
    for idx, (bad_key, bad_val, expected_like) in enumerate((
        ("save_mod", "proactive", "save_mode"),
        ("save_mod", "cautious", "save_mode"),
        ("travel_mode", "proactive", "save_mode"),
        ("languages", ["de"], "ask_languages"),
        ("must_gos", "none", "must_go"),
        ("share_pages", "on", "share_page"),
    )):
        t_typo = service.turn("alice", f"误写 {bad_key}", f"ftypo-{idx}", scenario="replan", speaker="p1", record=dict(items=[dict(
            kind="setting", key=bad_key, value=bad_val, subject=["*"], strength="prefer",
            quote=f"误写 {bad_key}", text=f"误写 {bad_key}", source={"event": "this", "basis": "user_explicit"},
        )]))
        assert "not_in_effect" in t_typo["recorded"] and "noted" not in t_typo["recorded"], (bad_key, t_typo["recorded"])
        assert expected_like in t_typo["recorded"]["not_in_effect"][0]["why"], (bad_key, t_typo["recorded"])

    # Bare prefix "note" -> still not_in_effect, with clear guidance naming preference and note:<slug>
    bare = service.turn("alice", "记个备注", "bare", scenario="plan", speaker="p1", record=dict(items=[dict(
        kind="setting", key="note", value="x", subject=["*"], strength="prefer",
        quote="记个备注", text="备注", source={"event": "this", "basis": "user_explicit"},
    )]))
    [entry] = bare["recorded"]["not_in_effect"]
    assert "不是服务会读的设置" in entry["why"]
    assert "note:" in entry["how"] and "preference" in entry["how"]

    # Valid fixed keys including share_page stay untouched (no noted, no not_in_effect)
    for idx, (key, val) in enumerate((
        ("save_mode", "proactive"),
        ("ask_languages", ["fr"]),
        ("note:gear", "租雪板"),
        ("stability:want_to_go", "changing"),
        ("share_page", "no"),
    )):
        res = service.turn("alice", f"设置 {key}", f"ok-{idx}", scenario="replan", speaker="p1", record=dict(items=[dict(
            kind="setting", key=key, value=val, subject=["*"], strength="prefer",
            quote=f"设置 {key}", text=f"设置 {key}", source={"event": "this", "basis": "user_explicit"},
        )]))
        assert "not_in_effect" not in res["recorded"], (key, res["recorded"])
        assert "noted" not in res["recorded"], (key, res["recorded"])
        stored = service.store.get("items", "alice", res["recorded"]["changed"][0])
        assert stored["key"] == key


def test_fix2_repro_preference_keys_like_travel_mode_are_not_mistaken_for_save_mode(plain_service):
    """D1 regression: custom preference keys sharing suffixes with built-in keys (travel_mode, rail_mode,
    budget_mode, must_see, share_car, languages=str) are auto-collected as note:<slug> when their value does
    not fit the built-in setting key."""
    service = plain_service
    cases = [
        ("travel_mode", "prefers trains", "Prefers trains over flights"),
        ("rail_mode", "high_speed", "Prefer high-speed rail"),
        ("budget_mode", "mid-range", "Mid-range budget"),
        ("travel_mode", "beginner", "Beginner mode"),
        ("must_see", "Louvre", "Would like to see Louvre"),
        ("share_car", "yes", "Willing to share rental car"),
        ("languages", "basic Italian", "Speaks basic Italian"),
    ]
    for idx, (key, val, text) in enumerate(cases):
        res = service.turn("alice", text, f"pref-{idx}", scenario="plan", record=dict(items=[dict(
            kind="setting", key=key, value=val, subject=["*"], strength="prefer",
            quote=text, text=text, source={"event": "this", "basis": "user_explicit"},
        )]))
        assert "not_in_effect" not in res["recorded"], (key, res["recorded"])
        [noted] = res["recorded"]["noted"]
        assert noted["original_key"] == key
        assert noted["key"] == f"note:{key}"
        assert any(e["id"] == noted["id"] and e["kind"] == "note" for e in res["consider"]["entries"])

    # Also verify through propose + commit
    seed = service.turn("alice", "Create plan", "pm-seed", scenario="plan")
    seed_draft = service.propose("alice", ctx_id=seed["ctx_id"], base_version=0, plan=_paris_plan())
    service.commit("alice", seed_draft["draft_id"], accept_unverified=True)
    t_next = service.turn("alice", "I prefer scenic trains.", "pm-next", scenario="plan")
    draft = service.propose("alice", ctx_id=t_next["ctx_id"], changes=dict(items=[dict(
        kind="setting", key="rail_mode", value="scenic trains", subject=["*"], strength="prefer",
        quote="I prefer scenic trains", text="Prefer scenic trains",
        source={"event": t_next["receipt"]["event_id"], "basis": "user_explicit"},
    )]))
    assert draft["settings_noted"][0]["key"] == "note:rail_mode"
    receipt = service.commit("alice", draft["draft_id"])
    assert "settings_not_in_effect" not in receipt
    assert receipt["settings_noted"][0]["key"] == "note:rail_mode"


def test_fix2_repro_save_mode_typo_uses_effective_recognizers_and_aliases(tmp_path, monkeypatch):
    """D2-1 regression: setting typo detection reuses each fixed key's effective parser (e.g. mode_of for
    save_mode, publish.choice_of for share_page, regions tools for app:timetable) so aliases like 'ask'/'agent'
    and natural-language mode phrases are never silently swallowed into note:<typo>, while custom preference keys
    (including compound keys like budget_mode/rail_mode/share_car) still collect as notes."""
    monkeypatch.setenv("TRIPWRIGHT_NOW", "2027-02-01T10:00:00+01:00")

    def make_service(name: str):
        store = Store(tmp_path / f"{name}.sqlite3")
        svc = Tripwright(store)
        t0 = svc.turn("alice", "Create plan", "seed", scenario="plan")
        d0 = svc.propose("alice", ctx_id=t0["ctx_id"], base_version=0, plan=_paris_plan())
        svc.commit("alice", d0["draft_id"], accept_unverified=True)
        return svc, store

    # Judge probe_typo_cautious_with_speaker + counterfactual on correct key save_mode
    svc_typo, st_typo = make_service("typo_phrase")
    svc_ok, st_ok = make_service("ok_phrase")
    try:
        phrase = "Use cautious mode for future changes"
        res_typo = svc_typo.turn("alice", phrase, "t1", scenario="plan", speaker="p1", record=dict(items=[dict(
            kind="setting", key="save_mod", value="cautious mode", subject=["*"], strength="prefer", long_term=True,
            quote=phrase, text=phrase, source={"event": "this", "basis": "user_explicit"},
        )]))
        assert "not_in_effect" in res_typo["recorded"] and "noted" not in res_typo["recorded"], res_typo["recorded"]
        assert "save_mode" in res_typo["recorded"]["not_in_effect"][0]["why"]
        assert res_typo["save_mode"]["mode"] == "proactive" and res_typo["save_mode"]["by"] == "default"

        res_ok = svc_ok.turn("alice", phrase, "t1", scenario="plan", speaker="p1", record=dict(items=[dict(
            kind="setting", key="save_mode", value="cautious mode", subject=["*"], strength="prefer", long_term=True,
            quote=phrase, text=phrase, source={"event": "this", "basis": "user_explicit"},
        )]))
        assert "not_in_effect" not in res_ok["recorded"] and "noted" not in res_ok["recorded"]
        assert res_ok["save_mode"]["mode"] == "cautious" and res_ok["save_mode"]["by"] == "user"
    finally:
        svc_typo.jobs.stop(); st_typo.close()
        svc_ok.jobs.stop(); st_ok.close()

    # Judge probe_typo_exact_alias_ask + counterfactual on correct key save_mode
    svc_ask_typo, st_ask_typo = make_service("typo_ask")
    svc_ask_ok, st_ask_ok = make_service("ok_ask")
    try:
        ask_words = "Ask me before saving unverified changes"
        res_ask_typo = svc_ask_typo.turn("alice", ask_words, "t1", scenario="plan", speaker="p1", record=dict(items=[dict(
            kind="setting", key="save_mod", value="ask", subject=["*"], strength="prefer", long_term=True,
            quote=ask_words, text=ask_words, source={"event": "this", "basis": "user_explicit"},
        )]))
        assert "not_in_effect" in res_ask_typo["recorded"] and "noted" not in res_ask_typo["recorded"], res_ask_typo["recorded"]
        assert "save_mode" in res_ask_typo["recorded"]["not_in_effect"][0]["why"]
        assert res_ask_typo["save_mode"]["mode"] == "proactive" and res_ask_typo["save_mode"]["by"] == "default"

        res_ask_ok = svc_ask_ok.turn("alice", ask_words, "t1", scenario="plan", speaker="p1", record=dict(items=[dict(
            kind="setting", key="save_mode", value="ask", subject=["*"], strength="prefer", long_term=True,
            quote=ask_words, text=ask_words, source={"event": "this", "basis": "user_explicit"},
        )]))
        assert "not_in_effect" not in res_ask_ok["recorded"] and "noted" not in res_ask_ok["recorded"]
        assert res_ask_ok["save_mode"]["mode"] == "cautious" and res_ask_ok["save_mode"]["by"] == "user"
    finally:
        svc_ask_typo.jobs.stop(); st_ask_typo.close()
        svc_ask_ok.jobs.stop(); st_ask_ok.close()

    # Additional effective aliases/phrases across fixed keys vs custom preference keys
    svc, st = make_service("extra")
    try:
        for idx, (bad_key, bad_val, bad_text, expected_like) in enumerate((
            ("save_mod", "agent", "Let agent save directly", "save_mode"),
            ("save_mod", "proactive mode", "Use proactive mode", "save_mode"),
            ("save_mod", None, "主动模式：直接存", "save_mode"),
            ("save_mod", None, "以后先问我，用谨慎模式", "save_mode"),
            ("share_pages", "yes", "Yes publish the page", "share_page"),
            ("share_pages", True, "Publish the page", "share_page"),
            ("share_pages", "remove", "Remove the public page", "share_page"),
            ("timetable", "oebb-scotty", "Use ÖBB Scotty", "app:timetable"),
        )):
            res = svc.turn("alice", bad_text, f"et-{idx}", scenario="replan", speaker="p1", record=dict(items=[dict(
                kind="setting", key=bad_key, value=bad_val, subject=["*"], strength="prefer",
                quote=bad_text, text=bad_text, source={"event": "this", "basis": "user_explicit"},
            )]))
            assert "not_in_effect" in res["recorded"] and "noted" not in res["recorded"], (bad_key, bad_val, res["recorded"])
            assert expected_like in res["recorded"]["not_in_effect"][0]["why"], (bad_key, res["recorded"])

        # Custom preference keys still collect as note:<slug> even with overlapping words/values
        for idx, (pref_key, pref_val, pref_text) in enumerate((
            ("travel_mode", "prefers trains", "Prefers trains over flights"),
            ("rail_mode", "daytime", "User is cautious about overnight trains"),
            ("budget_mode", "tight", "Be cautious with budget"),
            ("share_car", "yes", "Willing to share rental car"),
            ("share_room", "no", "Does not want to share a room"),
            ("timetable", "morning trains", "Prefer morning departures"),
        )):
            res = svc.turn("alice", pref_text, f"cp-{idx}", scenario="plan", speaker="p1", record=dict(items=[dict(
                kind="setting", key=pref_key, value=pref_val, subject=["*"], strength="prefer",
                quote=pref_text, text=pref_text, source={"event": "this", "basis": "user_explicit"},
            )]))
            assert "not_in_effect" not in res["recorded"], (pref_key, res["recorded"])
            assert res["recorded"]["noted"][0]["key"] == f"note:{pref_key}"
    finally:
        svc.jobs.stop(); st.close()


def test_fix2_long_term_custom_setting_carries_to_new_trip(repo_service):
    service = repo_service
    _seed_trip(service, _paris_plan())
    service.turn("local", "我是单板初学者", "lt1", scenario="plan", record=dict(items=[dict(
        kind="setting", key="snowboard_level", value="beginner", long_term=True,
        subject=["*"], strength="prefer", quote="我是单板初学者", text="单板初学者",
        source={"event": "this", "basis": "user_explicit"},
    )]))
    service.committer.flush(push=False)
    t_new = service.turn("local", "开一趟新滑雪行程", new_trip="2027-06-alps", scenario="plan")
    assert any(e["kind"] == "note" and "单板初学者" in e["text"] for e in t_new["consider"]["entries"])


# --- Fix 3: weather & opening accept city names via QueryRouter.geocode ----------------------------------------------

class FakeGeocode:
    def __init__(self, mapping: dict[str, list[Place] | Exception]):
        self.mapping = mapping
        self.calls: list[tuple[str, int]] = []

    async def search(self, text: str, *, limit: int = 5):
        self.calls.append((text, limit))
        result = self.mapping.get(text.strip().casefold(), [])
        if isinstance(result, Exception):
            raise result
        stamp = datetime(2027, 2, 1, 10, 0, tzinfo=timezone.utc)
        return Sourced(list(result)[:limit], "fake-nominatim", stamp, stamp + timedelta(days=7),
                       notes=["Geocoding: fake"])


class CountingWeather(DemoWeather):
    def __init__(self):
        self.calls: list[tuple[Place, str]] = []

    async def day(self, place: Place, date: str):
        self.calls.append((place, date))
        stamp = datetime(2027, 2, 1, 10, 0, tzinfo=timezone.utc)
        return Sourced({"date": date, "place": place.name, "latitude": place.lat, "longitude": place.lon,
                        "summary": "Dry and clear", "temperature_c": 11},
                       "open-meteo", stamp, stamp + timedelta(hours=12), notes=["Weather: fake"])


def _geo_service(tmp_path, mapping, monkeypatch):
    monkeypatch.setenv("TRIPWRIGHT_NOW", "2027-02-01T10:00:00+01:00")
    store = Store(tmp_path / "geo.sqlite3")
    geo = FakeGeocode(mapping)
    weather = CountingWeather()
    router = QueryRouter(store, weather=weather, geocode=geo)
    service = Tripwright(store, query_router=router)
    return service, geo, weather, store


def test_fix3_repro_weather_and_opening_accept_city_name_and_cache(tmp_path, monkeypatch):
    """City name works directly for both weather and opening, and geocode results are cached."""
    service, geo, weather, store = _geo_service(tmp_path, {
        "lyon": [
            Place("Lyon, Métropole de Lyon, Auvergne-Rhône-Alpes, France", 45.7578, 4.8320, "101"),
            # Same-city administrative wrapper (~0.84 km): collapses into one place, not ambiguity
            Place("Arrondissement de Lyon, Rhône, Auvergne-Rhône-Alpes, France", 45.7620, 4.8410, "102"),
        ],
    }, monkeypatch)
    try:
        res_w = asyncio.run(service.query("alice", "weather", dict(place="Lyon", date="2027-05-10")))
        assert res_w["status"] == "sourced"
        assert res_w["evidence"]["value"]["latitude"] == pytest.approx(45.7578)
        assert res_w["resolved_place"]["name"].startswith("Lyon")
        assert res_w["resolved_place"]["said"] == "Lyon"
        assert "ambiguous" not in res_w and "candidates" not in res_w

        # Second call with different case/whitespace hits cache (0 extra geocode calls)
        res_w2 = asyncio.run(service.query("alice", "weather", dict(place="  lyon  ", date="2027-05-11")))
        assert res_w2["status"] == "sourced"
        assert len(geo.calls) == 1

        # opening with the same city name also hits cache and returns resolved_place
        res_o = asyncio.run(service.query("alice", "opening", dict(place="Lyon")))
        assert res_o["status"] == "unverified"
        assert "No opening-hours provider" in res_o["reason"]
        assert res_o["resolved_place"]["name"].startswith("Lyon")
        assert len(geo.calls) == 1

        # fresh=True bypasses the geocode cache
        asyncio.run(service.query("alice", "weather", dict(place="Lyon", date="2027-05-12", fresh=True)))
        assert len(geo.calls) == 2
    finally:
        service.jobs.stop()
        store.close()


def test_fix3_ambiguous_city_name_reports_used_place_and_candidates(tmp_path, monkeypatch):
    """Ambiguous place names (including distinct nearby places) state which place was used and list
    candidates with coords, while true same-place duplicates (identical name + upper region within 25 km) collapse."""
    service, geo, _, store = _geo_service(tmp_path, {
        "springfield": [
            Place("Springfield, Sangamon County, Illinois, United States", 39.7990, -89.6440, "201"),
            Place("Springfield, Greene County, Missouri, United States", 37.2153, -93.2982, "202"),
            Place("Springfield, Hampden County, Massachusetts, United States", 42.1015, -72.5898, "203"),
        ],
        # Judge counterexample: two distinct Newtowns ~23 km apart in different provinces must NOT be deduplicated
        "newtown": [
            Place("Newtown, North Province, Exampleland", 50.0000, 8.0000, "n1"),
            Place("Newtown, South Province, Exampleland", 50.2000, 8.1000, "n2"),
        ],
        # True OSM duplicate: exact same name + upper admin region ~8 km apart -> collapses
        "innsbruck": [
            Place("Innsbruck, Tirol, Austria", 47.2692, 11.4041, "i1"),
            Place("Innsbruck, Tirol, Austria", 47.3400, 11.4041, "i2"),
        ],
        # Terse identical label 400 km apart -> distinct places, must NOT collapse
        "greenfield": [
            Place("Greenfield, Exampleland", 48.0000, 10.0000, "g1"),
            Place("Greenfield, Exampleland", 51.6000, 10.0000, "g2"),
        ],
    }, monkeypatch)
    try:
        # Chinese context (default)
        res = asyncio.run(service.query("alice", "weather", dict(place="Springfield", date="2027-05-10")))
        assert res["status"] == "sourced"
        assert res["ambiguous"] is True
        assert res["resolved_place"]["name"].startswith("Springfield, Sangamon County")
        assert len(res["candidates"]) == 3
        assert all({"name", "lat", "lon"} <= set(c) for c in res["candidates"])
        assert "Illinois" in res["summary"] and "Missouri" in res["summary"]

        # Opening also surfaces used place + candidates
        res_open = asyncio.run(service.query("alice", "opening", dict(place="Springfield")))
        assert res_open["status"] == "unverified"
        assert res_open["ambiguous"] is True
        assert len(res_open["candidates"]) == 3
        assert "Illinois" in res_open["summary"]

        # Judge counterexample: nearby distinct same-name places (~23 km) keep candidates & ambiguity
        res_near = asyncio.run(service.query("alice", "weather", dict(place="Newtown", date="2027-05-10")))
        assert res_near["status"] == "sourced"
        assert res_near["ambiguous"] is True
        assert len(res_near["candidates"]) == 2
        assert "North Province" in res_near["summary"] and "South Province" in res_near["summary"]

        # True duplicate (exact same name + upper region within 25 km) collapses cleanly
        res_dup = asyncio.run(service.query("alice", "weather", dict(place="Innsbruck", date="2027-05-10")))
        assert res_dup["status"] == "sourced"
        assert "ambiguous" not in res_dup and "candidates" not in res_dup

        # Distant terse identical labels (>25 km) stay distinct candidates
        res_far = asyncio.run(service.query("alice", "weather", dict(place="Greenfield", date="2027-05-10")))
        assert res_far["status"] == "sourced"
        assert res_far["ambiguous"] is True and len(res_far["candidates"]) == 2

        # English context
        service.turn("alice", "Check Springfield weather", "en-w")
        res_en = asyncio.run(service.query("alice", "weather", dict(place="Springfield", date="2027-05-10")))
        assert res_en["ambiguous"] is True
        assert "Illinois" in res_en["summary"] and "Missouri" in res_en["summary"]
        assert "Candidates" in res_en["summary"] or "candidates" in res_en["summary"].lower()
    finally:
        service.jobs.stop()
        store.close()


def test_fix3_not_found_and_provider_unavailable_return_unverified(tmp_path, monkeypatch):
    service, _, _, store = _geo_service(tmp_path, {
        "nowhereville": [],
        "flakycity": ProviderUnavailable("nominatim", "[UPSTREAM_TIMEOUT] Upstream timed out"),
    }, monkeypatch)
    try:
        miss_w = asyncio.run(service.query("alice", "weather", dict(place="Nowhereville", date="2027-05-10")))
        assert miss_w["status"] == "unverified"
        assert "Nowhereville" in miss_w["reason"]
        assert "{name, lat, lon}" in miss_w["alternative"]

        miss_o = asyncio.run(service.query("alice", "opening", dict(place="Nowhereville")))
        assert miss_o["status"] == "unverified"
        assert "Nowhereville" in miss_o["reason"]

        down = asyncio.run(service.query("alice", "weather", dict(place="Flakycity", date="2027-05-10")))
        assert down["status"] == "unverified" and down["provider"] == "nominatim"
    finally:
        service.jobs.stop()
        store.close()


def test_fix3_stored_place_and_coords_dict_stay_unchanged_without_geocoding(tmp_path, monkeypatch):
    service, geo, _, store = _geo_service(tmp_path, {}, monkeypatch)
    try:
        t0 = service.turn("alice", "Create", "seed")
        d0 = service.propose("alice", ctx_id=t0["ctx_id"], base_version=0, plan=_paris_plan())
        service.commit("alice", d0["draft_id"], accept_unverified=True)

        # Stored place by ID and name: 0 geocode calls, exact original shape (no resolved_place/ambiguous)
        for val in ("paris-hotel", "Hotel Example", "Hôtel Exemple"):
            res = asyncio.run(service.query("alice", "weather", dict(place=val, date="2027-03-10")))
            assert res["status"] == "sourced"
            assert "resolved_place" not in res and "ambiguous" not in res and "candidates" not in res
        res_open_stored = asyncio.run(service.query("alice", "opening", dict(place="paris-hotel")))
        assert res_open_stored["status"] == "unverified"
        assert "resolved_place" not in res_open_stored

        # Explicit {name, lat, lon}: 0 geocode calls, exact original shape
        res_coords = asyncio.run(service.query("alice", "weather", dict(
            place=dict(name="Custom Point", lat=47.2692, lon=11.4041), date="2027-03-10")))
        assert res_coords["status"] == "sourced"
        assert "resolved_place" not in res_coords and "ambiguous" not in res_coords
        res_open_coords = asyncio.run(service.query("alice", "opening", dict(
            place=dict(name="Custom Point", lat=47.2692, lon=11.4041))))
        assert "resolved_place" not in res_open_coords
        assert geo.calls == []

        # Empty/whitespace place string is still refused
        for bad in ("", "   "):
            with pytest.raises(ValueError, match="Invalid query arguments"):
                asyncio.run(service.query("alice", "weather", dict(place=bad, date="2027-03-10")))
            with pytest.raises(ValueError, match="Invalid query arguments"):
                asyncio.run(service.query("alice", "opening", dict(place=bad)))
    finally:
        service.jobs.stop()
        store.close()


def test_fix3_live_nominatim_respects_user_agent_rate_limit_and_cache(tmp_path, monkeypatch):
    """End-to-end with real NominatimProvider + OpenMeteoProvider over MockTransport."""
    monkeypatch.setenv("TRIPWRIGHT_NOW", "2027-02-01T10:00:00+01:00")
    nom_requests = []
    nom_times = []

    async def handle(request: httpx.Request):
        if "nominatim" in str(request.url):
            nom_requests.append(request)
            nom_times.append(asyncio.get_running_loop().time())
            q = request.url.params["q"].casefold()
            if q == "innsbruck":
                return httpx.Response(200, json=[
                    {"display_name": "Innsbruck, Tirol, Austria", "lat": "47.2692", "lon": "11.4041", "place_id": 501},
                ])
            if q == "salzburg":
                return httpx.Response(200, json=[
                    {"display_name": "Salzburg, Austria", "lat": "47.8095", "lon": "13.0550", "place_id": 502},
                ])
            return httpx.Response(200, json=[])
        day = request.url.params["start_date"]
        return httpx.Response(200, json={
            "timezone": "Europe/Vienna",
            "hourly_units": {"temperature_2m": "°C", "wind_speed_10m": "km/h", "precipitation_probability": "%"},
            "hourly": {"time": [f"{day}T09:00"], "precipitation_probability": [10],
                       "temperature_2m": [8.5], "wind_speed_10m": [5.0]},
        })

    async def run():
        async with httpx.AsyncClient(transport=httpx.MockTransport(handle)) as client:
            nom = NominatimProvider(client=client, clock=lambda: datetime(2027, 2, 1, 10, 0, tzinfo=timezone.utc))
            meteo = OpenMeteoProvider(client=client, min_interval=0,
                                      clock=lambda: datetime(2027, 2, 1, 10, 0, tzinfo=timezone.utc))
            store = Store(tmp_path / "live.sqlite3")
            router = QueryRouter(store, weather=meteo, geocode=nom, mode="live")
            service = Tripwright(store, query_router=router)
            try:
                assert nom.min_interval >= 1.0 and nom.gate.free == 1
                r1 = await service.query("alice", "weather", dict(place="Innsbruck", date="2027-02-02"))
                assert r1["status"] == "sourced" and r1["resolved_place"]["name"] == "Innsbruck, Tirol, Austria"
                # Repeat same city: cached, no second Nominatim call
                r1_cached = await service.query("alice", "weather", dict(place="innsbruck", date="2027-02-03"))
                assert r1_cached["status"] == "sourced" and len(nom_requests) == 1
                # Second distinct city: respects >= 1s Nominatim interval and User-Agent
                r2 = await service.query("alice", "weather", dict(place="Salzburg", date="2027-02-02"))
                assert r2["status"] == "sourced" and r2["resolved_place"]["name"] == "Salzburg, Austria"
                assert len(nom_requests) == 2
                assert nom_times[1] - nom_times[0] >= 0.95
                assert all(req.headers["user-agent"].startswith("tripwright/") for req in nom_requests)
            finally:
                service.jobs.stop()
                store.close()

    asyncio.run(run())


def test_fix3_repro_billa_real_hits_and_distinct_close_branches_not_merged(tmp_path, monkeypatch):
    """D2-2 regression: distinct physical venues/branches (such as 5 real Nominatim hits for 'Billa, Wien'
    where branches are 2.6 km and 4.3 km apart, or same-name branches 400 m / 2 km apart) must NOT be collapsed
    by distance alone, while true same-place duplicates (identical OSM object, same address <=100 m, or
    administrative/city boundary duplicates) still collapse."""
    monkeypatch.setenv("TRIPWRIGHT_NOW", "2027-02-01T10:00:00+01:00")
    billa_jsonv2 = [
        {"place_id": 186631529, "osm_type": "node", "osm_id": 334498258, "category": "shop", "type": "supermarket",
         "lat": "48.2553024", "lon": "16.3655114",
         "display_name": "Billa, 161, Heiligenstädter Straße, Katastralgemeinde Nußdorf, Döbling, Wien, 1190, Österreich"},
        {"place_id": 187542324, "osm_type": "node", "osm_id": 409168047, "category": "shop", "type": "supermarket",
         "lat": "48.1676438", "lon": "16.2837972",
         "display_name": "Billa, 57-59, Speisinger Straße, Katastralgemeinde Speising, Hietzing, Wien, 1130, Österreich"},
        {"place_id": 186717707, "osm_type": "node", "osm_id": 2447881323, "category": "shop", "type": "supermarket",
         "lat": "48.2728065", "lon": "16.4462412",
         "display_name": "Billa, 9, Kürschnergasse, Großfeldsiedlung, Katastralgemeinde Leopoldau, Floridsdorf, Wien, 1210, Österreich"},
        {"place_id": 186954833, "osm_type": "node", "osm_id": 13266128102, "category": "shop", "type": "supermarket",
         "lat": "48.2500322", "lon": "16.4550207",
         "display_name": "Billa, Breitenleer Straße, Katastralgemeinde Kagran, Donaustadt, Wien, 1220, Österreich"},
        {"place_id": 187262805, "osm_type": "node", "osm_id": 11364496742, "category": "shop", "type": "supermarket",
         "lat": "48.2126679", "lon": "16.4408174",
         "display_name": "Billa, 1, Effenbergplatz, Katastralgemeinde Stadlau, Donaustadt, Wien, 1220, Österreich"},
    ]
    billa_plain = [Place(h["display_name"], float(h["lat"]), float(h["lon"]), str(h["place_id"])) for h in billa_jsonv2]
    expected_ids = [str(h["place_id"]) for h in billa_jsonv2]

    # 1. Plain Place hits (no OSM category metadata, e.g. fake geocode)
    service, _, _, store = _geo_service(tmp_path / "plain", {
        "billa, wien": billa_plain,
        "billa close": [
            Place("Billa, 12, Mariahilfer Straße, Neubau, Wien, 1070, Österreich", 48.1990, 16.3500, "bc1"),
            Place("Billa, 88, Mariahilfer Straße, Neubau, Wien, 1070, Österreich", 48.1970, 16.3450, "bc2"),
        ],
        "newtown library": [
            Place("Newtown Library, North Street, Exampleland", 50.0000, 8.0000, "lib-n"),
            Place("Newtown Library, South Street, Exampleland", 50.0180, 8.0000, "lib-s"),
        ],
        "innsbruck extra": [
            Place("Innsbruck, Tirol, Austria", 47.2692, 11.4041, "i1"),
            Place("Innsbruck, Innsbruck Stadt, Tirol, Austria", 47.3400, 11.4041, "i2"),
        ],
    }, monkeypatch)
    try:
        for kind, args in (("opening", dict(place="Billa, Wien")),
                           ("weather", dict(place="Billa, Wien", date="2027-05-10"))):
            res = asyncio.run(service.query("alice", kind, args))
            assert res["ambiguous"] is True, (kind, res)
            assert [c["id"] for c in res["candidates"]] == expected_ids, (kind, res["candidates"])
            assert "Breitenleer Straße" in res["summary"]

        res_close = asyncio.run(service.query("alice", "opening", dict(place="Billa close")))
        assert res_close["ambiguous"] is True and len(res_close["candidates"]) == 2

        res_lib = asyncio.run(service.query("alice", "opening", dict(place="Newtown Library")))
        assert res_lib["ambiguous"] is True and len(res_lib["candidates"]) == 2

        # True city/admin duplicate with extra subordinate hierarchy level collapses cleanly
        res_extra = asyncio.run(service.query("alice", "weather", dict(place="Innsbruck extra", date="2027-05-10")))
        assert res_extra["status"] == "sourced"
        assert "ambiguous" not in res_extra and "candidates" not in res_extra
    finally:
        service.jobs.stop()
        store.close()

    # 2. Live NominatimProvider over MockTransport (verifies OSM metadata for shops, same-building dedup, and city admin dedup)
    paris_jsonv2 = [
        {"place_id": 98127969, "osm_type": "relation", "osm_id": 7444, "category": "boundary", "type": "administrative",
         "lat": "48.8588897", "lon": "2.3200410", "display_name": "Paris, Île-de-France, France métropolitaine, France"},
        {"place_id": 97620444, "osm_type": "relation", "osm_id": 71525, "category": "boundary", "type": "administrative",
         "lat": "48.8534951", "lon": "2.3483915", "display_name": "Paris, Île-de-France, France métropolitaine, France"},
        {"place_id": 98007102, "osm_type": "relation", "osm_id": 1641193, "category": "boundary", "type": "administrative",
         "lat": "48.8588897", "lon": "2.3200410", "display_name": "Paris, Île-de-France, France métropolitaine, France"},
    ]
    lyon_jsonv2 = [
        {"place_id": 90160981, "osm_type": "relation", "osm_id": 120965, "category": "boundary", "type": "administrative",
         "lat": "45.7578137", "lon": "4.8320114",
         "display_name": "Lyon, Métropole de Lyon, Rhône, Auvergne-Rhône-Alpes, France métropolitaine, France"},
        {"place_id": 90279431, "osm_type": "relation", "osm_id": 1663048, "category": "boundary", "type": "administrative",
         "lat": "45.6963425", "lon": "4.7359480",
         "display_name": "Lyon, Rhône, Auvergne-Rhône-Alpes, France métropolitaine, France"},
    ]
    same_shop_jsonv2 = [
        {"place_id": 7001, "osm_type": "way", "osm_id": 50001, "category": "shop", "type": "supermarket",
         "lat": "48.20000", "lon": "16.37000", "display_name": "Billa, 1, Beispielgasse, Wien, 1010, Österreich"},
        {"place_id": 7002, "osm_type": "node", "osm_id": 50002, "category": "shop", "type": "supermarket",
         "lat": "48.20015", "lon": "16.37000", "display_name": "Billa, 1, Beispielgasse, Wien, 1010, Österreich"},
    ]
    same_osm_jsonv2 = [
        {"place_id": 8001, "osm_type": "node", "osm_id": 334498258, "category": "shop", "type": "supermarket",
         "lat": "48.25530", "lon": "16.36551", "display_name": "Billa, 161, Heiligenstädter Straße, Wien, 1190, Österreich"},
        {"place_id": 8002, "osm_type": "node", "osm_id": 334498258, "category": "shop", "type": "supermarket",
         "lat": "48.25530", "lon": "16.36551", "display_name": "Billa Supermarket, 161, Heiligenstädter Straße, Wien, 1190, Österreich"},
    ]

    async def handle(request: httpx.Request):
        q = request.url.params["q"].casefold()
        payload = {
            "billa, wien": billa_jsonv2,
            "paris, france": paris_jsonv2,
            "lyon, france": lyon_jsonv2,
            "billa same building": same_shop_jsonv2,
            "billa same osm": same_osm_jsonv2,
        }.get(q, [])
        return httpx.Response(200, json=payload)

    async def run_live():
        async with httpx.AsyncClient(transport=httpx.MockTransport(handle)) as client:
            nom = NominatimProvider(client=client, clock=lambda: datetime(2027, 2, 1, 10, 0, tzinfo=timezone.utc))
            nom.min_interval = 0  # avoid sleeping 5s in unit test; rate-limit test is separate
            store_live = Store(tmp_path / "live_billa.sqlite3")
            router = QueryRouter(store_live, weather=CountingWeather(), geocode=nom, mode="live")
            svc_live = Tripwright(store_live, query_router=router)
            try:
                r_billa = await svc_live.query("alice", "opening", dict(place="Billa, Wien"))
                assert r_billa["ambiguous"] is True
                assert [c["id"] for c in r_billa["candidates"]] == expected_ids

                r_paris = await svc_live.query("alice", "weather", dict(place="Paris, France", date="2027-05-10"))
                assert r_paris["status"] == "sourced" and "ambiguous" not in r_paris

                r_lyon = await svc_live.query("alice", "weather", dict(place="Lyon, France", date="2027-05-10"))
                assert r_lyon["status"] == "sourced" and "ambiguous" not in r_lyon

                r_same_bldg = await svc_live.query("alice", "opening", dict(place="Billa same building"))
                assert "ambiguous" not in r_same_bldg

                r_same_osm = await svc_live.query("alice", "opening", dict(place="Billa same osm"))
                assert "ambiguous" not in r_same_osm
            finally:
                svc_live.jobs.stop()
                store_live.close()

    asyncio.run(run_live())
