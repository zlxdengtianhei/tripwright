from __future__ import annotations

import copy

import pytest

from tripwright.guidance import GuidanceRouter, PackValidationError, TopicTracker, load_pack, validate_pack


def meta(**overrides):
    data = {
        "schema_version": "1.0",
        "pack_id": "tripwright.test",
        "pack_version": "2026-12-17.test",
        "owner": "test",
        "max_dynamic_chars_per_turn": 600,
        "max_cards_per_turn": 2,
        "default_cooldown_turns": 5,
    }
    data.update(overrides)
    return data


def card(card_id="ok_card", **overrides):
    data = {
        "id": card_id,
        "domain": "system",
        "moment": ["turn.system"],
        "slot": "turn.next",
        "scope": "turn_only",
        "priority": 10,
        "when": "true",
        "max_chars": 100,
        "cooldown_turns": 0,
        "follow_signal": "none",
        "vars": [],
        "template_zh": "OK",
        "template_en": "OK",
    }
    data.update(overrides)
    return data


def raw_pack(cards=None, **overrides):
    data = {"meta": meta(), "card": cards if cards is not None else [card()]}
    data.update(overrides)
    return data


def test_default_pack_loads_positive():
    pack = load_pack("src/tripwright/guidance/packs/default.toml")
    assert len(pack.cards) == 10
    assert len(pack.topic_tracker.clusters) >= 5
    assert "outdoor_climbing" in {cluster.topic_key for cluster in pack.topic_tracker.clusters}
    assert pack.meta.max_dynamic_chars_per_turn <= 600
    assert pack.meta.max_cards_per_turn <= 2


@pytest.mark.parametrize(
    "mutate, needle",
    [
        (lambda raw: raw["card"][0].update(when="from_user()"), "not allowed"),
        (lambda raw: raw["card"][0].update(template_zh="hello {undeclared}"), "undeclared"),
        (lambda raw: raw["card"][0].update(template_zh="x" * 20, max_chars=5), "over limit"),
        (lambda raw: raw["card"][0].update(moment=["turn.unknown"]), "unknown moment"),
        (lambda raw: raw.update(card=[raw["card"][0], copy.deepcopy(raw["card"][0])]), "duplicate card id"),
        (lambda raw: raw["card"][0].update(when="from_user + 1 == 2"), "not allowed"),
        (lambda raw: raw["card"][0].update(slot="guidance.cards"), "not valid"),
    ],
)
def test_negative_pack_mutations_are_rejected(mutate, needle):
    raw = raw_pack()
    mutate(raw)
    with pytest.raises(PackValidationError) as caught:
        validate_pack(raw)
    assert needle in str(caught.value)


def test_bad_toml_is_rejected(tmp_path):
    path = tmp_path / "bad.toml"
    path.write_text("[meta\nschema_version = ", encoding="utf-8")
    with pytest.raises(PackValidationError) as caught:
        load_pack(path)
    assert "invalid TOML" in str(caught.value)


def test_topic_tracker_sqlite_restart_silence_cooldown_and_created_page(tmp_path):
    pack = load_pack("src/tripwright/guidance/packs/default.toml")
    path = tmp_path / "state.sqlite"
    tracker = TopicTracker(pack.topic_tracker, path)

    assert tracker.observe("owner", "trip", "缆车几点关？", 1, option_count=1) is None
    assert tracker.observe("owner", "trip", "我想看租雪具", 2, option_count=2) is None
    cue = tracker.observe("owner", "trip", "租雪具这两家店多少钱", 3, option_count=2)
    assert cue is not None
    assert cue.action == "create"
    assert cue.topic_key == "gear_compare"

    restarted = TopicTracker(pack.topic_tracker, path)
    assert restarted.state("owner", "trip", "gear_compare").hits == 2
    assert restarted.observe("owner", "trip", "租雪具价格再确认一下", 4, option_count=2) is None

    restarted.mark_page_created("owner", "trip", "gear_compare")
    assert restarted.observe("owner", "trip", "租雪具价格再确认一下", 10, option_count=2) is None


def test_topic_tracker_existing_slug_update_action(tmp_path):
    pack = load_pack("src/tripwright/guidance/packs/default.toml")
    tracker = TopicTracker(pack.topic_tracker, tmp_path / "state.sqlite")
    tracker.observe("owner", "trip2", "租雪具两家店", 1, option_count=2)
    cue = tracker.observe(
        "owner",
        "trip2",
        "租雪具两家店价格",
        2,
        option_count=2,
        existing_pages={"gear-compare": "https://example.test/trip/gear-compare.html"},
    )
    assert cue is not None
    assert cue.action == "update"
    assert cue.existing_url.endswith("gear-compare.html")


def dynamic_pack():
    def text(n):
        return "x" * n

    cards = [
        card("dyn_first", moment=["turn.verify_todo"], slot="guidance.cards", priority=1, max_chars=500, template_zh=text(350), template_en=text(350)),
        card("dyn_second", moment=["turn.verify_todo"], slot="guidance.cards", priority=2, max_chars=500, template_zh=text(350), template_en=text(350)),
        card("dyn_third", moment=["turn.verify_todo"], slot="guidance.cards", priority=3, max_chars=500, template_zh=text(200), template_en=text(200)),
    ]
    return validate_pack(raw_pack(cards=cards))


def test_guidance_router_dynamic_cards_600_char_cap_and_priority_order():
    router = GuidanceRouter(dynamic_pack())
    dispatch = router.evaluate(
        "turn.verify_todo",
        "turn_only",
        {"verify_todo_count": 1, "owner": "o", "session_id": "s"},
        "zh",
        1,
        {},
    )
    ids = [item.id for item in dispatch.cards]
    assert ids == ["dyn_first", "dyn_third"]
    total = sum(item.chars for item in dispatch.cards if item.slot == "guidance.cards")
    assert total <= 600
    assert len(dispatch.slots["guidance.cards"]) == 2


def test_guidance_router_reverse_silence_cooldown_and_attribution():
    pack = load_pack("src/tripwright/guidance/packs/default.toml")
    router = GuidanceRouter(pack)
    signals = {
        "topic_cue_action": "create",
        "hits": 2,
        "topic_key": "gear_compare",
        "topic_label": "装备与雪具租赁比价",
        "fare_n": 0,
        "slug": "gear-compare",
        "kind": "compare",
        "zh": "装备与雪具租赁比价",
        "en": "Gear Rental Comparison",
        "existing_url": "",
        "owner": "o",
        "trip_id": "t",
        "session_id": "s",
    }
    history = {}
    first = router.evaluate("turn.page_cue", "trip_local", signals, "zh", 2, history)
    assert "turn.page_cue.text" in first.slots
    assert first.cards[0].id == "m6_page_cue_create"
    assert len(first.slots["turn.page_cue.text"]) <= 280

    assert router.evaluate("turn.page_cue", "trip_local", signals, "zh", 3, history).cards == ()
    again = router.evaluate("turn.page_cue", "trip_local", signals, "zh", 7, history)
    assert again.cards

    silent_signals = dict(signals, topic_cue_action="none")
    assert router.evaluate("turn.page_cue", "trip_local", silent_signals, "zh", 8, {}).cards == ()

    assert router.record_follow("o", "s", "propose", {"canvases": [{"slug": "gear-compare"}]}) >= 1
    stat = next(row for row in router.stats() if row.card_id == "m6_page_cue_create")
    assert stat.followed >= 1



def test_forbidden_urging_word_in_rule_text_is_rejected_but_quoted_prohibition_is_allowed():
    raw = raw_pack(cards=[card(
        "reminder_rule",
        domain="reminder",
        moment=["turn.ask"],
        slot="turn.ask[].style_rule",
        template_zh="请尽快提醒用户",
        template_en="Keep it calm",
    )], guards={"forbidden_urging_words_zh": ["尽快"], "forbidden_urging_words_en": []})
    with pytest.raises(PackValidationError):
        validate_pack(raw)

    raw = raw_pack(cards=[card(
        "reminder_rule",
        domain="reminder",
        moment=["turn.ask"],
        slot="turn.ask[].style_rule",
        template_zh="禁加“尽快”等催促词",
        template_en="Keep it calm",
    )], guards={"forbidden_urging_words_zh": ["尽快"], "forbidden_urging_words_en": []})
    assert validate_pack(raw).cards[0].id == "reminder_rule"

def test_role_doc_channel_uses_state_role_provider():
    calls = []

    def provider(role_ref, lang):
        calls.append((role_ref, lang))
        return {"text": "long role document"}

    pack = load_pack("src/tripwright/guidance/packs/default.toml")
    router = GuidanceRouter(pack, role_provider=provider)
    doc = router.get_role_doc("pages", "en")
    assert calls == [("tripwright-main/pages.md", "en")]
    assert doc["state_call"] == 'state(view="role", role="tripwright-main/pages.md")'
    assert "long role document" in doc["text"]


def test_topic_tracker_repeated_bare_topic_mentions_cue_but_single_question_stays_silent(tmp_path):
    pack = load_pack("src/tripwright/guidance/packs/default.toml")
    tracker = TopicTracker(pack.topic_tracker, tmp_path / "state.sqlite")
    assert tracker.observe("owner", "bare", "租雪具", 1) is None
    cue = tracker.observe("owner", "bare", "租雪具", 2)
    assert cue is not None
    assert cue.topic_key == "gear_compare"


def test_topic_tracker_rolling_window_expires_old_hits(tmp_path):
    pack = load_pack("src/tripwright/guidance/packs/default.toml")
    tracker = TopicTracker(pack.topic_tracker, tmp_path / "state.sqlite")
    assert tracker.observe("owner", "window", "租雪具", 1) is None
    assert tracker.observe("owner", "window", "租雪具", 1 + pack.topic_tracker.window_turns) is None


def test_follow_attribution_expires_after_three_tool_calls():
    pack = load_pack("src/tripwright/guidance/packs/default.toml")
    router = GuidanceRouter(pack)
    signals = {
        "topic_cue_action": "create",
        "hits": 2,
        "topic_key": "gear_compare",
        "topic_label": "装备与雪具租赁比价",
        "fare_n": 0,
        "slug": "gear-compare",
        "kind": "compare",
        "zh": "装备与雪具租赁比价",
        "en": "Gear Rental Comparison",
        "existing_url": "",
        "owner": "o",
        "trip_id": "t",
        "session_id": "s",
    }
    router.evaluate("turn.page_cue", "trip_local", signals, "zh", 2, {})
    for _ in range(4):
        router.record_follow("o", "s", "unrelated", {})
    assert router.record_follow("o", "s", "propose", {"canvases": []}) == 0


def test_environment_overlay_replaces_one_card_by_id(tmp_path, monkeypatch):
    overlay = tmp_path / "overlay.toml"
    overlay.write_text(
        """
[[card]]
id = "m1_non_user_silence"
domain = "system"
moment = ["turn.system"]
slot = "turn.next"
scope = "turn_only"
priority = 1
when = "not from_user"
max_chars = 80
cooldown_turns = 0
follow_signal = "none"
vars = []
template_zh = "覆盖卡"
template_en = "override"
""".strip(),
        encoding="utf-8",
    )
    monkeypatch.setenv("TRIPWRIGHT_GUIDANCE_PACK", str(overlay))
    pack = load_pack()
    assert len(pack.cards) == 10
    card = next(item for item in pack.cards if item.id == "m1_non_user_silence")
    assert card.template_zh == "覆盖卡"


def test_missing_configured_pack_degrades_to_empty_without_crash(tmp_path, monkeypatch):
    monkeypatch.setenv("TRIPWRIGHT_GUIDANCE_PACK", str(tmp_path / "missing.toml"))
    pack = load_pack(allow_missing=True)
    assert pack.cards == ()
    assert pack.topic_tracker.enabled is False
    assert GuidanceRouter(pack).evaluate("turn.system", "turn_only", {"from_user": False}, "zh", 1, {}).cards == ()


def test_topic_key_accepts_reference_underscore_but_slug_stays_hyphen_only():
    raw = raw_pack(topic_tracker={"cluster": [{
        "topic_key": "gear_compare",
        "default_slug": "gear_compare",
        "kind": "compare",
        "title_zh": "x",
        "title_en": "x",
        "keywords_zh": ["x"],
        "keywords_en": [],
    }]})
    with pytest.raises(PackValidationError) as caught:
        validate_pack(raw)
    assert "default_slug" in str(caught.value)
    assert "topic_key" not in str(caught.value)


def test_all_default_pack_role_refs_resolve_cleanly():
    pack = load_pack("src/tripwright/guidance/packs/default.toml")
    router = GuidanceRouter(pack)
    refs = [c.role_ref for c in pack.cards if c.role_ref]
    assert len(refs) >= 5
    for ref in refs:
        doc = router.get_role_doc(ref)
        assert isinstance(doc.get("text"), str) and len(doc["text"]) > 100
        assert doc.get("state_call") == f'state(view="role", role="{ref}")'


def test_topic_tracker_update_cue_after_page_created_and_storage_port_backend(tmp_path):
    from tripwright.backends.sqlite import SQLiteStore

    pack = load_pack("src/tripwright/guidance/packs/default.toml")
    store = SQLiteStore(tmp_path / "port.sqlite")
    tracker = TopicTracker(pack.topic_tracker, store)
    assert tracker.observe("o", "t", "维也纳抱石馆几点开", 1) is None
    cue1 = tracker.observe("o", "t", "维也纳抱石馆周日开吗", 2)
    assert cue1 is not None and cue1.action == "create"
    tracker.mark_page_created("o", "t", "outdoor_climbing")
    cue2 = tracker.observe("o", "t", "抱石馆再加几家对比", 12, existing_pages={"outdoor-climbing": "u"})
    assert cue2 is not None and cue2.action == "update"

