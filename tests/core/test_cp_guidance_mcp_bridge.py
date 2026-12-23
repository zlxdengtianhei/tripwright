"""Page guidance at the personal MCP boundary, with synthetic trips only."""
import asyncio
import json
import re
from contextlib import closing

import pytest
from pydantic import ValidationError

from tripwright import fit
from tripwright.adapters.mcp import create_server
from tripwright.genui.compiler import compile_pagedoc
from tripwright.genui.guard import PriceLedger
from tripwright.genui.schema import PageDoc
from tripwright.guidance import GuidanceRouter, load_pack
from tripwright.guidance.topic_tracker import SQLiteTopicBackend
from tripwright.repo import files, workspace
from tripwright.second_part import held
from tripwright.service import Tripwright
from tripwright.storage import Store, TABLES


def client(service, owner="alice"):
    server = create_server(service, local_user=owner, manage_jobs=False)

    def call(name, **args):
        return asyncio.run(server.call_tool(name, args)).structured_content

    return call


@pytest.mark.parametrize("lang", ["zh", "en"])
def test_create_instruction_matches_pagedoc(lang):
    pack = load_pack()
    router = GuidanceRouter(pack)
    for cluster in pack.topic_tracker.clusters:
        signals = dict(topic_cue_action="create", hits=2, fare_n=3, slug=cluster.default_slug,
                       topic_key=cluster.topic_key, kind=cluster.kind, zh=cluster.title_zh, en=cluster.title_en,
                       topic_label=cluster.title_en if lang == "en" else cluster.title_zh)
        [card] = router.evaluate("turn.page_cue", "trip_local", signals, lang, 2, {}).cards
        template = next(c for c in pack.cards if c.id == card.id)
        assert card.text == (template.template_en if lang == "en" else template.template_zh).format(**signals)
        assert len(card.text) <= (template.max_chars_en if lang == "en" else template.max_chars)
        with pytest.raises(ValidationError, match="extra_forbidden"):
            PageDoc.model_validate(dict(slug=signals["slug"], title="Demo", spec={}))
        assert "spec:" not in card.text
        for token in ("blocks:", "fare_id", "assumption", "state(view='role',role='tripwright-main/pages.md')"):
            assert token in card.text


@pytest.mark.parametrize("lang, prefix", [("zh", "行程已存 3"), ("en", "Trip has 3")])
def test_auto_budget_wording(lang, prefix):
    signals = dict(topic_cue_action="create", hits=0, fare_n=3, topic_label="Budget")
    [card] = GuidanceRouter(load_pack()).evaluate("turn.page_cue", "trip_local", signals, lang, 1).cards
    assert "第 0 次" not in card.text and "#0" not in card.text
    assert card.text.startswith(prefix)


@pytest.mark.parametrize("english", ["Page", "", None])
def test_english_update_and_publication_titles(english):
    router = GuidanceRouter(load_pack())
    signals = dict(topic_cue_action="update", subpages_changed=1, zh="页面", title_zh="页面")
    if english is not None:
        signals.update(en=english, title_en=english)
    for moment, scope in [("turn.page_cue", "trip_local"), ("commit.after_publish", "turn_only")]:
        [card] = router.evaluate(moment, scope, signals, "en", 3).cards
        assert (english or "页面") in card.text


def test_on_demand_role_examples(service):
    doc = client(service)("state", view="role", role="tripwright-main/pages.md")["text"]
    [example] = re.findall(r"```json\n(.*?)\n```", doc, re.S)
    page = json.loads(example)
    assert compile_pagedoc(page, PriceLedger()).slug == page["slug"]
    blocks = page.pop("blocks")
    assert {block["type"] for block in blocks} == {
        "budget_calc", "spot_cards", "comparison_table", "decision_matrix", "evidence_graph", "markdown_note",
    }
    for block in blocks:
        PageDoc.model_validate(dict(page, blocks=[block]))


@pytest.mark.parametrize("text", ["做个预算计算器", "make a comparison page"])
def test_explicit_cue_only_adds_one_key(service, monkeypatch, text):
    original = service.turn
    native = {}
    evaluate = GuidanceRouter.evaluate
    calls = []

    def routed(router, moment, *args, **kwargs):
        calls.append((moment, kwargs.get("skip_native_owned")))
        return evaluate(router, moment, *args, **kwargs)

    monkeypatch.setattr(GuidanceRouter, "evaluate", routed)

    def capture(*args, **kwargs):
        result = original(*args, **kwargs)
        native.update(result)
        return result

    monkeypatch.setattr(service, "turn", capture)
    result = client(service)("turn", text=text)
    cue = result.pop("page_cue")
    native, _ = held(native)
    assert cue["action"] == "create" and cue["role_ref"] == "tripwright-main/pages.md"
    assert result == native
    assert calls == [("turn.page_cue", True)]
    assert sum(card.native_owned for card in load_pack().cards) == 5


def test_repeat_cooldown_and_request_replay(seeded):
    call = client(seeded)
    assert "page_cue" not in call("turn", text="租雪具", request_id="first")
    assert "page_cue" not in call("turn", text="租雪具", request_id="first")
    cue = call("turn", text="租雪具", request_id="second")["page_cue"]
    assert cue["role_ref"] == "tripwright-main/pages.md"
    assert (cue["action"], cue["hits"], cue["topic_key"]) == ("create", 2, "gear_compare")
    assert "page_cue" not in call("turn", text="租雪具", request_id="first")
    assert topic(seeded, "gear_compare").hits == 2
    assert "page_cue" not in call("turn", text="租雪具", request_id="third")


def topic(service, key="budget_calc"):
    backend = SQLiteTopicBackend(service.store)
    assert backend.lock is service.store.lock
    return backend.get("alice", service.current_trip("alice"), key)


def has_topics(store):
    return bool(store.connection.execute("SELECT 1 FROM sqlite_master WHERE name='guidance_topic_hits'").fetchone())


def test_nonuser_and_read_only_state(service):
    call = client(service)
    for kwargs in ({"scenario": "system"}, {"from_user": False}):
        assert "page_cue" not in call("turn", text="做个预算计算器", **kwargs)
        assert not has_topics(service.store)
    before = list(service.store.connection.iterdump())
    statements = []
    service.store.connection.set_trace_callback(statements.append)
    try:
        assert call("state", view="canvases")["subpages"] == []
    finally:
        service.store.connection.set_trace_callback(None)
    assert not any(re.match(r"\s*(create|alter|drop)\b", sql, re.I) for sql in statements)
    assert list(service.store.connection.iterdump()) == before


def test_git_trip_selection_and_check(tmp_path):
    repo = workspace.init(tmp_path / "repo")
    with closing(Store(repo.state_path)) as store:
        service = Tripwright(store, repository=repo, commit_wait=0)
        try:
            call = client(service, "local")
            assert "page_cue" not in call("turn", text="做个预算计算器")
            assert not has_topics(store)
            call("turn", text="做个预算计算器", new_trip="2030-06-demo")
            service.committer.flush()
            assert has_topics(store)
            assert files.check(repo)["problems"] == []
        finally:
            service.jobs.stop()


def test_export_excludes_topic_state(seeded, tmp_path):
    client(seeded)("turn", text="租雪具")
    assert has_topics(seeded.store)
    path = seeded.store.export("alice", tmp_path / "export")
    assert {entry.stem for entry in (path / "ledger").iterdir()} == set(TABLES)
    with closing(Store(tmp_path / "copy.sqlite")) as copy:
        copy.import_directory("alice", path)
        assert not has_topics(copy)
        for table in TABLES:
            assert copy.all(table, "alice") == seeded.store.all(table, "alice")


def test_quick_skips_background_budget_only(seeded):
    call = client(seeded)
    ctx = call("turn", text="Add tickets")
    day = seeded.state("alice", "plan")["plan"]["days"][0]["date"]
    booking = dict(id="entry", date=day, kind="ticket", what="Demo", subject=["p1"], status="on_site",
                   fares=[dict(id=f"pass_{i}", segment="Demo", ticket=f"Pass {i}", subject=["p1"],
                               amount_per_person=10+i, currency="EUR") for i in range(3)])
    draft = call("propose", ctx_id=ctx["ctx_id"], base_version=ctx["base_version"], bookings=[booking])
    call("commit", draft_id=draft["draft_id"], accept_unverified=True)
    assert "page_cue" not in call("turn", text="下一步", scenario="quick")
    assert call("turn", text="做个租雪具比价页", scenario="quick")["page_cue"]["slug"] == "gear-compare"
    cue = call("turn", text="下一步", scenario="plan")["page_cue"]
    assert (cue["slug"], cue["hits"], cue["fare_n"]) == ("budget", 0, 3)
    assert "第 0 次" not in cue["text"]


def stage(call, canvas):
    ctx = call("turn", text="Edit site")
    return call("propose", ctx_id=ctx["ctx_id"], base_version=ctx["base_version"], canvases=[canvas])


@pytest.mark.parametrize("slug", ["budget", "custom-budget"])
def test_commit_delete_restore_topic(seeded, slug):
    call = client(seeded)
    canvas = dict(slug=slug, title="Demo", blocks=[dict(type="markdown_note", body="Demo")])
    if slug != "budget":
        canvas["topic_key"] = "budget_calc"
    draft = stage(call, canvas)
    result = call("commit", draft_id=draft["draft_id"], accept_unverified=True)
    assert "page_say" not in result.get("tell_user", {})
    assert topic(seeded).page_exists
    assert call("turn", text="做个预算计算器").get("page_cue", {}).get("action") != "create"
    draft = stage(call, dict(slug=slug, delete=True))
    call("commit", draft_id=draft["draft_id"], accept_unverified=True)
    assert not topic(seeded).page_exists
    assert topic(seeded).hits == 1
    for version, exists in [(2, True), (1, False)]:
        call("propose", ctx_id=call("turn", text="Undo")["ctx_id"], restore_version=version)
        assert topic(seeded).page_exists is exists
    for _ in range(5):
        call("turn", text="Next")
    assert call("turn", text="做个预算计算器")["page_cue"]["action"] == "create"


@pytest.mark.parametrize("url", ["https://example.org/demo.html", "demo.html"])
def test_only_published_absolute_link_preserves_native_say(seeded, url, monkeypatch):
    call = client(seeded)
    draft = stage(call, dict(slug="budget", title={"zh": "预算", "en": "Budget"},
                             blocks=[dict(type="markdown_note", body="Demo")]))
    receipt = dict(slug="budget", spec_hash=draft["canvases"][0]["spec_hash"], url=url, published=True)
    seeded.store.put("share", "alice", dict(id=seeded.current_trip("alice"), status="published", subpages=[receipt]))
    commit = seeded.commit

    def native(*args, **kwargs):
        return dict(commit(*args, **kwargs), tell_user={"say": "Original", "keep": True})

    monkeypatch.setattr(seeded, "commit", native)
    result = call("commit", draft_id=draft["draft_id"], accept_unverified=True)
    tell = result["tell_user"]
    assert tell["say"] == "Original" and tell["keep"]
    if url.startswith("https://"):
        assert url in tell["page_say"] and "Budget" in tell["page_say"]
    else:
        assert "page_say" not in tell


def commit_custom_page(call, **changes):
    page = dict(slug="my-budget-v2", title="Demo", blocks=[dict(type="markdown_note", body="Demo")])
    draft = stage(call, dict(page, **changes))
    call("commit", draft_id=draft["draft_id"], accept_unverified=True)


def test_custom_page_update_preserves_topic_in_live_and_restored_version(seeded):
    call = client(seeded)
    commit_custom_page(call, topic_key="budget_calc")
    assert topic(seeded).page_exists
    commit_custom_page(call, title="Updated")
    assert topic(seeded).page_exists
    draft = stage(call, dict(slug="my-budget-v2", delete=True))
    call("commit", draft_id=draft["draft_id"], accept_unverified=True)
    assert not topic(seeded).page_exists
    call("propose", ctx_id=call("turn", text="Undo")["ctx_id"], restore_version=3)
    assert topic(seeded).page_exists


def test_custom_page_explicit_topic_replaces_previous_topic(seeded):
    call = client(seeded)
    commit_custom_page(call, topic_key="budget_calc")
    assert topic(seeded).page_exists
    commit_custom_page(call, topic_key="gear_compare")
    assert not topic(seeded).page_exists
    assert topic(seeded, "gear_compare").page_exists


@pytest.mark.parametrize("removal", ["delete", "undo"])
def test_custom_page_recreation_does_not_inherit_an_inactive_topic(seeded, removal):
    call = client(seeded)
    commit_custom_page(call, topic_key="budget_calc")
    assert topic(seeded).page_exists
    if removal == "delete":
        draft = stage(call, dict(slug="my-budget-v2", delete=True))
        call("commit", draft_id=draft["draft_id"], accept_unverified=True)
    else:
        call("propose", ctx_id=call("turn", text="Undo")["ctx_id"], restore_version=1)
    assert not topic(seeded).page_exists
    commit_custom_page(call, title="New page")
    assert not topic(seeded).page_exists


def test_fit_trims_ordinary_list_even_when_page_cue_has_the_largest_list():
    cue = dict(action="create", hints=["hint" * 100] * 8)
    payload = dict(page_cue=cue, options=["option" * 50] * 6)
    budget = fit.size(payload) - 300
    out = fit.fit("turn", payload, budget=budget)
    assert fit.size(out) <= budget
    assert out["page_cue"] == cue
    assert len(out["options"]) < len(payload["options"])
    assert [part["part"].split()[0] for part in out["trimmed"]["parts"]] == ["options"]


def test_portable_nullable_schemas(service):
    tools = [t.model_dump(by_alias=True, exclude_none=True)
             for t in asyncio.run(create_server(service, manage_jobs=False).list_tools())]

    def nodes(value):
        if isinstance(value, dict):
            yield value
            for child in value.values():
                yield from nodes(child)
        elif isinstance(value, list):
            for child in value:
                yield from nodes(child)

    assert [n["type"] for n in nodes(tools) if isinstance(n.get("type"), list)] == []
    by_tool = {tool["name"]: tool["inputSchema"]["properties"] for tool in tools}
    for tool, names in {"turn": ["trip", "new_trip"], "state": ["role"], "result": ["report"],
                        "propose": ["blocks", "canvases", "restore_version"]}.items():
        for name in names:
            prop = by_tool[tool][name]
            assert prop["description"] and {"type": "null"} in prop["anyOf"]
    assert len(json.dumps({"tools": tools}, ensure_ascii=False).encode()) <= 19_840
