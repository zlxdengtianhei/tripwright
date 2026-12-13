"""fit.py: a tool result longer than hosts read whole (Claude Code saves one over 50,000 characters to a file and shows a
2 KB preview; Gemini CLI drops the middle of one over 40,000) loses its least useful parts first, says so at its head,
and a result that fits is left exactly as it is. The trip here (London and Paris, 2027) is made up."""
import pydantic_core
import pytest

from tripwright import fit
from tripwright.adapters.mcp import compact


def entry(n, text="伦敦虚构博物馆周三开到 21:00，学生票 8 英镑，从示例酒店步行 12 分钟"):
    return dict(id=f"I-270611-{n:04d}", kind="preference", text=f"{text}（第 {n} 条）", must=False)


def turn(entries=40, rows=150, pairs=300):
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
        recall=dict(use="recall.found 是字面最像的几条。", found=[dict(id="ldn-museum", text="伦敦虚构博物馆")],
                    catalog=dict(lines=[f"ldn-{n:03d}|place|伦敦虚构地点第 {n} 号，营业到 22:00，学生票 5 英镑，从酒店步行十分钟" for n in range(rows)],
                                 omitted=[dict(list="item 06-10", n=2)])),
        consider=dict(entries=considered, more=0, more_how="state(view='memory')"))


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
    for step in fit.STEPS["turn"][:6]:  # the copies, the prose and the row texts; no row, no requirement
        shortened = step(shortened)[0]
    budget = fit.size(shortened) + 1_500  # room for the `trimmed` head
    out = fit.fit("turn", result, budget)
    parts = [part["part"] for part in out["trimmed"]["parts"]]
    assert parts[:3] == ["pack.meta.orders", "records.items", "pack.markdown"] and fit.size(out) <= budget
    assert [line.split("|")[0] for line in out["recall"]["catalog"]["lines"]] == [f"ldn-{n:03d}" for n in range(150)]
    assert out["consider"] == result["consider"] and out["hard_nodes"] == result["hard_nodes"]
    for part in out["trimmed"]["parts"]:
        assert part["how"]  # each says what was done and how to get it


def test_rows_go_before_requirements_and_the_hard_nodes_last():
    result = turn()
    out = fit.fit("turn", result, 9_000)
    parts = [(part["part"], part["how"].split(" ")[1]) for part in out["trimmed"]["parts"]]
    assert fit.size(out) <= 9_000
    # rows leave the catalog ("the last … rows") before any requirement leaves consider
    assert parts.index(("recall.catalog.lines", "last")) < parts.index(("consider.entries", "last"))
    assert any(row.get("trimmed") for row in out["recall"]["catalog"]["omitted"])
    assert out["consider"]["more"] > 0 and out["hard_nodes"] == result["hard_nodes"]
    assert out["ask"] == result["ask"] and out["first_part"] == result["first_part"]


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
    assert out["trimmed"]["parts"][0]["part"] == "values"


def test_compact_shortens_the_text_and_the_structured_content_alike(monkeypatch):
    monkeypatch.setenv("TRIPWRIGHT_TOOL_TEXT_LIMIT", "20000")
    shown = compact(turn(), "turn")
    text = shown.content[0].text
    assert len(text) <= 20_000 and shown.structured_content == pydantic_core.from_json(text)
    assert text.startswith('{"trimmed":')


@pytest.mark.parametrize("value,expected", [("", 40_000), ("60000", 60_000), ("abc", 40_000), ("100", 40_000)])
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

    first = call("turn", dict(text="创建示例行程。", request_id="seed"))
    ctx = pydantic_core.from_json(first)["ctx_id"]
    draft = service.propose("local", ctx_id=ctx, base_version=0, plan=plan, idempotency_key="seed")
    service.commit("local", draft["draft_id"], "seed", accept_unverified=True)
    for n in range(80):  # a repository with many looked-up places: a long catalog
        call("query", dict(kind="web_evidence", arguments=dict(
            url=f"https://example.org/london-{n}", quote="Open 10-18", type="place",
            claim=f"伦敦虚构第 {n} 号画廊：周一至周五 10:00–18:00，学生票 6 英镑，从示例酒店步行十二分钟，馆内有咖啡角")))
    call("turn", dict(text="伦敦虚构画廊几点关门？", request_id="fit-1"))  # the first ask of a question carries more
    whole = call("turn", dict(text="伦敦虚构画廊几点关门？", request_id="fit-2"))
    assert '"trimmed"' not in whole[:20]
    budget = len(whole) - 1_500
    monkeypatch.setenv("TRIPWRIGHT_TOOL_TEXT_LIMIT", str(budget))
    shown = call("turn", dict(text="伦敦虚构画廊几点关门？", request_id="fit-3"))
    assert shown.startswith('{"trimmed":') and len(shown) <= budget, (len(whole), len(shown), budget)
    rows = pydantic_core.from_json(shown)["recall"]["catalog"]["lines"]
    assert sum("伦敦虚构第" in row for row in rows) >= 60  # the catalog keeps its rows (shorter)


def test_a_result_that_cannot_be_brought_under_comes_back_no_longer_than_it_was():
    result = dict(next="很长的说明" * 3_000, values=[1, 2])
    out = fit.fit("turn", result, 5_000)
    assert fit.size(out) <= fit.size(result)
