from __future__ import annotations

import re
import tomllib

import pytest

from tripwright.guidance import GuidanceRouter, PackValidationError, TopicTracker, load_pack, validate_pack
from tripwright.guidance.pack import default_pack_path, load_hot_pack


NATIVE = {
    "m1_non_user_silence": "service.py:NON_USER_LEAD",
    "m3_verify_todo_route": "verify_ledger.py:verify_todo_guide",
    "m4_propose_verify_triage": "verify_ledger.py:scan_plan_unverified",
    "m5_calm_reminder_say": "consider.py:format_calm_reminder",
    "m5_calm_reminder_guard": "consider.py:CALM_STYLE_RULE",
}


@pytest.fixture(scope="module")
def pack():
    return load_pack(default_pack_path())


def test_default_ownership_and_scan_authority(pack):
    assert len(pack.cards) == 10
    assert len(pack.topic_tracker.clusters) == 5
    assert {c.id: c.native_source for c in pack.cards if c.native_owned} == NATIVE
    for card in pack.cards:
        assert card.native_owned is (card.id in NATIVE)
        assert card.native_source == NATIVE.get(card.id)
    raw = tomllib.loads(default_pack_path().read_text(encoding="utf-8"))
    assert raw["guards"]["unverified_scan_authority"] == pack.guards.unverified_scan_authority == "verify_ledger.py"


def test_reference_pattern_matches_runtime_markers(pack):
    from tripwright.verify_ledger import UNVERIFIED_RE

    fallback = re.compile(pack.guards.unverified_scan_regex, re.IGNORECASE)
    for note in ("已核", "已核票价，时间未核", "没核", "待核", "UNCHECKED", "unverified", "unverifiedly"):
        assert bool(fallback.search(note)) == bool(UNVERIFIED_RE.search(note))


@pytest.mark.parametrize("moment, signals, expected", [
    ("turn.system", {"from_user": False}, ["m1_non_user_silence"]),
    ("turn.opening", {"from_user": True}, ["m2_first_part_style"]),
    ("turn.verify_todo", {"verify_todo_count": 1}, ["m3_verify_todo_route"]),
    ("propose.after_check", {"unverified_scanned": 1}, ["m4_propose_verify_triage"]),
    ("turn.ask", {"ask_count": 1}, ["m5_calm_reminder_say", "m5_calm_reminder_guard"]),
    ("turn.page_cue", {"topic_cue_action": "create"}, ["m6_page_cue_create"]),
    ("turn.page_cue", {"topic_cue_action": "update"}, ["m6_page_cue_update"]),
    ("commit.after_publish", {"subpages_changed": 1}, ["m7_commit_page_say"]),
    ("commit.closing", {"unverified_remaining": 1}, ["m8_closing_check"]),
])
def test_host_can_skip_native_cards_without_recording_delivery(pack, moment, signals, expected):
    router = GuidanceRouter(pack)
    args = (moment, "turn_only", signals, "zh", 1)
    filtered = router.evaluate(*args, skip_native_owned=True)
    assert [c.id for c in filtered.cards] == [key for key in expected if key not in NATIVE]
    if not filtered.cards:
        assert not (filtered.slots or filtered.role_refs or filtered.telemetry_events or router.history or router.stats())
    regular = GuidanceRouter(pack).evaluate(*args)
    assert [c.id for c in regular.cards] == expected
    assert GuidanceRouter(pack).evaluate(*args, skip_native_owned=False).cards == regular.cards


def test_legacy_pack_and_custom_overlay(tmp_path):
    path = tmp_path / "legacy.toml"
    lines = default_pack_path().read_text(encoding="utf-8").splitlines()
    legacy = "\n".join(line for line in lines if not line.startswith(("native_", "unverified_scan_authority")))
    path.write_text(legacy, encoding="utf-8")
    pack = load_pack(path)
    assert pack.guards.unverified_scan_authority == "verify_ledger.py"
    assert all(c.native_owned is False and c.native_source is None for c in pack.cards)
    path.write_text(legacy.replace("[guards]", '[guards]\nunverified_scan_authority = "host"'), encoding="utf-8")
    overlay = tmp_path / "overlay.toml"
    overlay.write_text('''[[card]]
id = "m5_calm_reminder_say"
domain = "reminder"
moment = "turn.ask"
slot = "turn.ask[].say"
when = "ask_count > 0"
max_chars = 100
follow_signal = "none"
vars = ["what"]
template_zh = "提示：{what}"
template_en = "Custom: {what}"
''', encoding="utf-8")
    merged = load_hot_pack(path, overlay)
    assert merged.guards.unverified_scan_authority == "host"
    result = GuidanceRouter(merged).evaluate("turn.ask", "turn_only", {"ask_count": 1, "what": "A"}, "en", 1,
                                             skip_native_owned=True)
    assert result.slots["turn.ask[].say"] == "Custom: A"


@pytest.mark.parametrize("key, value", [("native_owned", "false"), ("native_source", 1), ("unverified_scan_authority", False)])
def test_invalid_metadata(key, value):
    raw = tomllib.loads(default_pack_path().read_text(encoding="utf-8"))
    table = raw["guards"] if key == "unverified_scan_authority" else raw["card"][0]
    table[key] = value
    with pytest.raises(PackValidationError, match=key):
        validate_pack(raw)


@pytest.mark.parametrize("lang", ["zh", "en"])
@pytest.mark.parametrize("missing", [
    (), ("source",), ("fetched_at",), ("source", "fetched_at"), ("default_choice",), ("deadline_clause",),
    ("source", "default_choice", "deadline_clause"), ("source", "fetched_at", "default_choice", "deadline_clause"),
])
@pytest.mark.parametrize("empty", [None, " \t "])
def test_calm_reminder_optional_clauses(pack, lang, missing, empty):
    en = lang == "en"
    deadline = ", deadline 12:00" if en else "，截止 12:00"
    signals = dict(ask_count=1, what="A", price="EUR 30", source="Site", fetched_at="09:00",
                   default_choice="B", deadline_clause=deadline)
    for key in missing:
        if empty is None:
            del signals[key]
        else:
            signals[key] = empty
    result = GuidanceRouter(pack).evaluate("turn.ask", "turn_only", signals, lang, 1)
    text = result.slots["turn.ask[].say"]
    assert not re.search(r"[（(]\s*[，,）)]|[，,]\s*[）)]|“\s*”|'\s*'|\s{2,}|\t", text)
    assert ("Site" in text) == ("source" not in missing)
    assert (("checked 09:00" if en else "09:00 查") in text) == ("fetched_at" not in missing)
    assert (deadline in text) == ("deadline_clause" not in missing)
    assert (("'B'" if en else "“B”") in text) == ("default_choice" not in missing)
    ending = pack.guards.required_calm_ending_en if en else pack.guards.required_calm_ending_zh + "。"
    forbidden = pack.guards.forbidden_urging_words_en if en else pack.guards.forbidden_urging_words_zh
    assert text.casefold().endswith(ending.casefold())
    assert all(word.casefold() not in text.casefold() for word in forbidden)
    if not missing:
        card = next(c for c in pack.cards if c.id == "m5_calm_reminder_say")
        assert text == (card.template_en if en else card.template_zh).format(**signals)


@pytest.mark.parametrize("lang", ["zh", "en"])
def test_reminder_render_limit(pack, lang):
    card = next(c for c in pack.cards if c.id == "m5_calm_reminder_say")
    result = GuidanceRouter(pack).evaluate("turn.ask", "turn_only", {"ask_count": 1, "what": "x" * 700}, lang, 1)
    text = result.slots[card.slot]
    assert len(text) <= (card.max_chars_en if lang == "en" else card.max_chars)
    ending = pack.guards.required_calm_ending_en if lang == "en" else pack.guards.required_calm_ending_zh + "。"
    assert text.casefold().endswith(ending.casefold())


def test_preformatted_deadline_and_literal_source(pack):
    signals = dict(ask_count=1, what="Ticket", source="{Site}", deadline_clause=" until noon")
    result = GuidanceRouter(pack).evaluate("turn.ask", "turn_only", signals, "en", 1)
    assert "Ticket ({Site}) until noon." in result.slots["turn.ask[].say"]


@pytest.mark.parametrize("topic, zh, en", [
    ("budget_calc", "多少钱 一共多少 费用 开销 总费用", ["how much", "cost"]),
    ("pass_compare", "交通卡 城市卡 套票 周票 月票 季票 缆车票", ["city pass", "transit pass", "lift pass"]),
    ("stay_route_compare", "住哪个区 订哪家酒店 住处 青旅 换乘方案 怎么走划算 火车还是大巴 坐火车还是飞",
     ["which hotel", "train vs bus", "train vs flight"]),
    ("gear_compare", "租车 装备租赁 租借", ["car rental"]),
])
def test_everyday_topic_keywords(pack, topic, zh, en):
    cluster = next(c for c in pack.topic_tracker.clusters if c.topic_key == topic)
    for words, configured in ((zh.split(), cluster.keywords_zh), (en, cluster.keywords_en)):
        assert len(set(configured)) == len(configured)
        for word in words:
            assert word in configured
            tracker = TopicTracker(pack.topic_tracker)
            assert tracker.observe("owner", "trip", word, 1) is None
            cue = tracker.observe("owner", "trip", word, 2)
            assert cue is not None and cue.topic_key == topic, word
