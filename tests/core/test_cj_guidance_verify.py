"""Stage 20 Block CJ tests (fictional 2027 trips only):
- Block 1: cross-message direct opposite facts (+ D-74 negative controls), verbatim record alignment & missing-field
  receipts, compact contradiction notices + once-per-response outer note.
- Block 2: R-30 server-side verification ledger (resolver/deadline/recheck_on/priority_tier, lazy-schedule warning,
  propose auto-scan of unverified notes with verified-block exclusion & idempotency, turn.verify_todo + flow.dispatch
  split from turn.ask, share_site & build_site pending split, and G5-1..G5-4 isomorphic scenarios).
- Block 3: R-34 slim server_instructions (<= 1,898 chars), 274-char style guide + REPLY3 lines in SKILL.md (<= 14,299 B),
  R-29 server-assembled calm ask[].say (ZH/EN + partial fields) with zero urging words across all prompts & outputs,
  and M1 non-user turn lead.
- Block 5: tripwright-researcher Claude agent effort: low (isolated from SKILL.md, Codex TOML, and verifier).

Uses only public APIs present at baseline 5167339c2d so red-before-green runs yield pure assertion failures.
"""
from __future__ import annotations

import asyncio
import json
import re
import time
from copy import deepcopy
from datetime import datetime, timezone
from pathlib import Path

import pytest

from tripwright.adapters.mcp import create_server
from tripwright.agents import server_instructions
from tripwright.agents.assemble import ROOT, build, load_sources
from tripwright.agents.promises import promise_problems
from tripwright.service import OPEN_FIRST, Tripwright
from tripwright.site import build_site
from tripwright.site.share import Rules, render_pages, share_site
from tripwright.storage import Store

OWNER = "cj-test"
URGING_RE = re.compile(
    r"请尽快|赶紧|抓紧|别忘了|千万别忘|务必尽快|\bASAP\b|\bhurry\b|don't forget",
    re.IGNORECASE,
)
QUOTED_RE = re.compile(r"“[^”\n]*”|\"[^\"\n]*\"|「[^」\n]*」")


def _pin_clock(monkeypatch, iso_ts: str) -> None:
    monkeypatch.setenv("TRIPWRIGHT_NOW", iso_ts)
    monkeypatch.setenv("TRIPWRIGHT_NOW_SET_AT", str(time.time()))


def _alpine_plan(
    *,
    day_notes: str = "",
    block_note: str = "",
    place_notes: str = "",
    start: str = "2027-02-20",
    end: str = "2027-02-22",
) -> dict:
    return {
        "id": "2027-02-alpine-glacier",
        "title": "2027 虚构冰川滑雪三日行",
        "start": start,
        "end": end,
        "timezone": "Europe/Vienna",
        "areas": ["Innsbruck", "Stubai"],
        "people": [
            {"id": "u1", "name": "Lin"},
            {"id": "u2", "name": "Bo"},
        ],
        "places": [
            {
                "id": "p-station",
                "name": "主火车站",
                "name_local": "Innsbruck Hbf",
                "kind": "station",
                "area": "Innsbruck",
                "coords": [47.2632, 11.4008],
            },
            {
                "id": "p-glacier",
                "name": "虚构冰川雪场",
                "name_local": "Fiktiv Glacier Lift",
                "kind": "sight",
                "area": "Stubai",
                "coords": [47.0012, 11.1125],
                "notes": place_notes or None,
                "links": ["https://glacier.example.invalid/preise"],
            },
        ],
        "days": [
            {
                "date": start,
                "title": "冰川滑雪",
                "area": "Stubai",
                "notes": day_notes or None,
                "plans": [
                    {
                        "id": "rec",
                        "name": "主方案",
                        "tracks": [
                            {
                                "subject": ["u1", "u2"],
                                "blocks": [
                                    {
                                        "id": "b-ski",
                                        "kind": "visit",
                                        "start": "09:00",
                                        "end": "16:00",
                                        "text": "虚构冰川全山滑雪",
                                        "place": "p-glacier",
                                        "note": block_note or None,
                                    }
                                ],
                            }
                        ],
                    }
                ],
            }
        ],
    }


def _seed(service: Tripwright, plan: dict | None = None, key: str = "seed") -> dict:
    t = service.turn(OWNER, "建立 2027 虚构行程框架。", key, speaker="u1")
    d = service.propose(OWNER, ctx_id=t["ctx_id"], base_version=0, plan=plan or _alpine_plan(), idempotency_key=key)
    service.commit(OWNER, d["draft_id"], key, accept_unverified=True)
    return t


def _pending_payload(question: str, **extra) -> dict:
    resolver = extra.get("resolver")
    base = dict(
        question=question,
        due_at="2027-02-20T09:00:00+01:00",
        responsible="user" if resolver == "user" else "agent",
        subject=["u1"],
        source=dict(event="this", basis="agent_inference"),
        consequence="影响出行或预算安排",
        alternative="核实后再定",
    )
    base.update(extra)
    return base


@pytest.fixture
def cj_service(tmp_path):
    store = Store(tmp_path / "cj.sqlite")
    svc = Tripwright(store)
    yield svc
    svc.jobs.stop()
    store.close()


# --- Block 1: direct opposite facts, record link receipts, compact notices -----------------------------------

def test_block1_cross_message_direct_opposite_facts_and_d74_negative_controls(cj_service):
    _seed(cj_service)
    # Message 1: structured negative claim on Pass X (explicit names + bool value; D-74 / D-107)
    t1 = cj_service.turn(
        OWNER,
        "我目前拿不到阿尔卑斯通票 X。",
        "b1-m1",
        speaker="u1",
        nature="user_verbatim",
        native_ref="msg:b1-m1",
        record=dict(
            items=[
                dict(
                    key="note:card-alpine-x-old",
                    kind="setting",
                    names=["阿尔卑斯通票 X"],
                    value=False,
                    text="拿不到阿尔卑斯通票 X",
                    quote="我目前拿不到阿尔卑斯通票 X。",
                    strength="must",
                    subject=["u1"],
                    source=dict(event="this", basis="user_explicit"),
                )
            ]
        ),
    )
    assert not t1["recorded"]["not_recorded"]

    # Message 2: later structured positive claim on Pass X WITHOUT declaring supersedes/same_object_as
    t2 = cj_service.turn(
        OWNER,
        "刚办下来，已经有阿尔卑斯通票 X 了。",
        "b1-m2",
        speaker="u1",
        nature="user_verbatim",
        native_ref="msg:b1-m2",
        record=dict(
            items=[
                dict(
                    key="note:card-alpine-x-new",
                    kind="setting",
                    names=["阿尔卑斯通票 X"],
                    value=True,
                    text="已经有阿尔卑斯通票 X",
                    quote="刚办下来，已经有阿尔卑斯通票 X 了。",
                    strength="must",
                    subject=["u1"],
                    source=dict(event="this", basis="user_explicit"),
                )
            ]
        ),
    )
    assert not t2["recorded"]["not_recorded"]
    assert len(t2["possible_contradictions"]) == 1
    hit = t2["possible_contradictions"][0]
    assert hit.get("basis") == "direct_opposite_facts"
    assert len(hit["item_ids"]) == 2 and len(hit["quotes"]) == 2
    assert "possible_contradictions_note" in t2

    # D-74 / D-107 negative controls: Pass Y (distinct names) and prose idiom ("没问题") produce 0 spurious conflicts
    t3 = cj_service.turn(
        OWNER,
        "不过我拿不到阿尔卑斯通票 Y，另外缆车早班没问题。",
        "b1-m3",
        speaker="u1",
        nature="user_verbatim",
        native_ref="msg:b1-m3",
        record=dict(
            items=[
                dict(
                    key="note:card-alpine-y",
                    kind="setting",
                    names=["阿尔卑斯通票 Y"],
                    value=False,
                    text="拿不到阿尔卑斯通票 Y",
                    quote="拿不到阿尔卑斯通票 Y",
                    strength="must",
                    subject=["u1"],
                    source=dict(event="this", basis="user_explicit"),
                ),
                dict(
                    key="lift-ok",
                    kind="preference",
                    text="缆车早班没问题",
                    quote="缆车早班没问题",
                    strength="prefer",
                    subject=["u1"],
                    source=dict(event="this", basis="user_explicit"),
                ),
            ]
        ),
    )
    # Still only the Pass X pair, zero false positives from Pass Y or "没问题"
    assert len(t3["possible_contradictions"]) == 1
    assert t3["possible_contradictions"][0]["item_ids"] == hit["item_ids"]


@pytest.mark.parametrize("left, right, opposite", [
    ("reopen", "closed", False),
    ("reopen", "open", False),
    ("open", "closed", True),
])
def test_structured_opposites_match_whole_values(cj_service, left, right, opposite):
    def item(key, value):
        text = f"Demo Hall: {value}"
        return dict(key=key, kind="setting", names=["Demo Hall"], value=value, text=text, quote=text)

    turn = _turn_pair(cj_service, OWNER, item("note:hall-old", left), item("note:hall-new", right))
    hits = turn["possible_contradictions"]
    if opposite:
        assert len(hits) == 1 and hits[0]["basis"] == "direct_opposite_facts"
    else:
        assert hits == []


def _turn_pair(service: Tripwright, owner: str, item1: dict, item2: dict) -> dict:
    """Record two items in separate turns for an isolated owner and return the second turn response."""
    t_seed = service.turn(owner, "建立 2027 虚构行程框架。", f"{owner}-seed", speaker="u1")
    d = service.propose(owner, ctx_id=t_seed["ctx_id"], base_version=0, plan=_alpine_plan(), idempotency_key=f"{owner}-seed")
    service.commit(owner, d["draft_id"], f"{owner}-seed", accept_unverified=True)
    rec1 = {"strength": "must", "subject": ["u1"], "source": dict(event="this", basis="user_explicit"), **item1}
    rec2 = {"strength": "must", "subject": ["u1"], "source": dict(event="this", basis="user_explicit"), **item2}
    t1 = service.turn(
        owner,
        rec1.get("quote") or rec1["text"],
        f"{owner}-m1",
        speaker="u1",
        nature="user_verbatim",
        native_ref=f"msg:{owner}-m1",
        record=dict(items=[rec1]),
    )
    assert not t1["recorded"]["not_recorded"], t1["recorded"]
    t2 = service.turn(
        owner,
        rec2.get("quote") or rec2["text"],
        f"{owner}-m2",
        speaker="u1",
        nature="user_verbatim",
        native_ref=f"msg:{owner}-m2",
        record=dict(items=[rec2]),
    )
    assert not t2["recorded"]["not_recorded"], t2["recorded"]
    return t2


@pytest.mark.parametrize(
    "case_id,item1,item2",
    [
        # Judge FP1: undecided -> decided (shared key prefix, no scope.place)
        (
            "fp1-plain",
            dict(key="note:fp1-a", kind="setting", text="我还没确定去不去霞慕尼", quote="我还没确定去不去霞慕尼"),
            dict(key="note:fp1-b", kind="setting", text="定了，要去霞慕尼", quote="定了，要去霞慕尼"),
        ),
        # Judge FP1 variant: undecided -> decided even with identical scope.place
        (
            "fp1-same-place",
            dict(
                key="note:fp1p-a",
                kind="setting",
                text="我还没确定去不去霞慕尼",
                quote="我还没确定去不去霞慕尼",
                scope=dict(place="p-glacier"),
            ),
            dict(
                key="note:fp1p-b",
                kind="setting",
                text="定了，要去霞慕尼",
                quote="定了，要去霞慕尼",
                scope=dict(place="p-glacier"),
            ),
        ),
        # Interrogative sentence ending with question mark even with identical scope.place
        (
            "fp1-question-mark",
            dict(
                key="note:fp1q-a",
                kind="setting",
                text="雪场 A 缆车开放吗？",
                quote="雪场 A 缆车开放吗？",
                scope=dict(place="p-glacier"),
            ),
            dict(
                key="note:fp1q-b",
                kind="setting",
                text="雪场 A 缆车不开放",
                quote="雪场 A 缆车不开放",
                scope=dict(place="p-glacier"),
            ),
        ),
        # Judge FP2: English non-possession idiom ("have a question") with shared key prefix
        (
            "fp2-plain",
            dict(
                key="note:fp2-a",
                kind="setting",
                text="I don't have the Icicle Pass yet",
                quote="I don't have the Icicle Pass yet",
            ),
            dict(
                key="note:fp2-b",
                kind="setting",
                text="I have a question about the Icicle Pass",
                quote="I have a question about the Icicle Pass",
            ),
        ),
        # Judge FP2 variant: same explicit names must STILL produce 0 contradictions
        (
            "fp2-same-names",
            dict(
                key="note:fp2n-a",
                kind="setting",
                text="I don't have the Icicle Pass yet",
                quote="I don't have the Icicle Pass yet",
                names=["Icicle Pass"],
            ),
            dict(
                key="note:fp2n-b",
                kind="setting",
                text="I have a question about the Icicle Pass",
                quote="I have a question about the Icicle Pass",
                names=["Icicle Pass"],
            ),
        ),
        # Judge FP3: distinct cards with shared key prefix note:fp3-a / note:fp3-b
        (
            "fp3-distinct-cards",
            dict(key="note:fp3-a", kind="setting", text="青年卡不符合条件", quote="青年卡不符合条件"),
            dict(key="note:fp3-b", kind="setting", text="学生卡符合条件", quote="学生卡符合条件"),
        ),
        # Judge FP4: distinct days with shared key prefix note:fp4-a / note:fp4-b
        (
            "fp4-distinct-days",
            dict(key="note:fp4-a", kind="setting", text="第一天没有雪", quote="第一天没有雪"),
            dict(key="note:fp4-b", kind="setting", text="第三天有雪", quote="第三天有雪"),
        ),
        # Boolean flip negative control: distinct entities with shared key prefix must NOT match by key stem
        (
            "fp-bool-distinct-entity",
            dict(key="note:fpb-a", kind="setting", value=False, text="青年卡持有", quote="青年卡持有"),
            dict(key="note:fpb-b", kind="setting", value=True, text="学生卡办好了", quote="学生卡办好了"),
        ),
        # Round-2 judge counterexamples (D-107): non-possession English/Chinese phrases, unconfirmed prose,
        # distinct dates in prose, and shared scope.place across distinct entities must ALL yield 0 conflicts.
        (
            "r2-en-have-plan-same-place",
            dict(
                key="note:r2-plan-a",
                kind="setting",
                text="I don't have the Icicle Pass yet",
                quote="I don't have the Icicle Pass yet",
                scope=dict(place="p-glacier"),
            ),
            dict(
                key="note:r2-plan-b",
                kind="setting",
                text="I have a plan for the Icicle Pass",
                quote="I have a plan for the Icicle Pass",
                scope=dict(place="p-glacier"),
            ),
        ),
        (
            "r2-en-have-suggestion-same-names",
            dict(
                key="note:r2-sug-a",
                kind="setting",
                text="I don't have the Icicle Pass yet",
                quote="I don't have the Icicle Pass yet",
                names=["Icicle Pass"],
            ),
            dict(
                key="note:r2-sug-b",
                kind="setting",
                text="I have a suggestion about the Icicle Pass",
                quote="I have a suggestion about the Icicle Pass",
                names=["Icicle Pass"],
            ),
        ),
        (
            "r2-zh-you-yiwen-same-place",
            dict(
                key="note:r2-yw-a",
                kind="setting",
                text="没有瑞士半价卡",
                quote="没有瑞士半价卡",
                scope=dict(place="p-glacier"),
            ),
            dict(
                key="note:r2-yw-b",
                kind="setting",
                text="瑞士半价卡有疑问",
                quote="瑞士半价卡有疑问",
                scope=dict(place="p-glacier"),
            ),
        ),
        (
            "r2-zh-you-bianhua-same-names",
            dict(
                key="note:r2-bh-a",
                kind="setting",
                text="我现在拿不到冰川通票 X",
                quote="我现在拿不到冰川通票 X",
                names=["冰川通票 X"],
            ),
            dict(
                key="note:r2-bh-b",
                kind="setting",
                text="冰川通票 X 的情况有变化",
                quote="冰川通票 X 的情况有变化",
                names=["冰川通票 X"],
            ),
        ),
        (
            "r2-zh-you-jianyi-same-names",
            dict(
                key="note:r2-jy-a",
                kind="setting",
                text="没有瑞士半价卡",
                quote="没有瑞士半价卡",
                names=["瑞士半价卡"],
            ),
            dict(
                key="note:r2-jy-b",
                kind="setting",
                text="瑞士半价卡有建议要改",
                quote="瑞士半价卡有建议要改",
                names=["瑞士半价卡"],
            ),
        ),
        (
            "r2-zh-lift-still-to-confirm-same-names",
            dict(
                key="note:r2-cfm-a",
                kind="setting",
                text="雪场 A 缆车不开放",
                quote="雪场 A 缆车不开放",
                names=["雪场 A 缆车"],
            ),
            dict(
                key="note:r2-cfm-b",
                kind="setting",
                text="雪场 A 缆车开放的事还要确认",
                quote="雪场 A 缆车开放的事还要确认",
                names=["雪场 A 缆车"],
            ),
        ),
        (
            "r2-mm-dd-different-dates-plain",
            dict(
                key="note:r2-dt1-a",
                kind="setting",
                text="缆车 11-19 不开放",
                quote="缆车 11-19 不开放",
            ),
            dict(
                key="note:r2-dt1-b",
                kind="setting",
                text="缆车 11-20 开放",
                quote="缆车 11-20 开放",
            ),
        ),
        (
            "r2-mm-dd-different-dates-same-place",
            dict(
                key="note:r2-dt2-a",
                kind="setting",
                text="雪场 A 缆车 11-19 之后不开放",
                quote="雪场 A 缆车 11-19 之后不开放",
                scope=dict(place="p-glacier"),
            ),
            dict(
                key="note:r2-dt2-b",
                kind="setting",
                text="雪场 A 缆车 11-20 照常开放",
                quote="雪场 A 缆车 11-20 照常开放",
                scope=dict(place="p-glacier"),
            ),
        ),
        (
            "r2-zh-month-day-different-dates",
            dict(
                key="note:r2-dt3-a",
                kind="setting",
                text="2 月 20 日缆车不开放",
                quote="2 月 20 日缆车不开放",
            ),
            dict(
                key="note:r2-dt3-b",
                kind="setting",
                text="2 月 22 日缆车开放",
                quote="2 月 22 日缆车开放",
            ),
        ),
        (
            "r2-bool-distinct-entity-same-place",
            dict(
                key="note:r2-bool-a",
                kind="setting",
                value=False,
                text="青年卡持有",
                quote="青年卡持有",
                scope=dict(place="p-glacier"),
            ),
            dict(
                key="note:r2-bool-b",
                kind="setting",
                value=True,
                text="学生卡办好了",
                quote="学生卡办好了",
                scope=dict(place="p-glacier"),
            ),
        ),
    ],
)
def test_block1_c1_2_d74_false_positive_counterexamples(cj_service, case_id, item1, item2):
    owner = f"cj-{case_id}"
    t2 = _turn_pair(cj_service, owner, item1, item2)
    assert t2["possible_contradictions"] == [], f"{case_id} falsely flagged: {t2['possible_contradictions']}"
    assert cj_service.state(owner, view="ledger")["possible_contradictions"] == []


@pytest.mark.parametrize(
    "case_id,item1,item2",
    [
        # names overlap + bool flip
        (
            "pos-names-bool-glacier-pass-x",
            dict(
                key="note:pass-old",
                kind="setting",
                names=["冰川通票 X"],
                value=False,
                text="我现在拿不到冰川通票 X",
                quote="我现在拿不到冰川通票 X",
            ),
            dict(
                key="note:pass-new",
                kind="setting",
                names=["冰川通票 X"],
                value=True,
                text="已经有冰川通票 X 了",
                quote="已经有冰川通票 X 了",
            ),
        ),
        # names overlap (trimmed + casefolded) + bool flip (True -> False)
        (
            "pos-names-casefold-bool-icicle",
            dict(
                key="note:icicle-old",
                kind="setting",
                names=["  Icicle Pass  "],
                value=True,
                text="持有 Icicle Pass",
                quote="持有 Icicle Pass",
            ),
            dict(
                key="note:icicle-new",
                kind="setting",
                names=["icicle pass"],
                value=False,
                text="没有 Icicle Pass",
                quote="没有 Icicle Pass",
            ),
        ),
        # names overlap + enum flip on overlapping date scope
        (
            "pos-names-enum-lift-overlapping-dates",
            dict(
                key="note:lift-old",
                kind="setting",
                names=["雪场 A 缆车"],
                value="closed",
                text="雪场 A 缆车 2027-02-20 不开放",
                quote="雪场 A 缆车 2027-02-20 不开放",
                scope=dict(start="2027-02-20", end="2027-02-22", place="p-glacier"),
            ),
            dict(
                key="note:lift-new",
                kind="setting",
                names=["雪场 A 缆车"],
                value="open",
                text="雪场 A 缆车 2027-02-20 照常开放",
                quote="雪场 A 缆车 2027-02-20 照常开放",
                scope=dict(start="2027-02-20", end="2027-02-20", place="p-glacier"),
            ),
        ),
        # names overlap + case/whitespace-normalized enum flip
        (
            "pos-names-enum-swiss-half-casefold",
            dict(
                key="note:half-old",
                kind="setting",
                names=["瑞士半价卡"],
                value="  MISSING  ",
                text="没有瑞士半价卡",
                quote="没有瑞士半价卡",
            ),
            dict(
                key="note:half-new",
                kind="setting",
                names=["瑞士半价卡"],
                value="Held",
                text="已持有瑞士半价卡",
                quote="已持有瑞士半价卡",
            ),
        ),
    ],
)
def test_block1_c1_1_direct_opposite_positive_matrix(cj_service, case_id, item1, item2):
    owner = f"cj-{case_id}"
    t2 = _turn_pair(cj_service, owner, item1, item2)
    assert len(t2["possible_contradictions"]) == 1, f"{case_id} missed opposite: {t2['possible_contradictions']}"
    assert t2["possible_contradictions"][0].get("basis") == "direct_opposite_facts"


@pytest.mark.parametrize(
    "case_id,key,item_val,fact_val,scope",
    [
        ("cross-table-bool", "pass:swiss-half", False, True, {}),
        (
            "cross-table-enum",
            "lift:glacier-a",
            "closed",
            "open",
            dict(start="2027-02-20", end="2027-02-20"),
        ),
    ],
)
def test_block1_c1_1_cross_table_item_fact_exact_key_opposite(cj_service, case_id, key, item_val, fact_val, scope):
    owner = f"cj-{case_id}"
    t_seed = cj_service.turn(owner, "建立 2027 虚构行程框架。", f"{owner}-seed", speaker="u1")
    d = cj_service.propose(owner, ctx_id=t_seed["ctx_id"], base_version=0, plan=_alpine_plan(), idempotency_key=f"{owner}-seed")
    cj_service.commit(owner, d["draft_id"], f"{owner}-seed", accept_unverified=True)

    t1 = cj_service.turn(
        owner,
        f"初始状态记录 {key}。",
        f"{owner}-m1",
        speaker="u1",
        nature="user_verbatim",
        native_ref=f"msg:{owner}-m1",
        record=dict(
            items=[
                dict(
                    key=key,
                    kind="constraint",
                    value=item_val,
                    text=f"{key} 初始状态",
                    quote=f"初始状态记录 {key}。",
                    strength="must",
                    subject=["u1"],
                    scope=scope,
                    source=dict(event="this", basis="user_explicit"),
                )
            ]
        ),
    )
    assert not t1["recorded"]["not_recorded"], t1["recorded"]

    t2 = cj_service.turn(
        owner,
        f"后续事实更新 {key}。",
        f"{owner}-m2",
        speaker="u1",
        nature="user_verbatim",
        native_ref=f"msg:{owner}-m2",
        record=dict(
            facts=[
                dict(
                    key=key,
                    value=fact_val,
                    text=f"{key} 最新事实",
                    subject=["u1"],
                    scope=scope,
                    true_from="2027-02-10T10:00:00+01:00",
                    invalidated_by="user_update",
                    source=dict(event="this", basis="user_explicit"),
                )
            ]
        ),
    )
    assert not t2["recorded"]["not_recorded"], t2["recorded"]
    assert len(t2["possible_contradictions"]) == 1
    hit = t2["possible_contradictions"][0]
    assert hit.get("basis") == "direct_opposite_facts"
    assert any(rid.startswith("I-") for rid in hit["item_ids"])
    assert any(rid.startswith("F-") for rid in hit["item_ids"])


@pytest.mark.parametrize(
    "left,right",
    [
        ("open", "closed"),
        ("available", "unavailable"),
        ("eligible", "ineligible"),
        ("valid", "expired"),
        ("held", "missing"),
        ("yes", "no"),
        ("going", "not_going"),
        ("active", "inactive"),
        ("true", "false"),
    ],
)
def test_block1_c1_1_all_nine_opposite_value_pairs_symmetric(cj_service, left, right):
    from tripwright.contradictions import OPPOSITE_VALUE_PAIRS, is_direct_opposite

    assert len(OPPOSITE_VALUE_PAIRS) == 9
    assert frozenset({left, right}) in OPPOSITE_VALUE_PAIRS

    # Symmetric forward and reverse checks through real turn() pipeline
    for direction, v1, v2 in (("fwd", left, right), ("rev", right, left)):
        owner = f"cj-enum-{left}-{direction}"
        t2 = _turn_pair(
            cj_service,
            owner,
            dict(key=f"note:e-{left}-1", kind="setting", names=[f"实体-{left}"], value=v1, text=f"{left}:{v1}", quote=f"{left}:{v1}"),
            dict(key=f"note:e-{left}-2", kind="setting", names=[f"实体-{left}"], value=v2, text=f"{left}:{v2}", quote=f"{left}:{v2}"),
        )
        assert len(t2["possible_contradictions"]) == 1, f"{left}/{right} ({direction}) missed"
        assert t2["possible_contradictions"][0].get("basis") == "direct_opposite_facts"

    # Case/whitespace symmetry and identical-value non-contradiction
    rec_a = {"key": "k:enum", "kind": "constraint", "value": f" {left.upper()} "}
    rec_b = {"key": "k:enum", "kind": "constraint", "value": f" {right} "}
    assert is_direct_opposite(rec_a, rec_b) is True
    assert is_direct_opposite(rec_b, rec_a) is True
    assert is_direct_opposite(rec_a, {"key": "k:enum", "kind": "constraint", "value": left}) is False
    assert is_direct_opposite(rec_b, {"key": "k:enum", "kind": "constraint", "value": right}) is False


def test_block1_c1_2_d107_structured_negative_controls(cj_service):
    from tripwright.contradictions import is_direct_opposite

    # 1. Non-overlapping date scopes (2027-11-19 vs 2027-11-20) even with same names & opposite enum -> 0 conflicts
    t_dates = _turn_pair(
        cj_service,
        "cj-neg-dates",
        dict(
            key="note:lift-1119",
            kind="setting",
            names=["雪场 A 缆车"],
            value="closed",
            text="11-19 缆车不开放",
            quote="11-19 缆车不开放",
            scope=dict(start="2027-11-19", end="2027-11-19"),
        ),
        dict(
            key="note:lift-1120",
            kind="setting",
            names=["雪场 A 缆车"],
            value="open",
            text="11-20 缆车开放",
            quote="11-20 缆车开放",
            scope=dict(start="2027-11-20", end="2027-11-20"),
        ),
    )
    assert t_dates["possible_contradictions"] == []
    assert cj_service.state("cj-neg-dates", view="ledger")["possible_contradictions"] == []

    # 2. Disjoint subjects (u1 vs u2) even with same names & bool flip -> 0 conflicts
    t_subj = _turn_pair(
        cj_service,
        "cj-neg-subject",
        dict(
            key="note:pass-u1",
            kind="setting",
            names=["冰川通票 X"],
            value=False,
            subject=["u1"],
            text="Lin 没有冰川通票 X",
            quote="Lin 没有冰川通票 X",
        ),
        dict(
            key="note:pass-u2",
            kind="setting",
            names=["冰川通票 X"],
            value=True,
            subject=["u2"],
            text="Bo 有冰川通票 X",
            quote="Bo 有冰川通票 X",
        ),
    )
    assert t_subj["possible_contradictions"] == []

    # 3. Non-opposite string values even with identical names -> 0 conflicts
    for idx, (val1, val2) in enumerate((("cautious", "proactive"), ("question", "plan"))):
        t_str = _turn_pair(
            cj_service,
            f"cj-neg-nonopp-{idx}",
            dict(key=f"note:no-{idx}-a", kind="setting", names=["冰川通票 X"], value=val1, text=f"状态 {val1}", quote=f"状态 {val1}"),
            dict(key=f"note:no-{idx}-b", kind="setting", names=["冰川通票 X"], value=val2, text=f"状态 {val2}", quote=f"状态 {val2}"),
        )
        assert t_str["possible_contradictions"] == []

    # 4. Prose-only value=None even with shared names AND shared scope.place -> 0 conflicts
    t_prose = _turn_pair(
        cj_service,
        "cj-neg-prose-only",
        dict(
            key="note:prose-a",
            kind="setting",
            names=["雪场 A 缆车"],
            scope=dict(place="p-glacier"),
            text="雪场 A 缆车不开放",
            quote="雪场 A 缆车不开放",
        ),
        dict(
            key="note:prose-b",
            kind="setting",
            names=["雪场 A 缆车"],
            scope=dict(place="p-glacier"),
            text="雪场 A 缆车照常开放",
            quote="雪场 A 缆车照常开放",
        ),
    )
    assert t_prose["possible_contradictions"] == []

    # 5. System setting save_mode (and source:* prefix) -> 0 conflicts even on opposite values
    t_sys = _turn_pair(
        cj_service,
        "cj-neg-save-mode",
        dict(key="save_mode", kind="setting", value="cautious", strength="prefer", text="保存模式改为保守", quote="保存模式改为保守"),
        dict(key="save_mode", kind="setting", value="proactive", strength="prefer", text="保存模式改为积极", quote="保存模式改为积极"),
    )
    assert t_sys["possible_contradictions"] == []
    assert is_direct_opposite(
        {"key": "save_mode", "kind": "setting", "value": False},
        {"key": "save_mode", "kind": "setting", "value": True},
    ) is False
    assert is_direct_opposite(
        {"key": "source:realtime", "kind": "setting", "value": "active"},
        {"key": "source:realtime", "kind": "setting", "value": "inactive"},
    ) is False

    # 6. Cross-type values, substring non-exact strings, and empty key/names -> 0 conflicts
    assert is_direct_opposite(
        {"key": "k:type", "kind": "constraint", "value": True},
        {"key": "k:type", "kind": "constraint", "value": "false"},
    ) is False
    assert is_direct_opposite(
        {"key": "k:type", "kind": "constraint", "value": 0},
        {"key": "k:type", "kind": "constraint", "value": 1},
    ) is False
    assert is_direct_opposite(
        {"key": "k:type", "kind": "constraint", "value": False},
        {"key": "k:type", "kind": "constraint", "value": 1},
    ) is False
    assert is_direct_opposite(
        {"key": "k:sub", "kind": "constraint", "value": "not open"},
        {"key": "k:sub", "kind": "constraint", "value": "open"},
    ) is False
    assert is_direct_opposite(
        {"key": "   ", "kind": "constraint", "names": ["", "  "], "value": False},
        {"key": "   ", "kind": "constraint", "names": ["", "  "], "value": True},
    ) is False


def test_block1_record_link_verbatim_alignment_and_missing_key_receipt(cj_service):
    _seed(cj_service)
    # 2a: nature="user_verbatim" without native_ref downgrades receipt to host_restatement (by design),
    # and MUST align source.nature="user_verbatim" on event="this" instead of rejecting the record.
    t_downgraded = cj_service.turn(
        OWNER,
        "周六上午想去北坡缆车。",
        "b1-2a-down",
        speaker="u1",
        nature="user_verbatim",
        record=dict(
            items=[
                dict(
                    key="north-lift",
                    kind="preference",
                    text="周六上午想去北坡缆车",
                    quote="周六上午想去北坡缆车。",
                    strength="prefer",
                    subject=["u1"],
                    source=dict(event="this", nature="user_verbatim", basis="user_explicit"),
                )
            ]
        ),
    )
    assert t_downgraded["receipt"]["nature"] == "host_restatement"
    assert t_downgraded["receipt"]["verbatim"] is False
    assert "native_ref" in (t_downgraded["receipt"].get("note") or "")
    assert t_downgraded["recorded"]["not_recorded"] == []
    assert len(t_downgraded["recorded"]["changed"]) == 1

    # 2a control: with native_ref, stays user_verbatim & verbatim=True
    t_verbatim = cj_service.turn(
        OWNER,
        "下午想回小镇吃热汤。",
        "b1-2a-ok",
        speaker="u1",
        nature="user_verbatim",
        native_ref="msg:2027-ok",
        record=dict(
            items=[
                dict(
                    key="hot-soup",
                    kind="preference",
                    text="下午回小镇吃热汤",
                    quote="下午想回小镇吃热汤。",
                    strength="prefer",
                    subject=["u1"],
                    source=dict(event="this", nature="user_verbatim", basis="user_explicit"),
                )
            ]
        ),
    )
    assert t_verbatim["receipt"]["nature"] == "user_verbatim"
    assert t_verbatim["receipt"]["verbatim"] is True
    assert t_verbatim["recorded"]["not_recorded"] == []

    # 2b: missing key / empty key produces readable not_recorded AND surfaces reason in after_first_part
    t_missing = cj_service.turn(
        OWNER,
        "晚饭不想太晚。",
        "b1-2b-miss",
        speaker="u1",
        record=dict(
            items=[
                dict(
                    kind="preference",
                    text="晚饭不想太晚",
                    quote="晚饭不想太晚。",
                    strength="prefer",
                    subject=["u1"],
                    source=dict(event="this", basis="user_explicit"),
                )
            ]
        ),
    )
    assert t_missing["recorded"]["not_recorded"]
    reason = t_missing["recorded"]["not_recorded"][0]["reason"]
    assert "key" in reason
    assert reason in t_missing["after_first_part"]

    t_empty_key = cj_service.turn(
        OWNER,
        "早餐早点吃。",
        "b1-2b-empty",
        speaker="u1",
        record=dict(
            items=[
                dict(
                    key="   ",
                    kind="preference",
                    text="早餐早点吃",
                    quote="早餐早点吃。",
                    strength="prefer",
                    subject=["u1"],
                    source=dict(event="this", basis="user_explicit"),
                )
            ]
        ),
    )
    assert t_empty_key["recorded"]["not_recorded"]
    assert "key" in t_empty_key["recorded"]["not_recorded"][0]["reason"]


def test_block1_compact_contradiction_notices_and_outer_note(cj_service):
    _seed(cj_service)
    # Same-message undeclared overlap creates a possible contradiction notice
    t = cj_service.turn(
        OWNER,
        "周六晚上想去泡温泉。周六晚上想去夜滑。",
        "b1-compact",
        speaker="u1",
        nature="user_verbatim",
        native_ref="msg:b1-compact",
        record=dict(
            items=[
                dict(
                    key="spa",
                    kind="preference",
                    text="周六晚上泡温泉",
                    quote="周六晚上想去泡温泉",
                    strength="prefer",
                    subject=["u1"],
                    scope=dict(start="2027-02-20", end="2027-02-20"),
                    source=dict(event="this", basis="user_explicit"),
                ),
                dict(
                    key="night-ski",
                    kind="preference",
                    text="周六晚上夜滑",
                    quote="周六晚上想去夜滑",
                    strength="prefer",
                    subject=["u1"],
                    scope=dict(start="2027-02-20", end="2027-02-20"),
                    source=dict(event="this", basis="user_explicit"),
                ),
            ]
        ),
    )
    assert len(t["possible_contradictions"]) == 1
    assert "possible_contradictions_note" in t
    turn_entry = t["possible_contradictions"][0]
    # Per-entry boilerplate is lifted to possible_contradictions_note in turn()
    assert "resolve" not in turn_entry and "default" not in turn_entry and "readings" not in turn_entry
    assert len(turn_entry["item_ids"]) == 2 and len(turn_entry["quotes"]) == 2
    assert len(json.dumps(turn_entry, ensure_ascii=False)) < 260


# --- Block 2: R-30 server-side verification ledger (G5-1..G5-4) ----------------------------------------------

def test_block2_g5_1_date_tier_price_auto_scan_idempotent_and_verified_exclusion(cj_service, monkeypatch):
    """G5-1: unverified date-tier ski ticket note in plan is auto-logged idempotently by propose,
    excluded once verified with web_evidence, and routed to verify_todo + researcher dispatch (never ask)."""
    _pin_clock(monkeypatch, "2027-03-20T10:00:00+01:00")
    t0 = cj_service.turn(OWNER, "建 2027 复活节冰川行程。", "g51-seed", speaker="u1")
    plan = _alpine_plan(
        start="2027-03-29",
        end="2027-03-31",
        day_notes="2027-03-29 春季档雪票价格还没核。",
        block_note="全山一日雪票分档价未核。",
    )
    d1 = cj_service.propose(OWNER, ctx_id=t0["ctx_id"], base_version=0, plan=plan, idempotency_key="g51-p1")
    assert d1["status"] == "proposed"
    assert "verify_triage" in d1 and len(d1["verify_triage"]) <= 140
    checks_after_p1 = [c for c in cj_service.store.all("pending_checks", OWNER) if c.get("source_ref")]
    assert len(checks_after_p1) == 2
    assert all(c["resolver"] == "agent" for c in checks_after_p1)

    # commit() MUST succeed (auto-scan did not dirty journal / ledger digest)
    committed = cj_service.commit(OWNER, d1["draft_id"], "g51-c1", accept_unverified=True)
    assert committed["accepted"] is True

    # Re-proposing the same unverified notes is idempotent (0 duplicates, 0 bytes verify_triage)
    t1 = cj_service.turn(OWNER, "今天先看看安排。", "g51-t1", speaker="u1")
    assert "verify_todo" in t1 and len(t1["verify_todo"]) == 2
    assert any(d["role"] == "tripwright-researcher" for d in t1["flow"]["dispatch"])
    assert all(a["id"] not in {c["id"] for c in checks_after_p1} for a in t1["ask"])

    d2 = cj_service.propose(OWNER, ctx_id=t1["ctx_id"], base_version=t1["base_version"], plan=plan, idempotency_key="g51-p2")
    assert "verify_triage" not in d2
    assert len([c for c in cj_service.store.all("pending_checks", OWNER) if c.get("source_ref")]) == 2

    # Verified-block exclusion: when active counts_as_checked price web_evidence covers p-glacier, a new unverified
    # price note on p-glacier is NOT auto-logged.
    ev = dict(
        id="EV-g51-price",
        kind="web",
        type="price",
        place_id="p-glacier",
        facts=["price"],
        source="glacier.example.invalid",
        url="https://glacier.example.invalid/preise#spring-2027",
        quote="Spring 2027 adult day pass EUR 68.50",
        claim="Spring 2027 adult day pass EUR 68.50",
        read_from="page",
        quote_found=True,
        counts_as_checked=True,
        fetched_at="2027-03-20T09:50:00+01:00",
        valid_until="2027-04-20T09:50:00+01:00",
        stale=False,
        synthetic=False,
    )
    cj_service.store.put("evidence", OWNER, ev, insert=True)
    plan_v = deepcopy(plan)
    plan_v["places"][1]["notes"] = "雪票价格没核"
    d3 = cj_service.propose(OWNER, ctx_id=t1["ctx_id"], base_version=t1["base_version"], plan=plan_v, idempotency_key="g51-p3")
    assert "verify_triage" not in d3
    assert all(c.get("source_ref") != "plan:place:p-glacier:notes" for c in cj_service.store.all("pending_checks", OWNER))


def test_block2_g5_2_closing_window_72h_priority_and_lazy_schedule_warning(cj_service, monkeypatch):
    """G5-2: 48-72h card review closing window sorts #1 ahead of later/lower-tier items;
    lazy day-before-trip schedule on a card/pass check returns non-blocking schedule_warnings."""
    _pin_clock(monkeypatch, "2027-02-10T10:00:00+01:00")
    _seed(cj_service, _alpine_plan(start="2027-02-20", end="2027-02-22"))

    # Add three agent checks: (1) tier-3 weather far away, (2) tier-1 card closing in 56h, (3) lazy day-before card check
    t = cj_service.turn(
        OWNER,
        "记几条待核事项。",
        "g52-add",
        speaker="u1",
        record=dict(
            pending_checks=[
                _pending_payload(
                    "山顶租雪具门店价格表",
                    resolver="agent",
                    priority_tier=3,
                    deadline="2027-02-19",
                ),
                _pending_payload(
                    "阿尔卑斯州立学生雪卡线上审核关窗（需英文在读证明）",
                    resolver="agent",
                    priority_tier=1,
                    deadline="2027-02-12T18:00:00+01:00",
                ),
                _pending_payload(
                    "青年铁路半价卡办卡资格与审核期",
                    resolver="agent",
                    priority_tier=1,
                    due_at="2027-02-19T10:00:00+01:00",
                    scope=dict(start="2027-02-20", end="2027-02-20"),
                ),
            ]
        ),
    )
    assert t["recorded"]["not_recorded"] == []
    # Non-blocking lazy schedule warning on the day-before-trip tier-1 check
    warns = t["recorded"].get("schedule_warnings") or []
    assert any(w["code"] == "lazy_day_before_schedule" for w in warns)

    # verify_todo puts the 56h-window card check first with urgent_72h=True, and NEVER leaks into ask
    assert "verify_todo" in t and len(t["verify_todo"]) == 3
    first = t["verify_todo"][0]
    assert "学生雪卡" in first["what"] and first["urgent_72h"] is True and first["tier"] == 1
    assert all(entry.get("resolver") != "agent" for entry in t["ask"])


def test_block2_place_auto_scan_not_urgent_and_ranks_after_real_24h_deadline(cj_service, monkeypatch):
    """Auto-scanned place-level unverified price note on a trip 10 days away must anchor due_at to trip_start
    (urgent_72h=False) and rank strictly behind a host-recorded tier-1 check with a real 24h closing deadline."""
    _pin_clock(monkeypatch, "2027-02-10T10:00:00+01:00")
    plan = _alpine_plan(start="2027-02-20", end="2027-02-22")
    plan["places"][1]["price"] = {"note": "票价没核"}

    t0 = cj_service.turn(OWNER, "建立距出发 10 天的冰川滑雪计划。", "place-due-seed", speaker="u1")
    d = cj_service.propose(OWNER, ctx_id=t0["ctx_id"], base_version=0, plan=plan, idempotency_key="place-due-p1")
    assert d["status"] == "proposed"
    committed = cj_service.commit(OWNER, d["draft_id"], "place-due-c1", accept_unverified=True)
    assert committed["accepted"] is True

    # Host records a real tier-1 check closing in 24 hours (2027-02-11T10:00:00+01:00)
    t1 = cj_service.turn(
        OWNER,
        "补充一条 24 小时内关窗的办卡待核。",
        "place-due-t1",
        speaker="u1",
        record=dict(
            pending_checks=[
                _pending_payload(
                    "青年滑雪通票线上审核 24h 关窗",
                    resolver="agent",
                    priority_tier=1,
                    deadline="2027-02-11T10:00:00+01:00",
                )
            ]
        ),
    )
    assert t1["recorded"]["not_recorded"] == []
    todos = t1.get("verify_todo") or []
    assert len(todos) == 2
    auto_item = next(item for item in todos if item.get("ref") == "plan:place:p-glacier:price_note")
    host_item = next(item for item in todos if "24h 关窗" in item["what"])
    assert auto_item["urgent_72h"] is False
    assert auto_item.get("deadline") == "2027-02-20T09:00:00+00:00"
    assert host_item["urgent_72h"] is True
    assert todos.index(host_item) < todos.index(auto_item)

    # Dateless synthetic plan falls back cleanly to due_at=None with urgent_72h=False
    from tripwright.verify_ledger import build_verify_todos, scan_plan_unverified

    dateless_owner = "cj-dateless"
    created, _ = scan_plan_unverified(
        cj_service.store,
        dateless_owner,
        {"places": [{"id": "p-x", "name": "无日期雪场", "price": {"note": "票价没核"}}]},
        event_id="E-dateless",
        at="2027-02-10T10:00:00+01:00",
    )
    assert len(created) == 1
    row = cj_service.store.get("pending_checks", dateless_owner, created[0])
    assert row["due_at"] is None
    dateless_todos = build_verify_todos(cj_service.store, dateless_owner, "2027-02-10T10:00:00+01:00")
    assert len(dateless_todos) == 1 and dateless_todos[0]["urgent_72h"] is False


def test_block2_g5_3_holiday_unreleased_silent_before_recheck_then_todo_never_ask(cj_service, monkeypatch):
    """G5-3: unreleased holiday timetable stays silent before recheck_on, enters verify_todo on/after recheck_on,
    triggers researcher dispatch, and never bothers the user in turn.ask."""
    _pin_clock(monkeypatch, "2027-04-01T09:00:00+02:00")
    _seed(cj_service, _alpine_plan(start="2027-05-01", end="2027-05-03"))

    t_add = cj_service.turn(
        OWNER,
        "2027-05-01 法定假日缆车与接驳巴士专表官方还没公布，4 月 15 日后再查。",
        "g53-add",
        speaker="u1",
        record=dict(
            pending_checks=[
                _pending_payload(
                    "2027-05-01 法定假日缆车与接驳巴士专表",
                    resolver="unreleased",
                    recheck_on="2027-04-15",
                    deadline="2027-04-28",
                    priority_tier=2,
                )
            ]
        ),
    )
    assert t_add["recorded"]["not_recorded"] == []
    # Before recheck_on (2027-04-01): 0-byte silence in verify_todo AND never in ask
    assert "verify_todo" not in t_add
    assert all("法定假日" not in a.get("say", "") for a in t_add["ask"])

    # On/after recheck_on (2027-04-16): enters verify_todo + researcher dispatch, STILL never in ask
    _pin_clock(monkeypatch, "2027-04-16T09:00:00+02:00")
    t_due = cj_service.turn(OWNER, "看看五一假期行程。", "g53-due", speaker="u1")
    assert "verify_todo" in t_due and len(t_due["verify_todo"]) == 1
    assert t_due["verify_todo"][0]["resolver"] == "unreleased"
    assert t_due["verify_todo"][0]["recheck_on"] == "2027-04-15"
    assert any(d["role"] == "tripwright-researcher" for d in t_due["flow"]["dispatch"])
    assert all("法定假日" not in a.get("say", "") for a in t_due["ask"])


def test_block2_g5_4_user_only_pass_activation_asks_once_and_splits_trip_pages(cj_service, monkeypatch, tmp_path):
    """G5-4: private pass activation date (resolver='user') enters turn.ask once, stays out of verify_todo,
    and renders under '要你确认 / Needs your input' while agent/unreleased checks render under
    '我们在核（不用你管） / We're checking' on both share_site and build_site."""
    _pin_clock(monkeypatch, "2027-02-10T10:00:00+01:00")
    plan = _alpine_plan(start="2027-02-20", end="2027-02-22")
    _seed(cj_service, plan)

    t1 = cj_service.turn(
        OWNER,
        "我手头有一张 30 天滚动区段通票，第 18 天跨区段用不用补票？",
        "g54-1",
        speaker="u1",
        record=dict(
            pending_checks=[
                _pending_payload(
                    "你那张 30 天滚动区段通票是哪天首次刷卡激活的？（决定第 18 天是否仍在有效期内）",
                    resolver="user",
                    default_choice="暂按未过期排",
                    deadline="2027-02-18",
                ),
                _pending_payload(
                    "2027-02-20 冰川缆车官网分档票价",
                    resolver="agent",
                    deadline="2027-02-15",
                ),
                _pending_payload(
                    "2027-02-22 接驳巴士春季微调表",
                    resolver="unreleased",
                    recheck_on="2027-02-16",
                ),
            ]
        ),
    )
    assert t1["recorded"]["not_recorded"] == []
    user_asks = [a for a in t1["ask"] if "首次刷卡激活" in a.get("say", "")]
    assert len(user_asks) == 1 and user_asks[0].get("resolver") == "user"
    # verify_todo has ONLY the agent check (not user, not unreleased before recheck_on)
    assert len(t1.get("verify_todo") or []) == 1
    assert "分档票价" in t1["verify_todo"][0]["what"]

    # Next user turn: user-only check asked once already -> stays quiet
    t2 = cj_service.turn(OWNER, "顺便看看晚饭吃什么。", "g54-2", speaker="u1")
    assert all("首次刷卡激活" not in a.get("say", "") for a in t2["ask"])

    # share_site splits pending checks into two clean subsections
    all_checks = cj_service.store.all("pending_checks", OWNER)
    out = share_site(plan, tmp_path / "share", extras={"pending_checks": all_checks}, now=datetime(2027, 2, 10, 10, 0, tzinfo=timezone.utc))
    home = (out["out"] / "index.html").read_text(encoding="utf-8")
    assert "我们在核（不用你管）" in home and "We&#39;re checking" in home
    assert "要你确认" in home and "Needs your input" in home
    checking_part = home.split('data-group="checking"', 1)[1].split('data-group="user"', 1)[0]
    user_part = home.split('data-group="user"', 1)[1]
    assert "冰川缆车官网分档票价" in checking_part and "春季微调表" in checking_part
    assert "首次刷卡激活" not in checking_part
    assert "首次刷卡激活" in user_part and "暂按未过期排" in user_part
    assert "冰川缆车官网分档票价" not in user_part

    # Without pending_checks, share_site omits the pending section completely (0 extra bytes)
    plain_pages, _ = render_pages(plan, Rules.of(plan, redact=False), now=datetime(2027, 2, 10, 10, 0, tzinfo=timezone.utc))
    assert 'id="pending"' not in plain_pages["index.html"]

    # build_site also splits checking out of Pending decisions
    site_dir = build_site(cj_service, OWNER, tmp_path / "site", now=datetime(2027, 2, 10, 10, 0, tzinfo=timezone.utc))
    site_html = (site_dir / "index.html").read_text(encoding="utf-8")
    deciding_sec = site_html.split("Pending decisions", 1)[1].split("Unverified facts", 1)[0]
    unverified_sec = site_html.split("Unverified facts", 1)[1]
    assert "首次刷卡激活" in deciding_sec and "冰川缆车官网分档票价" not in deciding_sec
    assert "我们在核（不用你管）" in unverified_sec and "冰川缆车官网分档票价" in unverified_sec
    # When legacy `pending` is empty, INDEX does NOT emit an empty "要你确认 / Needs your input" heading
    assert "<h3>" not in unverified_sec.split("我们在核（不用你管）", 1)[1]

    # When a legacy open pending check (resolver=None, urgency=None) exists, INDEX renders the matching heading
    cj_service.store.put(
        "pending_checks",
        OWNER,
        dict(
            id="P-legacy-input",
            question="旧版待确认事项",
            due_at="2027-02-19T09:00:00+01:00",
            responsible="user",
            subject=["u1"],
            scope={},
            source=dict(event="E-legacy", basis="agent_inference"),
            status="open",
            consequence="出行前需确认",
            alternative="先按默认排",
        ),
        insert=True,
    )
    site_dir2 = build_site(cj_service, OWNER, tmp_path / "site2", now=datetime(2027, 2, 10, 10, 0, tzinfo=timezone.utc))
    unverified_sec2 = (site_dir2 / "index.html").read_text(encoding="utf-8").split("Unverified facts", 1)[1]
    assert "要你确认" in unverified_sec2 and "Needs your input" in unverified_sec2
    assert unverified_sec2.index("要你确认") < unverified_sec2.index("旧版待确认事项")


def test_block2_verify_todo_zero_bytes_when_empty(cj_service, monkeypatch):
    _pin_clock(monkeypatch, "2027-02-10T10:00:00+01:00")
    _seed(cj_service)
    t_empty = cj_service.turn(OWNER, "今天天气不错。", "empty-todo", speaker="u1")
    assert "verify_todo" not in t_empty
    t_one = cj_service.turn(
        OWNER,
        "记一条官网待核。",
        "one-todo",
        speaker="u1",
        record=dict(pending_checks=[_pending_payload("缆车冬季维修公告", resolver="agent", deadline="2027-02-14")]),
    )
    assert t_one["recorded"]["not_recorded"] == []
    assert "verify_todo" in t_one and len(t_one["verify_todo"]) == 1


# --- Block 3 & Block 5: instructions, style guide, calm ask[].say, zero urging words, researcher effort:low --

def test_block3_instructions_style_guide_reply3_lines_and_budgets(cj_service):
    outputs = build(load_sources(ROOT))
    assert promise_problems(outputs) == []

    si = server_instructions()
    assert len(si) <= 1898
    assert "verify_todo" in si and "no reply needed" in si and "user's language" in si

    sources = load_sources(ROOT)
    assert len(sources.core.steps) == 6 and len(sources.core.always) == 6

    skill_text = outputs["skills/tripwright-main/SKILL.md"]
    assert len(skill_text.encode("utf-8")) <= 14299
    # 274-char style guide + updated tier line-cap + two REPLY3 §4 lines
    assert "像熟悉路况的同行人直接说怎么走" in skill_text
    assert "0/1 档正文最多 12 行，2 档整条路线不限行数" in skill_text
    assert "第一段只照 `turn` 回包已有材料直出，推演与深查留给第二段" in skill_text
    assert "子代理报告无论是什么语言，主会话一律用用户的语言答复" in skill_text

    # tools/list global hard cap <= 20,000 B and 7 tools (includes propose.canvases + state(view="canvases") within the +623 B headroom PR #52 reserved)
    tools = asyncio.run(create_server(cj_service).list_tools())
    assert len(tools) == 7
    doc = {"tools": [t.model_dump(by_alias=True, exclude_none=True) for t in tools]}
    assert len(json.dumps(doc, ensure_ascii=False).encode("utf-8")) <= 20000

    # OPEN_FIRST slimmed with action-first style anchor
    assert "条件写在动作前" in OPEN_FIRST["zh"]
    assert "action-first" in OPEN_FIRST["en"]


def test_block3_calm_ask_say_zh_en_partial_fields_and_non_user_silence(cj_service, monkeypatch):
    _pin_clock(monkeypatch, "2027-02-13T21:42:00+01:00")
    _seed(cj_service)

    # Full-field ZH cost_of_delay check
    t_seed = cj_service.turn(
        OWNER,
        "记一笔回程夜车票备忘。",
        "calm-zh-add",
        speaker="u1",
        record=dict(
            pending_checks=[
                _pending_payload(
                    "02-16 因斯布鲁克回维也纳 NJ 447 四人卧铺",
                    urgency="scheduled",
                    cost_of_delay=True,
                    default_choice="第 4 天坐这班",
                    due_at="2027-02-16T20:44:00+01:00",
                    facts=dict(
                        price="EUR 59.90",
                        source="oebb.at",
                        fetched_at="2027-02-13 21:42 CET",
                        free_cancel_until="2027-02-15T20:44:00+01:00",
                    ),
                )
            ]
        ),
    )
    assert t_seed["recorded"]["not_recorded"] == []
    cod_zh = next(e for e in t_seed["ask"] if e.get("cost_of_delay"))
    assert cod_zh["say"].startswith("顺带备忘：")
    assert "现价 EUR 59.90" in cod_zh["say"]
    assert "oebb.at，2027-02-13 21:42 CET 查" in cod_zh["say"]
    assert "目前先按“第 4 天坐这班”排；不改不用回。" in cod_zh["say"]
    assert "style_rule" in cod_zh
    assert not URGING_RE.search(cod_zh["say"])

    # Partial fields (no source, no fetched_at, no deadline) -> zero empty brackets or double punctuation
    t_partial = cj_service.turn(
        OWNER,
        "再记一笔雪票备忘。",
        "calm-partial-add",
        speaker="u1",
        record=dict(
            pending_checks=[
                _pending_payload(
                    "一日雪票",
                    urgency="scheduled",
                    cost_of_delay=True,
                    default_choice="现场买",
                    facts=dict(price="EUR 72.50"),
                )
            ]
        ),
    )
    cod_part = next(e for e in t_partial["ask"] if "一日雪票" in e.get("say", ""))
    assert "（）" not in cod_part["say"] and "()" not in cod_part["say"] and "。。" not in cod_part["say"]
    assert "不改不用回" in cod_part["say"]

    # Non-user turn (from_user=False): ask == [], asked_count untouched, M1 non-user lead in next
    t_setup_en = cj_service.turn(
        OWNER,
        "Add one return rail note.",
        "calm-en-add",
        speaker="u1",
        record=dict(
            pending_checks=[
                _pending_payload(
                    "02-16 return night train",
                    urgency="scheduled",
                    cost_of_delay=True,
                    default_choice="keep NJ 447",
                    facts=dict(price="EUR 59.90", source="oebb.at"),
                )
            ]
        ),
    )
    cod_en = next(e for e in t_setup_en["ask"] if "02-16 return night train" in e.get("say", ""))
    assert cod_en["say"].startswith("FYI (no reply needed):")
    assert 'Keeping "keep NJ 447" as default; just say if you want to switch.' in cod_en["say"]
    assert "()" not in cod_en["say"] and not URGING_RE.search(cod_en["say"])

    # Create a fresh unasked check, then run from_user=False -> must NOT ask and must keep asked_count == 0
    cid = "P-nonuser-check"
    cj_service.store.put(
        "pending_checks",
        OWNER,
        dict(
            id=cid,
            question="02-17 租车押金",
            due_at="2027-02-17T09:00:00+01:00",
            responsible="agent",
            subject=["u1"],
            scope={},
            source=dict(event="E-test", basis="agent_inference"),
            status="open",
            consequence="押金档位不同",
            alternative="基础档",
            urgency="scheduled",
            cost_of_delay=True,
            ask_after="2027-02-13T00:00:00+01:00",
            asked_count=0,
            default_choice="基础档",
            facts=dict(price="EUR 300"),
        ),
        insert=True,
    )
    t_sys = cj_service.turn(OWNER, "巡检唤醒：刷新票价记录。", "sys-wakeup", from_user=False)
    assert t_sys["ask"] == []
    assert "非用户唤醒" in t_sys["next"]
    assert cj_service.store.get("pending_checks", OWNER, cid)["asked_count"] == 0


def test_block3_static_zero_urging_words_across_prompts_and_ask_say(cj_service, monkeypatch):
    _pin_clock(monkeypatch, "2027-02-13T21:42:00+01:00")
    outputs = build(load_sources(ROOT))
    hits = []
    for path, content in outputs.items():
        unquoted = QUOTED_RE.sub("", content)
        for match in URGING_RE.finditer(unquoted):
            hits.append((path, match.group(0)))
    assert hits == [], f"Unexpected unquoted urging words in generated prompts: {hits}"

    # Also verify rendered ZH and EN ask[].say + style_rule (excluding quoted negative examples in style_rule)
    _seed(cj_service)
    for lang_msg, key in (("中文查一下票。", "scan-zh"), ("Check ticket price.", "scan-en")):
        t = cj_service.turn(
            OWNER,
            lang_msg,
            key,
            speaker="u1",
            record=dict(
                pending_checks=[
                    _pending_payload(
                        "2027-02-16 返程票",
                        urgency="scheduled",
                        cost_of_delay=True,
                        default_choice="先保留",
                        facts=dict(price="EUR 59.90", source="oebb.at"),
                    )
                ]
            ),
        )
        cod = next(e for e in t["ask"] if e.get("cost_of_delay"))
        assert not URGING_RE.search(cod["say"])
        assert not URGING_RE.search(QUOTED_RE.sub("", cod.get("style_rule", "")))


def test_block5_researcher_effort_low_only_in_claude_agent():
    outputs = build(load_sources(ROOT))
    claude_researcher = outputs["src/tripwright/agents/generated/claude/tripwright-researcher.md"]
    claude_verifier = outputs["src/tripwright/agents/generated/claude/tripwright-verifier.md"]
    codex_researcher = outputs["src/tripwright/agents/generated/codex/tripwright_researcher.toml"]
    skill_researcher = outputs["skills/tripwright-researcher/SKILL.md"]
    skill_main = outputs["skills/tripwright-main/SKILL.md"]

    head = claude_researcher.split("\n---\n", 1)[0]
    assert "model: sonnet" in head
    assert "effort: low" in head
    assert "background: true" in head
    # Isolated: neither verifier, SKILL.md, nor Codex TOML carries effort: low
    assert "effort: low" not in claude_verifier
    assert "effort: low" not in codex_researcher
    assert "effort: low" not in skill_researcher
    assert "effort: low" not in skill_main
