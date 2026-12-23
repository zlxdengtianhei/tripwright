"""fit.py: a tool result longer than hosts read whole (Claude Code saves one over 50,000 characters to a file and shows a
2 KB preview; Gemini CLI drops the middle of one over 40,000) loses its least useful parts first, says so at its head,
and a result that fits is left exactly as it is. The trip here (London and Paris, 2027) is made up."""
import pydantic_core
import pytest

from tripwright import fit
from tripwright.adapters.mcp import compact


def entry(n, text="伦敦虚构博物馆周三开到 21:00，学生票 8 英镑，从示例酒店步行 12 分钟"):
    return dict(id=f"I-270611-{n:04d}", kind="preference", text=f"{text}（第 {n} 条）", must=False)


def turn(entries=40, rows=150, pairs=300, found=1, contradictions=0, more=0):
    """A made-up turn result shaped like the service's, every block filled."""
    considered = [entry(n) for n in range(entries)]
    return dict(
        next="先写第一条消息。",
        first_part=dict(text="伦敦今晚：先坐 24 路巴士。"),
        opening_material=[dict(kind="recall", id="ldn-museum", text="仓里存的：伦敦虚构博物馆……")],
        hard_nodes=[dict(date="2027-06-11", what="巴黎北站 20:01 末班欧洲之星", node="ldn-paris-train")] * 3,
        ask=[dict(id="must_go", say="有没有必须要去的地方？")],
        pack=dict(markdown="# 约束包\n" + "伦敦虚构条目说明 " * 400,
                  meta=dict(required=dict(items=dict(ids=[e["id"] for e in considered])),
                            orders=[dict(between=[f"I-a{n}", f"I-b{n}"], status="none", order=None, source_event=None)
                                    for n in range(pairs)] + [dict(between=["I-u1", "I-u2"], status="user", order=["I-u2", "I-u1"],
                                                                   source_event="E-1")])),
        records=dict(items=[dict(e, strength="prefer", status="active") for e in considered], decisions=[], links=[]),
        possible_contradictions=[dict(item_ids=[f"I-c{n}", f"I-d{n}"], say="巴黎虚构两条偏好可能冲突，问一句") for n in range(contradictions)],
        recall=dict(use="recall.found 是字面最像的几条。", found=[dict(id=f"ldn-found-{n}", text="伦敦虚构博物馆") for n in range(found)],
                    catalog=dict(lines=[f"ldn-{n:03d}|place|伦敦虚构地点第 {n} 号，营业到 22:00，学生票 5 英镑，从酒店步行十分钟" for n in range(rows)],
                                 omitted=[dict(list="item 06-10", n=2)])),
        consider=dict(entries=considered, more=more, more_how="state(view='memory')"))


def test_a_result_that_fits_is_the_same_object_and_the_same_text():
    small = dict(next="短的", recall=dict(found=[]))
    assert fit.fit("turn", small, 40_000) is small
    assert compact(small, "turn").content[0].text == pydantic_core.to_json(small).decode()


def test_the_cheapest_cut_alone_when_it_is_enough_and_it_loses_nothing():
    result = turn(rows=10, entries=5)
    budget = fit.size(result) - 2_000  # less than the unset pairs take
    out = fit.fit("turn", result, budget)
    assert list(out)[0] == "trimmed" and fit.size(out) <= budget
    assert [part["part"] for part in out["trimmed"]["parts"]] == ["pack.meta.orders"]
    meta = out["pack"]["meta"]
    assert len(meta["orders_unset"]) == 300 and meta["orders_unset"][0] == ["I-a0", "I-b0"]
    assert meta["orders"] == [order for order in result["pack"]["meta"]["orders"] if order["status"] == "user"]
    assert result["pack"]["meta"]["orders"][0]["status"] == "none"  # the input is not changed


def test_parts_go_in_order_and_every_catalog_id_and_requirement_stays_while_copies_can_go():
    result = turn()
    shortened = result
    for step in fit.FIRST["turn"]:  # the copies, the prose and the row texts; no row, no requirement
        shortened = step(shortened)[0]
    budget = fit.size(shortened) + 1_500  # room for the `trimmed` head
    out = fit.fit("turn", result, budget)
    parts = [part["part"] for part in out["trimmed"]["parts"]]
    assert parts[:3] == ["pack.meta.orders", "records.items", "pack.markdown"] and fit.size(out) <= budget
    assert [line.split("|")[0] for line in out["recall"]["catalog"]["lines"]] == [f"ldn-{n:03d}" for n in range(150)]
    assert out["consider"] == result["consider"] and out["hard_nodes"] == result["hard_nodes"]
    for part in out["trimmed"]["parts"]:
        assert part["how"]  # each says what was done and how to get it


def kept(out, result, *path):
    return len(fit.at(out, *path) or []), len(fit.at(result, *path) or [])


@pytest.mark.parametrize("budget", [9_000, 15_000])
def test_requirements_go_only_after_every_other_list_and_each_one_cut_is_counted(budget):
    """Principle 1: a requirement the host does not see is one it does not apply. Catalog rows, recall.found, possible
    contradictions, the unset pairs and every other list go before consider.entries; consider.more counts each entry
    cut, on top of what it counted already, and says where they all are."""
    result = turn(entries=120, rows=80, pairs=10, found=6, contradictions=8, more=5)  # the reviewer's P3, with more
    out = fit.fit("turn", result, budget)
    assert fit.size(out) <= budget
    shown, had = kept(out, result, "consider", "entries")
    assert 0 < shown < had
    assert out["consider"]["more"] == 5 + had - shown  # exactly the entries cut, nothing lost from the count
    for path in (("recall", "catalog", "lines"), ("recall", "found"), ("possible_contradictions",), ("pack", "meta", "orders_unset")):
        assert not fit.at(out, *path), path  # all gone before a requirement went
    assert out["consider"]["entries"] == result["consider"]["entries"][:shown]  # the first, highest-ranked, stay
    lines = [part for part in out["trimmed"]["parts"] if part["part"] == "consider.entries"]
    assert len(lines) == 1 and "state(view='memory')" in lines[0]["how"] and f"last {had - shown} " in lines[0]["how"]
    assert out["hard_nodes"] == result["hard_nodes"] and out["ask"] == result["ask"] and out["first_part"] == result["first_part"]


def test_while_any_ordinary_list_is_left_the_requirements_stay_whole():
    """The reviewer's P1 shape (many preferences, every pair of them unordered, a long catalog): the unset pairs and the
    rows give way, the requirements do not."""
    result = turn(entries=45, rows=130, pairs=0)
    ids = [e["id"] for e in result["consider"]["entries"]]
    result["pack"]["meta"]["orders"] = [dict(between=[a, b], status="none", order=None, source_event=None)
                                        for n, a in enumerate(ids) for b in ids[n + 1:]]  # 990 pairs
    for budget in (40_000, 20_000):
        out = fit.fit("turn", result, budget)
        assert fit.size(out) <= budget and out["consider"] == result["consider"], budget
    out = fit.fit("turn", result, 40_000)
    assert out["pack"]["meta"]["orders_unset"] == [dict(among=sorted(ids))]  # 990 pairs, said in one group


def test_unset_pairs_are_written_as_groups_without_losing_a_pair():
    ids = ["I-a", "I-b", "I-c", "I-d"]
    every = [[a, b] for n, a in enumerate(ids) for b in ids[n + 1:]]
    assert fit.groups(every) == [dict(among=ids)]
    some = [pair for pair in every if pair != ["I-a", "I-d"]]  # the user ordered that one pair
    assert sorted(map(sorted, fit.groups(some))) == sorted(map(sorted, some))
    assert fit.groups([["I-x", "I-y"], ["I-p", "I-q"]]) == [["I-p", "I-q"], ["I-x", "I-y"]]


def test_the_hard_nodes_the_questions_and_the_first_part_go_last_even_when_largest():
    """Fails if LAST is emptied: these blocks are the largest lists here, and every other list goes first."""
    result = dict(next="先写第一条消息。", hard_nodes=[dict(what="巴黎北站 20:01 末班欧洲之星（虚构）" * 6, node=f"n{n}") for n in range(60)],
                  ask=[dict(id=f"q{n}", say="有没有必须要去的地方？" * 6) for n in range(40)],
                  first_part=dict(lines=["伦敦今晚：先坐 24 路巴士。" * 4] * 30),
                  opening_material=[dict(kind="recall", id=f"m{n}", text="仓里存的：伦敦虚构博物馆……" * 3) for n in range(30)],
                  versions=[dict(number=n, note="巴黎虚构版本说明" * 5) for n in range(40)],
                  consider=dict(entries=[entry(n) for n in range(10)], more=0))
    budget = fit.size(result) - fit.size(result["versions"]) // 2
    out = fit.fit("turn", result, budget)
    assert fit.size(out) <= budget and len(out["versions"]) < len(result["versions"])
    for name in fit.LAST:
        assert out[name] == result[name], name
    assert out["consider"] == result["consider"]
    smaller = fit.fit("turn", result, 6_000)
    assert not smaller["versions"] and not smaller["consider"]["entries"] and smaller["consider"]["more"] == 10
    assert fit.size(smaller) <= 6_000


def test_trimmed_says_each_part_once_however_many_cuts_it_took():
    result = dict(values=[dict(id=f"ldn-{n}", text="伦敦虚构条目" * 10) for n in range(400)],
                  extra=[dict(id=f"par-{n}", text="巴黎虚构条目" * 10) for n in range(300)], n=700)
    out = fit.fit("query", result, 3_000)
    assert fit.size(out) <= 3_000
    lines = out["trimmed"]["parts"]
    assert len(lines) == 1  # one line for many cuts of two lists
    said = dict(item.rsplit(" (", 1) for item in lines[0]["part"].split(", "))
    assert said == {name: f"{len(result[name]) - len(out[name])})" for name in ("values", "extra")}


def test_a_catalog_row_whose_text_fits_is_not_lengthened_by_its_merged_count():
    row, long = "x-1|place|abcdefghijklmnopqr +2", "x-2|place|" + "伦敦虚构地点很长的说明" * 4 + " +3"
    out, note = fit.row_texts(20)(dict(recall=dict(catalog=dict(lines=[row, long]))))
    short, cut = out["recall"]["catalog"]["lines"]
    assert short == row and cut.endswith("… +3") and len(cut) < len(long) and cut.startswith("x-2|place|")
    assert fit.row_texts(20)(dict(recall=dict(catalog=dict(lines=[row]))))[1] is None  # nothing to cut: no note


def test_a_pack_keeps_the_checks_its_checker_reads():
    result = dict(draft_id="D-1", candidate=dict(days=[dict(date="2027-06-11", blocks=["巴黎虚构散步"] * 200)]),
                  checks=dict(activity_coverage={f"I-{n}": dict(status="passed") for n in range(200)}), meta=dict(items=[]))
    out = fit.fit("state", result, fit.size(result) - 2_000)
    assert out["checks"] is not None and all(part["part"] != "checks" for part in out["trimmed"]["parts"])


def test_a_state_result_loses_its_checks_first_and_keeps_the_plan_whole():
    plan = dict(title="伦敦与巴黎（虚构）", days=[dict(date=f"2027-06-{d:02d}", blocks=["伦敦虚构散步"] * 30) for d in range(10, 16)])
    result = dict(plan=plan, checks=dict(activity_coverage={f"I-{n}": dict(status="passed", blocks=["b"] * 20) for n in range(300)}))
    out = fit.fit("state", result, fit.size(plan) + 1_000)
    assert out["plan"] == plan and out["checks"] is None
    assert [part["part"] for part in out["trimmed"]["parts"]] == ["checks"]


def test_any_other_tool_loses_the_end_of_its_largest_list_and_says_where():
    result = dict(values=[dict(id=f"ldn-{n}", text="伦敦虚构条目" * 10) for n in range(400)], n=400)
    out = fit.fit("query", result, 10_000)
    assert fit.size(out) <= 10_000 and out["values"] == result["values"][:len(out["values"])]
    gone = len(result["values"]) - len(out["values"])
    assert out["trimmed"]["parts"][0]["part"] == f"values ({gone})" and "query with offset" in out["trimmed"]["parts"][0]["how"]


def test_compact_shortens_the_text_and_the_structured_content_alike(monkeypatch):
    monkeypatch.setenv("TRIPWRIGHT_TOOL_TEXT_LIMIT", "20000")
    shown = compact(turn(), "turn")
    text = shown.content[0].text
    assert len(text) <= 20_000 and shown.structured_content == pydantic_core.from_json(text)
    assert text.startswith('{"trimmed":')


@pytest.mark.parametrize("value,expected", [("", 40_000), ("60000", 60_000), ("abc", 40_000), ("100", 40_000), ("1999", 40_000),
                                            ("2000", 2_000), (" 25000 ", 25_000), ("²", 40_000), ("１２０００", 40_000),
                                            ("40000.5", 40_000), ("-5000", 40_000)])
def test_the_limit_can_be_set_for_a_deployment(monkeypatch, value, expected):
    monkeypatch.setenv("TRIPWRIGHT_TOOL_TEXT_LIMIT", value)
    assert fit.limit() == expected


def test_through_the_mcp_server_a_long_turn_comes_back_trimmed_and_a_short_one_as_it_was(service, plan, monkeypatch):
    """The real entry: the server's `turn` tool, its result shortened by name in compact()."""
    import asyncio
    import time

    from tripwright.adapters.mcp import create_server, request_user

    monkeypatch.setenv("TRIPWRIGHT_NOW", "2030-06-10T09:00:00+02:00")
    monkeypatch.setenv("TRIPWRIGHT_NOW_SET_AT", str(time.time()))
    server = create_server(service, local_user="local", manage_jobs=False)

    def call(name, arguments):
        async def run():
            token = request_user.set("local")
            try:
                return await server.call_tool(name, arguments)
            finally:
                request_user.reset(token)
        result = asyncio.run(run())
        blocks = result[0] if isinstance(result, tuple) else getattr(result, "content", result)
        return blocks[0].text

    def second_part(turn):
        return call("result", dict(job_id=pydantic_core.from_json(turn)["second_part"]["job_id"]))

    first = call("turn", dict(text="创建示例行程。", request_id="seed"))
    ctx = pydantic_core.from_json(first)["ctx_id"]
    draft = service.propose("local", ctx_id=ctx, base_version=0, plan=plan, idempotency_key="seed")
    service.commit("local", draft["draft_id"], "seed", accept_unverified=True)
    for n in range(80):  # a repository with many looked-up places: a long catalog
        call("query", dict(kind="web_evidence", arguments=dict(
            url=f"https://example.org/london-{n}", quote="Open 10-18", type="place",
            claim=f"伦敦虚构第 {n} 号画廊：周一至周五 10:00–18:00，学生票 6 英镑，从示例酒店步行十二分钟，馆内有咖啡角")))
    # a later minute: what was recorded in the second a message arrives counts as looked up for that message
    monkeypatch.setenv("TRIPWRIGHT_NOW", "2030-06-10T09:05:00+02:00")
    monkeypatch.setenv("TRIPWRIGHT_NOW_SET_AT", str(time.time()))
    call("turn", dict(text="伦敦虚构画廊几点关门？", request_id="fit-1"))  # the first ask of a question carries more
    whole = call("turn", dict(text="伦敦虚构画廊几点关门？", request_id="fit-2"))
    assert '"trimmed"' not in whole[:20]
    whole = second_part(whole)  # the catalog waits with the lookups
    assert '"trimmed"' not in whole
    budget = len(whole) - 1_500
    turn = call("turn", dict(text="伦敦虚构画廊几点关门？", request_id="fit-3"))
    monkeypatch.setenv("TRIPWRIGHT_TOOL_TEXT_LIMIT", str(budget))
    shown = second_part(turn)
    assert '"result":{"trimmed":' in shown and len(shown) <= budget, (len(whole), len(shown), budget)
    rows = pydantic_core.from_json(shown)["result"]["recall"]["catalog"]["lines"]
    assert sum("伦敦虚构第" in row for row in rows) >= 60  # the catalog keeps its rows (shorter)


def test_a_result_that_cannot_be_brought_under_comes_back_no_longer_than_it_was():
    result = dict(next="很长的说明" * 3_000, values=[1, 2])
    out = fit.fit("turn", result, 5_000)
    assert fit.size(out) <= fit.size(result)


def test_a_real_turn_with_many_preferences_keeps_every_one_within_the_default_limit(service, plan, monkeypatch):
    """The reviewer's P1 through the service: 45 preferences, each said in its own message (990 unordered pairs), and
    30 looked-up places. Before, the default 40,000 cut 19 of the 45 while the unset pairs took half the result."""
    import asyncio
    import time

    monkeypatch.setenv("TRIPWRIGHT_NOW", "2030-06-10T09:00:00+02:00")
    monkeypatch.setenv("TRIPWRIGHT_NOW_SET_AT", str(time.time()))
    first = service.turn("local", "创建示例行程。", "seed")
    draft = service.propose("local", ctx_id=first["ctx_id"], base_version=0, plan=plan, idempotency_key="seed")
    service.commit("local", draft["draft_id"], "seed", accept_unverified=True)
    person = plan["people"][0]["id"]
    for n in range(45):
        said = f"里斯本虚构偏好第 {n} 条：每天下午留一段空。"
        item = dict(kind="preference", key=f"lisbon:{n}", quote=said[:-1], text=said, subject=[person], strength="prefer",
                    source=dict(event="this", basis="user_explicit"))
        assert service.turn("local", said, f"p{n}", scenario="plan", record=dict(items=[item]))["recorded"]["changed"]
    for n in range(30):
        asyncio.run(service.query("local", "web_evidence", dict(url=f"https://example.org/lis-{n}", quote="Open 10-18", type="place",
                                                                claim=f"里斯本虚构第 {n} 号画廊：周二至周日 10:00–18:00，学生票 6 欧元")))
    raw = service.turn("local", "里斯本虚构画廊今天下午怎么排？", "q", scenario="plan")
    assert fit.size(raw) > fit.TEXT_LIMIT and len(raw["consider"]["entries"]) >= 45
    out = fit.fit("turn", raw)
    assert fit.size(out) <= fit.TEXT_LIMIT and out["consider"] == raw["consider"]


def test_recall_found_entries_left_out_are_named_with_the_call_that_fetches_them():
    result = turn(rows=0, entries=2, pairs=0, found=0)
    result["pack"]["markdown"], result["records"] = None, None  # no copies to go first: found is the largest list
    result["recall"]["found"] = [dict(id=f"ldn-found-{n}", text="伦敦虚构博物馆开到 21:00，" * 8 + "…（已截）") for n in range(12)]
    result["recall"]["use"] = "found 里标“（已截）”的只给了开头：先取全文 query(kind='saved', arguments={ids:['ldn-found-0']})。" + result["recall"]["use"]
    budget = fit.size(result) - fit.size(result["recall"]["found"]) // 2
    out = fit.fit("turn", result, budget)
    assert fit.size(out) <= budget and out["recall"]["use"] == result["recall"]["use"]
    kept = out["recall"]["found"]
    assert 0 < len(kept) < 12 and kept == result["recall"]["found"][:len(kept)]
    [how] = [part["how"] for part in out["trimmed"]["parts"] if part["part"] == "recall.found"]
    left = [entry["id"] for entry in result["recall"]["found"][len(kept):]]
    assert f"the last {len(left)} entries" in how
    assert "query(kind='saved', arguments={ids:[" + ", ".join(f"'{item}'" for item in left) + "]})" in how


def test_row_texts_note_renders_single_braces_and_width_20_replaces_width_32():
    result = turn(entries=5, rows=120, pairs=0, found=0)
    result["pack"]["markdown"], result["records"] = None, None
    # Force both row_texts(32) and row_texts(20) to run, while staying in stage 1 (no rows dropped).
    step32, _ = fit.row_texts(32)(result)
    step20, _ = fit.row_texts(20)(step32)
    budget = fit.size(step20) + 600
    assert fit.size(step32) > budget
    out = fit.fit("turn", result, budget)
    assert fit.size(out) <= budget
    row_notes = [part["how"] for part in out["trimmed"]["parts"] if part["part"] == "recall.catalog.lines"]
    assert len(row_notes) == 1
    assert "cut to 20 characters" in row_notes[0]
    assert "arguments={ids:[…]}" in row_notes[0]
    assert "{{" not in row_notes[0] and "}}" not in row_notes[0]


def _expand_groups(grouped: list) -> list[tuple[str, str]]:
    pairs: list[tuple[str, str]] = []
    for item in grouped:
        if isinstance(item, dict) and "among" in item:
            ids = item["among"]
            for i, a in enumerate(ids):
                for b in ids[i + 1:]:
                    pairs.append(tuple(sorted((a, b))))
        else:
            pairs.append(tuple(sorted(item)))
    return pairs


def test_groups_compresses_near_complete_components_without_losing_adding_or_duplicating_pairs():
    import random

    # P1b: K_45 - 1 edge (one pair ordered by user) -> 1 clique of 44 + 43 single pairs instead of 989 pairs.
    ids45 = [f"I-{n:02d}" for n in range(45)]
    k45_minus_e = [[a, b] for i, a in enumerate(ids45) for b in ids45[i + 1:] if not (a == ids45[0] and b == ids45[-1])]
    grouped45 = fit.groups(k45_minus_e)
    expanded45 = _expand_groups(grouped45)
    assert len(expanded45) == len(set(expanded45)) == len(k45_minus_e)
    assert set(expanded45) == {tuple(p) for p in k45_minus_e}
    assert any(isinstance(item, dict) and len(item["among"]) == 44 for item in grouped45)
    assert len(grouped45) == 44  # 1 among-group + 43 remaining pairs

    # Hub (degree 8) bridged to a K_5 clique: hub must not hide the K_5 clique.
    hub_edges = [[f"H-0", f"L-{n}"] for n in range(1, 9)]
    k5_ids = [f"K-{n}" for n in range(5)]
    k5_edges = [[a, b] for i, a in enumerate(k5_ids) for b in k5_ids[i + 1:]]
    mixed = hub_edges + k5_edges + [["H-0", "K-0"]]
    grouped_mixed = fit.groups(mixed)
    expanded_mixed = _expand_groups(grouped_mixed)
    assert len(expanded_mixed) == len(set(expanded_mixed)) == len(mixed)
    assert set(expanded_mixed) == {tuple(sorted(p)) for p in mixed}
    assert dict(among=k5_ids) in grouped_mixed

    # Random graphs: strictly lossless, no false merges, no duplicate edges.
    rng = random.Random(2027)
    for trial in range(40):
        n = rng.randint(5, 16)
        nodes = [f"N-{i:02d}" for i in range(n)]
        prob = rng.choice([0.3, 0.6, 0.85, 0.95])
        edges = [[a, b] for i, a in enumerate(nodes) for b in nodes[i + 1:] if rng.random() < prob]
        grouped = fit.groups(edges)
        expanded = _expand_groups(grouped)
        assert len(expanded) == len(set(expanded)) == len(edges), trial
        assert set(expanded) == {tuple(p) for p in edges}, trial


def test_catalog_rows_merges_trimmed_omitted_entries_by_kind():
    result = turn(entries=5, rows=160, pairs=0, found=0)
    result["pack"]["markdown"], result["records"] = None, None
    # Mix two kinds in catalog lines; force multiple stage-2 quarter cuts of catalog.lines.
    result["recall"]["catalog"]["lines"] = [
        f"ldn-{n:03d}|{'place' if n % 2 == 0 else 'web'}|伦敦虚构地点第 {n} 号说明文本" * 2 for n in range(160)
    ]
    out = fit.fit("turn", result, 4_000)
    assert fit.size(out) <= 4_000
    omitted = out["recall"]["catalog"]["omitted"]
    # Original non-trimmed entry preserved intact.
    assert dict(list="item 06-10", n=2) in omitted
    trimmed_entries = [item for item in omitted if item.get("trimmed")]
    kinds = [item["list"] for item in trimmed_entries]
    assert len(kinds) == len(set(kinds))  # each trimmed kind appears at most once
    dropped_total = 160 - len(out["recall"]["catalog"]["lines"])
    assert dropped_total > 40  # multiple cuts happened
    assert sum(item["n"] for item in trimmed_entries) == dropped_total


def test_cutting_an_among_group_in_orders_unset_counts_its_pairs_in_trimmed():
    ids = [f"I-{n:02d}" for n in range(45)]
    result = dict(
        next="先写第一条消息。",
        pack=dict(meta=dict(orders=[dict(between=[a, b], status="none", order=None, source_event=None)
                                    for i, a in enumerate(ids) for b in ids[i + 1:]])),
        filler="x" * 2_200,
    )
    # Budget small enough to drop the single 45-id among group in stage 2 (990 pairs).
    out = fit.fit("turn", result, 2_500)
    assert out["pack"]["meta"]["orders_unset"] == []
    list_parts = [part["part"] for part in out["trimmed"]["parts"] if "pack.meta.orders_unset" in part["part"]]
    assert list_parts == ["pack.meta.orders_unset (990)"]


def test_fit_defends_synthetic_inputs_with_existing_trimmed_or_malformed_orders():
    # (a) Existing top-level 'trimmed' must not be clobbered when no step can trim anything.
    synthetic = dict(trimmed="keep-original-" + "z" * 6_000, body="y" * 2_000)
    out = fit.fit("turn", synthetic, 3_000)
    assert out is synthetic and out["trimmed"] == synthetic["trimmed"]

    # (b) Malformed status='none' order missing 'between' must not raise KeyError and stays in orders.
    bad_orders = [dict(status="none"), dict(between=["I-a", "I-b"], status="none"), dict(between=["I-c"], status="none")]
    res = dict(pack=dict(meta=dict(orders=bad_orders)))
    updated, note = fit.unordered_pairs(res)
    assert note is not None and note["n"] == 1
    assert updated["pack"]["meta"]["orders_unset"] == [["I-a", "I-b"]]
    assert updated["pack"]["meta"]["orders"] == [dict(status="none"), dict(between=["I-c"], status="none")]
    # When only malformed status='none' entries exist, unordered_pairs is a clean no-op.
    only_bad = dict(pack=dict(meta=dict(orders=[dict(status="none")])))
    assert fit.unordered_pairs(only_bad) == (only_bad, None)
