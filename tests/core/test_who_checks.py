"""Who settles an open point: what sits in the user's wallet or phone is asked once, never sent to a researcher; and a host
writes an open point as one sentence (verify_ledger.py).

From a measured set of real hosts: a monthly pass whose end date is “in the user's phone wallet, 没核” became the agent's
check and came back in the next turn's verify_todo; and no host filled in the seven fields of a structured check."""
import pytest

from tripwright.genui.bridge import handle_turn

PASS = "用个人月票坐接驳车：票种、线路都符合；截止日期在用户手机票夹里，没核。"


def save(service, plan, turn, **arguments):
    draft = service.propose("alice", ctx_id=turn["ctx_id"], base_version=turn["base_version"], plan=plan, **arguments)
    return draft, service.commit("alice", draft["draft_id"], accept_unverified=True)


def checks(service):
    return [check for check in service.store.all("pending_checks", "alice") if check["status"] == "open"]


def test_a_pass_in_the_users_wallet_is_asked_with_the_commit_and_never_again(service, plan):
    plan["days"][0]["notes"] = PASS
    turn = handle_turn(service, "alice", "月票截止日在我手机票夹里，帮我记进行程。", "t")
    draft = service.propose("alice", ctx_id=turn["ctx_id"], base_version=0, plan=plan)
    receipt = service.commit("alice", draft["draft_id"], "c", accept_unverified=True)
    assert service.commit("alice", draft["draft_id"], "c", accept_unverified=True)["second_part"] == receipt["second_part"]  # sent again, same question
    [check] = checks(service)
    assert check["resolver"] == "user" and check["responsible"] == "user"
    [ask] = receipt["second_part"]["ask"]
    assert "票夹" in ask["say"] and "没核" not in ask["say"] and "不回就先" in ask["say"]
    assert "second_part.ask" in draft["verify_triage"] and "web_evidence" not in draft["verify_triage"]
    later = handle_turn(service, "alice", "再过一遍。", "t2")
    work = service.result("alice", later["second_part"]["job_id"])["result"]
    assert "verify_todo" not in work and check["id"] not in [entry["id"] for entry in later["ask"]]


@pytest.mark.parametrize("text", ["截止日期在用户手机票夹里，没核", "用户护照有效期没核", "你的学生证到哪天没核", "the pass is in your wallet, unchecked"])
def test_the_users_own_things_are_the_users(text):
    from tripwright.verify_ledger import user_only

    assert user_only(text)


@pytest.mark.parametrize("text", ["营业时间用户自查，没核", "学生证能不能换成电子件，没核", "缆车票价没核", "季票多少钱没核", "酒店退改规则没核", "museum pass price, unchecked"])
def test_what_a_venue_publishes_stays_with_the_agent_even_when_the_note_says_otherwise(text):
    from tripwright.verify_ledger import user_only

    assert not user_only(text)


def test_a_sentence_is_enough_to_record_an_open_point(service, plan):
    turn = handle_turn(service, "alice", "帮我排第一天。", "t")
    save(service, plan, turn, changes=dict(pending_checks=[
        "接驳车周日的班次还没核", dict(question="新票价 9 月 6 日公布", recheck_on="2030-09-06"), "用户护照有效期"]))
    found = {check["resolver"]: check for check in checks(service)}
    assert set(found) == {"agent", "unreleased", "user"}
    assert all(check["due_at"] and check["consequence"] and check["alternative"] and check["source"]["event"] for check in found.values())
    assert found["unreleased"]["due_at"].startswith("2030-09-06")


def test_a_turn_records_a_sentence_too_and_the_next_one_lists_it(service, plan):
    save(service, plan, handle_turn(service, "alice", "帮我排第一天。", "t"))
    turn = handle_turn(service, "alice", "接驳车周日开不开还不知道，先记着。", "t2", record=dict(pending_checks=["接驳车周日开不开"]))
    assert turn["recorded"]["not_recorded"] == []
    later = handle_turn(service, "alice", "看看行程。", "t3")
    [todo] = service.result("alice", later["second_part"]["job_id"])["result"]["verify_todo"]
    assert "接驳车" in todo["what"] and todo["resolver"] == "agent"


def test_the_same_proposal_sent_twice_is_one_draft(service, plan):
    turn = handle_turn(service, "alice", "帮我排第一天。", "t")
    arguments = dict(ctx_id=turn["ctx_id"], base_version=0, plan=plan, idempotency_key="same", changes=dict(pending_checks=["接驳车班次还没核"]))
    assert service.propose("alice", **arguments)["draft_id"] == service.propose("alice", **arguments)["draft_id"]


def test_what_the_host_did_fill_in_is_kept(service, plan):
    turn = handle_turn(service, "alice", "帮我排第一天。", "t")
    save(service, plan, turn, changes=dict(pending_checks=[dict(question="要不要早到一天？", urgency="scheduled", default_choice="不早到", due_at="2030-06-09T12:00:00+02:00")]))
    [check] = checks(service)
    assert check["urgency"] == "scheduled" and check["resolver"] is None and check["due_at"].startswith("2030-06-09T12:00")


def test_a_question_the_turn_already_asked_is_not_asked_again_with_the_commit(service, plan):
    save(service, plan, handle_turn(service, "alice", "帮我排第一天。", "t"))
    turn = handle_turn(service, "alice", "月票到哪天我忘了，在手机票夹里。", "t2", record=dict(pending_checks=["用户手机票夹里月票的截止日期"]))
    [ask] = [entry for entry in turn["ask"] if "票夹" in entry["say"]]
    plan["days"][0]["title"] = "慢慢走"
    _, receipt = save(service, plan, turn)
    assert ask["id"] not in [entry["id"] for entry in (receipt.get("second_part") or {}).get("ask", [])]
