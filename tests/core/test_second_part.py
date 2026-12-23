"""The first message is not held up by lookups, and the second one carries what they found (second_part.py).

From a measured set of real hosts: no answer had a first message within 60 seconds, because the same result that asked for
it also listed the lookups; and opening hours and prices already on record were missing from the message that reported them."""
import asyncio
import json

import pytest

from tripwright.adapters.mcp import create_server
from tripwright.genui.bridge import handle_turn


def call(service, tool, **arguments):
    result = asyncio.run(create_server(service, local_user="alice", manage_jobs=False).call_tool(tool, arguments))
    return json.loads(result.content[0].text)


def record(service, **fields):
    """A web fact on record as query(kind='web_evidence') leaves it."""
    from tripwright.evidence import web_record

    place_id = fields.pop("place_id", None)
    found = fields.pop("quote_found", True)
    row = web_record(dict(dict(read_from="page", claim=fields["quote"]), **fields), quote_found=found, check=None)
    row.update(place_id=place_id, facts=[fields["type"]] if place_id else [])
    service.store.put("evidence", "alice", row, insert=True)
    return row


def test_the_host_reads_nothing_to_look_up_before_the_first_message(seeded):
    turn = call(seeded, "turn", text="明天去云顶缆车，几点开、多少钱？", scenario="plan")
    assert not {"after_first_part", "flow", "recall", "fares", "verify_todo", "second_part_title"} & set(turn)
    # what used to stand beside "write first" and was done first
    assert "web_evidence" not in turn["next"] and "fares" not in turn["next"]
    assert turn["second_part"]["job_id"] == turn["ctx_id"] and "second_part.brief" in turn["next"]
    assert "结束回复" in turn["next"] and "不等它" in turn["next"]
    brief = turn["second_part"]["brief"]
    assert f"result(job_id='{turn['ctx_id']}')" in brief and "云顶缆车" in brief and "web_evidence" in brief


def test_a_change_with_nothing_to_look_up_is_told_where_the_saving_steps_are(seeded):
    """Nobody is dispatched for it, so no report comes back to start the saving."""
    turn = call(seeded, "turn", text="第一天的散步改到下午 3 点。", scenario="replan")
    assert "只要存改动的" in turn["next"] and "照它自己查、自己存" in turn["next"]
    assert "propose" in call(seeded, "result", job_id=turn["second_part"]["job_id"])["result"]["next"]


def test_the_kept_work_comes_with_result_and_can_be_read_again(seeded):
    turn = call(seeded, "turn", text="明天去云顶缆车，几点开、多少钱？", scenario="plan")
    for _ in range(2):  # the researcher and a host that looks it up itself read the same
        answer = call(seeded, "result", job_id=turn["second_part"]["job_id"])
        work = answer["result"]
        assert answer["status"] == "second_part" and work["second_part_title"] == "核过之后"
        assert "官网" in work["next"] and work["fares"]["record"]["kind"] == "web_evidence"
        assert "must_include" not in work and "dispatch" not in work["flow"]


def test_recorded_lookups_come_back_as_sentences_the_second_message_carries(seeded):
    turn = call(seeded, "turn", text="明天去云顶缆车，几点开、多少钱？", scenario="plan")
    record(seeded, type="opening_hours", url="https://cable.example/hours", quote="Open daily 08:00 – 24:00", claim="云顶缆车每天 08:00–24:00")
    record(seeded, type="fare", url="https://cable.example/prices", quote="Adult return 145,-", claim="成人往返 145 克朗")
    record(seeded, type="price", url="https://aquarium.example/tickets", quote="Adults 380", claim="水族馆成人 380 克朗", quote_found=False)
    work = call(seeded, "result", job_id=turn["second_part"]["job_id"])["result"]
    hours, price = work["must_include"]
    assert "08:00–24:00" in hours and "Open daily 08:00 – 24:00" in hours and "cable.example" in hours
    assert "145 克朗" in price and "Adult return 145,-" in price
    assert len(work["not_read"]) == 1 and "380" in work["not_read"][0] and "没能在原页上核实" in work["not_read"][0]
    assert "must_include" in work["next"] and work["steps"].startswith("第一条发出去以后照这里做")


def test_commit_lists_the_hours_and_prices_of_what_it_saved(service, plan):
    """Both were on record before the commit; the old receipt named neither and the reply left them out."""
    turn = handle_turn(service, "alice", "帮我排第一天，去美术馆。", "plan-it")
    place = next(block["place"] for block in plan["days"][0]["plans"][0]["tracks"][0]["blocks"] if block.get("place"))
    name = next(entry["name"] for entry in plan["places"] if entry["id"] == place)
    record(service, type="opening_hours", url="https://art.example/visit", quote="Tuesday to Sunday 10:00–17:00", claim="周二到周日 10:00–17:00", place_id=place)
    record(service, type="opening_hours", url="https://art.example/visit", quote="Tuesday to Sunday 10:00–17:00", claim="周二到周日 10:00–17:00")
    record(service, type="price", url="https://art.example/tickets", quote="Adult 160 kr", claim="成人 160 克朗", place_id=place)
    draft = service.propose("alice", ctx_id=turn["ctx_id"], base_version=0, plan=plan, idempotency_key="p")
    receipt = service.commit("alice", draft["draft_id"], "c", accept_unverified=True)
    assert next(iter(receipt)) == "second_part"  # read before the plan it returns
    lines = receipt["second_part"]["must_include"]
    assert len(lines) == 2 and all(line.startswith(name) for line in lines)
    assert "10:00–17:00" in lines[0] and "Adult 160 kr" in lines[1]


def test_a_later_small_change_repeats_only_its_own_places(seeded, plan):
    from tripwright import second_part

    places = [block["place"] for block in plan["days"][0]["plans"][0]["tracks"][0]["blocks"] if block.get("place")]
    first, other = places[0], next(place for place in places if place != places[0])
    before = json.loads(json.dumps(plan))
    block = next(block for block in plan["days"][0]["plans"][0]["tracks"][0]["blocks"] if block.get("place") == first)
    block["note"] = "改短一点"
    assert second_part.changed_places(before, plan) == {first} and other not in second_part.changed_places(before, plan)


def test_a_page_that_could_not_be_read_is_said_with_its_reason(service, plan):
    from tripwright import second_part

    place = plan["places"][0]
    checks = [dict(target=dict(place_id=place["id"]), fact="price", status="unavailable", reason="page needs script rendering")]
    found = second_part.findings(service.store, "alice", plan, since="2030-06-01T00:00:00+00:00", at="2030-06-01T01:00:00+00:00", page_checks=checks)
    assert found["must_include"] == [] and place["name"] in found["not_read"][0] and "script rendering" in found["not_read"][0]


def test_a_system_message_and_the_one_reply_flow_keep_everything_in_one_result(seeded, monkeypatch):
    woken = call(seeded, "turn", text="后台检查回来了。", scenario="plan", from_user=False)
    assert "second_part" not in woken and woken["flow"]
    monkeypatch.setenv("TRIPWRIGHT_REPLY_FLOW", "one")
    assert "second_part" not in call(seeded, "turn", text="明天几点出门？", scenario="plan")


def test_going_back_to_a_version_is_explained_where_the_versions_are(seeded, plan):
    turn = seeded.turn("alice", "第一天改个名字。", "rename", scenario="replan")
    draft = seeded.propose("alice", ctx_id=turn["ctx_id"], base_version=turn["base_version"], days=[dict(seeded.versions.current("alice")["plan"]["days"][0], title="慢慢走")])
    seeded.commit("alice", draft["draft_id"], accept_unverified=True)
    turn = call(seeded, "turn", text="撤回。", scenario="replan")
    assert turn["versions"] and "restore_version" in turn["versions_use"]


def test_an_id_that_holds_no_second_part_says_what_to_pass(seeded):
    turn = seeded.turn("alice", "看看计划。", "plain", scenario="system")
    with pytest.raises(ValueError, match="second_part.job_id"):
        seeded.result("alice", turn["ctx_id"])
