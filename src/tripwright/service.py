from __future__ import annotations

import asyncio
import json
import os
import re
from contextlib import contextmanager
from datetime import date as Date, timedelta
from typing import Any
from zoneinfo import ZoneInfo

from pydantic import BaseModel, ConfigDict, Field, ValidationError, create_model

from tripwright import agents, consider, packs, policy, version_brief
from tripwright import locks as lock_paths
from tripwright.flow import FULL, PLANNING, SHORT_ROAD, UNDO_HOST, UNDO_SHORT, Flow
from tripwright.checks import check_plan, departure_clock
from tripwright.events import Events
from tripwright.jobs import Jobs
from tripwright.ledger import Carry, Changes, Fact, Item, Ledger, PendingCheck, Proposal, Relation, changes_validation_message
from tripwright.query import QueryRouter, checked_arguments, lookup_failed
from tripwright import catalog, decide, fares, gaps, recall, second_part, standing, stays, trips
from tripwright.render import first_part
from tripwright.render.opening import material as opening_material
from tripwright.repo import files as repo_files, layout, memory, notices, replay
from tripwright.repo.outbox import Outbox
from tripwright.storage import Store, clock, encode, identifier, now
from tripwright.trip import Trip, aware, blank_plan, input_problems, json_type, local_instant, plan_problems, plan_shapes
from tripwright.usage import checked_usages
from tripwright.verify_ledger import ask_with_draft, check_objects, complete_checks
from tripwright.versions import Versions, commit_key, ledger_only, proposal_key

# What a turn may record from the message it receives (CONTRACTS 1.3): first-hand facts, items, their relations and the
# answer about imported long-term entries. Decisions lock plan parts and go through propose and commit.
TURN_RECORDS = ("items", "facts", "relate", "carry", "pending_checks")
PLAN_PATCHES = ("days", "places", "bookings", "blocks")
SKELETON = {"quick": "quick", "status": "quick"}
FRAME_MINUTES = packs.STEP_MINUTES  # S4h-a: a quick latest question's frame holds for lookups this long after its turn
# D-20: a second prohibition under the key of one in force; both hold, and the host sees the old one to replace it if meant
ALONGSIDE = dict(zh="同一个 key 下已有一条禁止在生效：“{old}”（{alongside}）。这一条也记下了，两条都生效。如果这一条是要替换或放宽旧的那条，"
                    "重记这一条并在 exclusive_with 里写 {alongside}，服务会问用户留哪一条。",
                 en="A prohibition under the same key is already in force: “{old}” ({alongside}). This one is recorded too; both "
                    "hold. If this one is meant to replace or narrow the old one, record it again with exclusive_with naming "
                    "{alongside}, and the service asks the user which one stays.")
FIRST_TITLES = dict(zh="按存的计划先说（时刻还没核）", en="From the stored plan first (times not checked yet)")
SECOND_TITLES = dict(zh="核过之后", en="After checking")
# Every message to the user is the answer itself, never a note about what the host is doing (baseline 2026-11-19: the first
# message of one run read “I'll start by recording your message.”).
WORK_NOTES = dict(
    zh="发给用户的每条消息都是答话本身，不写“我先记录消息”“我这就去查”这类工作注记。",
    en="Every message to the user is the answer itself, never a work note.")
# A road question the service cannot draft a first part for (baseline 2026-11-19: 13 of 15 real questions had none, and
# the first text came 4 to 19 minutes later; the model's own short messages then gave nothing to act on in 5 of 10, and one
# read a stored “last service 23:53” as the conclusion, which was wrong). So the short message must carry one thing to act
# on, plan times and services go as archived and unchecked, and the second part is its own message (the user, 2026-10-29:
# “你先给我终端输出我现在的走法”).
SEPARATE_PARTS = dict(zh="第二段另发一条，两段标题不并进一条。", en="The second part is its own message.")
# Channels that cannot run a background agent (the "B" hosts): when checking is going to run past ~90 s, the one
# permitted exception to "the answer itself, never a work note" is a single progress line, sent once (W-2, 2026-12-17).
PROGRESS_LINE = dict(
    zh="后台跑不动的渠道：核查要超过约 90 秒时，允许发一行进度（只发这一次，别的等待不喊话）。",
    en="On a channel that cannot run background work: when the check runs past ~90 s, one progress line is allowed — "
       "once, the only exception to no work notes.")
FIRST_ARCHIVED = dict(
    zh="第一段里的存档时刻与车次（末班、最晚、硬节点）一律写“存档写 X，还没核”，不当结论；问最晚、末班时第一段只给存档值加“没核”，"
       "结论放第二段。",
    en="Stored times and services in the first part go as “the plan stores X, not checked yet”, never as a conclusion; for "
       "a latest question the first part gives only the stored value.")
ROAD_OPENING = dict(
    zh="先不调任何工具，用 `opening_material` 和常识写一两句能照着走的话发出去（时刻写“存档写 X，还没核”），再去查。",
    en="First call no tool: write one or two lines you can act on from `opening_material` and common sense and send them "
       "(times go as “the plan stores X, not checked yet”), then check.")
# Answer before saving (the user, 2026-10-29: “你先给我终端输出我现在的走法，然后再去更新网站”; baseline 2026-11-19: 8 of 15
# saves came before the first text). The order of the messages and calls, not a claim that a save already happened.
SAY_BEFORE_SAVE = dict(
    zh="先说后存，次序固定：第一段先答→后台取证→propose→改计划交核对员→commit→第二段（存和更新页在第一段后）。",
    en="Answer first, fixed order: first part → background check → propose → verifier if changed → commit → second part (save/page follow).")
PLAN_VENUES = dict(
    zh="方案里排了的场馆、缆车、景点等必去处，营业时间与门票价先查一手来源（官网），用 web_evidence（营业时间带回执里的 target）记下再写进方案；查不到的写“没核”。",
    en="For planned venues, cable cars or sights, check official hours and ticket prices and record via web_evidence (with the receipt's target for hours) first, or mark unchecked.")
_FARE_PAGE_WORDS = r"订票|购票|订房|预订|比价|查价|搜索|结果|官网|官方|机票|车票|门票|航班|酒店|住宿|车站"
# A bare "网页" or "链接" counts only when no fare, ticket, transit, or official-site word sits earlier in the same
# clause (within _NEAR_CHARS before the match, plus its first char so "官网页面" is caught), unless a trip-page noun
# appears closer to the match. Python lookbehind is fixed-width, so asks_page checks this clause-bounded window.
_NOT_TRIP_PAGE_NEAR = re.compile(_FARE_PAGE_WORDS)
_CLAUSE_BREAK = re.compile(r"[，,。！？!?\n；;：:]")
_TRIP_PAGE_SUBJECT = re.compile(r"行程|计划|规划|分享|公开|旅游|旅行")
_NEAR_CHARS = 8
PAGE_ASKS = re.compile(
    r"(?P<bare_web>网页)|行程页|分享页|公开页|规划页|计划页|出页|github\s*pages"
    r"|(?:行程|计划|规划|分享|公开|生成|做成|做个|建个|发成|部署|更新|网页版)(?:(?!" + _FARE_PAGE_WORDS + r").){0,6}(?:页面|网站|主页|链接)"
    r"|(?:给我|发我|发个|给个|要个|看下|看看|有没有|在哪)(?:(?!" + _FARE_PAGE_WORDS + r").){0,4}(?:页面|链接)"
    r"|(?P<bare_link>链接)"
    r"|(?<![A-Za-z])(?:web\s*pages?|html\s*pages?|github\s*pages?"
    r"|(?:trip|plan|itinerary|share(?:able)?|public)\s*(?:pages?|links?|sites?|websites?)"
    r"|(?:publish|deploy)\s+(?:this\s+|the\s+|my\s+)?(?:trip|plan|itinerary)"
    r"|(?:make|generate|create|build|publish|deploy|render|update|host)\s+(?:me\s+)?(?:a\s+|the\s+|this\s+|my\s+)?(?:trip\s+|plan\s+|itinerary\s+|share(?:able)?\s+|public\s+)?(?:pages?|websites?|links?)"
    r"|(?:give|send|get|show|open|view|want|need)\s+(?:me\s+)?(?:a\s+|the\s+|this\s+|my\s+)?(?:(?:trip|plan|itinerary|share(?:able)?|public|web)\s+)?(?:pages?|links?)(?!\s*(?:for|to)\s+(?:booking|tickets?|flights?|trains?|buses?|hotels?|rooms?)))(?![A-Za-z])",
    re.IGNORECASE)
PAGE_HINT = dict(
    zh="用户要行程网页或链接：通过 propose→commit 出页，地址看 commit 或 state(view='sync') 的 page.url（GitHub 仓在 trips/<id>/、私有仓需登录看；公开页须已连公开仓、先问用户并告知会公开再记 share_page=on；无 url 则明说计划已存、无网页地址），不用别的发页工具另做一页。",
    en="For a trip page or link, propose and commit; see page.url in commit or state(view='sync') (GitHub repo trips/<id>/, sign in if private; public page needs a public repo—ask first, note it goes public; if no url, say saved without a web link), not another page tool.")


def asks_page(text: str | None) -> bool:
    """Whether a message asks for a trip webpage, page or shareable link (excluding official-site and fare/ticket links)."""
    text = text or ""
    for match in PAGE_ASKS.finditer(text):
        if match.group("bare_web") or match.group("bare_link"):
            start = match.start()
            raw_prefix = text[max(0, start - _NEAR_CHARS):start]
            breaks = list(_CLAUSE_BREAK.finditer(raw_prefix))
            clause_prefix = raw_prefix[breaks[-1].end():] if breaks else raw_prefix
            window = clause_prefix + text[start:start + 1]
            bad_hits = list(_NOT_TRIP_PAGE_NEAR.finditer(window))
            if bad_hits:
                last_bad_end = bad_hits[-1].end()
                if not _TRIP_PAGE_SUBJECT.search(window[last_bad_end:]):
                    continue
        return True
    return False


_GITHUB_WEB_RE = re.compile(r"(?:ssh\.)?github\.com(?::(?:22|443))?[:/]([^/]+)/([^/]+?)(?:\.git)?/?$")


def github_web_base(repo_url: str | None) -> str | None:
    """The https://github.com/<owner>/<repo> web origin for a GitHub remote URL, or None for local/non-GitHub remotes."""
    if not repo_url:
        return None
    found = _GITHUB_WEB_RE.search(repo_url.strip())
    if not found:
        return None
    owner, repo = found.groups()
    return f"https://github.com/{owner}/{repo}"
MEMORY_ASK = dict(zh="长期条目待确认：在对话里问用户这趟还用不用；按回答调 turn(record={carry:[{id,status}]})。",
                  en="Long-term entries need confirmation: ask whether they still apply to this trip; record the answer with "
                     "turn(record={carry:[{id,status}]}).")


def message_language(text: str) -> str:
    return "zh" if re.search(r"[\u4e00-\u9fff]", text) else "en"


# Stored plans and quotes keep the language they were written in, and a host answers in that language unless told: with
# a Chinese trip GPT answered an English question in Chinese in 3 of 5 runs, and in 0 of 5 with this sentence first in
# `next` (2026-11-11). The opposite direction needs no sentence: on an English trip GLM, Kimi and DeepSeek answered
# Chinese questions in Chinese in all 26 conversations (2026-11-11).
REPLY_IN_ENGLISH = "Reply in English: translate the stored text you use; keep place names as written."


# Reply flow "two" (TRIPWRIGHT_REPLY_FLOW): the one sentence a host follows reliably is "send this and end the reply"
# with the first part's own closing line; anything about the second part in the same field makes it go on (replays
# of 2026-11-11). What comes after waits in after_first_part.
SEND_AND_END = dict(
    zh="先把 first_part.text 原样发出，作为这一条回复的第一条、也是唯一一条消息，末行是 first_part.later，然后结束这一条；"
       "发之前不调别的工具、不派子代理、不写别的字。第二段另发一条，两段标题不并进一条。" + WORK_NOTES["zh"] +
       "能在后台派 researcher 的：先原样发出 first_part.text（不加 later 那一行），随即在后台派它去查并结束这一条，"
       "不另写“正在查”这类话；它的报告回来后写第二段。" + PROGRESS_LINE["zh"],
    en="Send first_part.text as it is as this reply's first and only message, its last line first_part.later, then end the "
       "reply; call no other tool, dispatch no subagent and write nothing else first. The second part is its own message; both headings never in one. "
       + WORK_NOTES["en"] +
       " With a background researcher: send first_part.text as it is all the same (without later), then dispatch it in the background and end the reply, "
       "adding no “still checking” sentence; its report starts the second part. " + PROGRESS_LINE["en"])
# A first part quotes stored text as written. On a trip stored in Chinese an English one came out half Chinese
# (2026-11-11), so the host translates that one; every other first part is still sent as it is.
SEND_IN_ENGLISH = SEND_AND_END["en"].replace("as it is all the same", "that way all the same").replace(
    "as it is", "in English (translate its stored text; keep names, times and numbers as written)")
# A plan draft that brings in unverified facts waits for the user's answer (versions.unanswered). propose says so
# before any commit is tried, and the turn that carries the answer says what to do with the draft.
ASK_USER = dict(zh="这次改动新带来 {n} 条没核的事实，commit 要等用户回话。先告诉用户：改动还没存、哪几条没核、各自的后果与备选；"
                   "再照 options 一问：每个选项一句后果，标出推荐的，说不回按哪个。"
                   "用户回话后先调 turn；同意就 commit(draft_id, accept_unverified=true)。",
                en="This change brings in {n} unverified fact(s); commit waits for the user's answer. Tell the user that the change "
                   "is not saved yet, which facts are unknown, what follows from each and the alternative; then ask once with "
                   "options: one consequence per option, the recommended one marked, and what happens without an answer. After "
                   "the answer call turn; if the user agrees, commit(draft_id, accept_unverified=true).")
# What the user can answer to a change with unverified facts (2026-11-13: "每次询问时尽量带着可选项的结果"): at most
# three whole options, each with its consequence, one recommended, one taken without an answer. Cautious: nothing is
# saved without an answer, so that one keeps the plan. Proactive: the change is saved; the options are to keep or undo.
SAVE_OPTIONS = dict(
    zh=dict(ask=[("save", "照这样存，到时自己看一眼没核的那 {n} 条", "计划现在就更新，没核的在计划和页面上标着"),
                 ("check_first", "我先查这几条再存", "多等一轮；查不到的仍标没核"),
                 ("keep", "不改，保持现在的计划", "这次改动不存，计划照旧")],
            tell=[("keep", "保留这版", "已存；没核的在计划和页面上标着"),
                  ("undo", "撤回", "计划回到这次改动之前")]),
    en=dict(ask=[("save", "Save it as it is and check the {n} unverified fact(s) yourself before going", "The plan changes now; "
                  "the unverified facts are marked in the plan and on the page"),
                 ("check_first", "Let me look them up first, then save", "One more round; what cannot be checked stays marked"),
                 ("keep", "Leave the plan as it is", "This change is not saved")],
            tell=[("keep", "Keep this version", "Saved; the unverified facts are marked in the plan and on the page"),
                  ("undo", "Undo", "The plan goes back to before this change")]))


def save_options(asks: bool, n: int, base: int, language: str) -> list[dict]:
    """The options for a change with unverified facts: recommended `save` (cautious) or `keep` (proactive); taken
    without an answer: `keep` in both, which in the cautious mode means nothing is saved."""
    rows = SAVE_OPTIONS["en" if language == "en" else "zh"]["ask" if asks else "tell"]
    recommended = "save" if asks else "keep"
    return [dict(id=key, say=say.format(n=n), then=then.format(base=base), **({"recommended": True} if key == recommended else {}),
                 **({"if_no_answer": True} if key == "keep" else {})) for key, say, then in rows]
# In the proactive save mode (the user's save_mode setting, or the default without one) nothing waits for the
# user: propose names the same facts as tell_user, and the answer says how to get the previous version back.
TELL_USER = dict(zh="这次改动新带来 {n} 条没核的事实；现在是主动模式，不等回话：commit(draft_id, accept_unverified=true) 存下，"
                    "回答里说改了什么、哪几条没核、各自的后果与备选，末尾原样带上 commit 返回的 tell_user.say（用户回“撤回”或想退回时，看 turn 给的 versions 定退到哪一版）。",
                 en="This change brings in {n} unverified fact(s); the save mode is proactive, so nothing waits for the user: "
                    "commit(draft_id, accept_unverified=true), then tell the user what changed, which facts are unknown, what "
                    "follows from each and the alternative, and end with the tell_user.say commit returns, as it is (when the user wants "
                    "to go back, read turn's versions and decide which one).")
# The proactive steps when some of those facts can be checked (verify lists the calls). The 33rd replay set (fix46):
# each of the 10 proposes with such facts began with TELL_USER and put "verify first" at its end; 9 of the 10 hosts
# committed with accept_unverified, 4 of them with no verify call after propose although they had read the official
# pages (2) or recorded them without a target (2). The one that followed "verify first" committed without it. So the
# check goes first and the save with accept_unverified is the fallback.
VERIFY_FIRST = dict(
    zh=dict(how="这次改动新带来 {n} 条没核的事实。先核再存：{lead}照 verify 逐条记官网证据（arguments 原样抄，url 换成官网页面，"
                "quote 换成页面上的原句；原句没找到就从回包的 page_excerpt 抄一句再记），{after}"
                "现在是主动模式，不等回话：回答里说改了什么、哪几条没核、各自的后果与备选，末尾原样带上 commit 返回的 tell_user.say"
                "（用户回“撤回”或想退回时，看 turn 给的 versions 定退到哪一版）。",
            all="这 {k} {label}都",
            some="其中 {k} {label}",
            done="记完直接 commit(draft_id)（不必带 accept_unverified）；哪条查不到官网，才 commit(draft_id, accept_unverified=true) 带着存下。",
            rest="记完再 commit(draft_id, accept_unverified=true)：其余 {m} 条目前无工具可核，带着未核存下。"),
    en=dict(how="This change brings in {n} unverified fact(s). Verify first: {lead} via verify, one call each (copy arguments as "
                "they are; url = the official page, quote = the page's own words; when the quote is not found, copy one from "
                "the reply's page_excerpt and record it again); {after} The save mode is proactive, so nothing waits for the "
                "user: tell the user what changed, which facts are unknown, what follows from each and the alternative, and end "
                "with the tell_user.say commit returns, as it is (when the user wants to go back, read turn's versions and "
                "decide which one).",
            all="record all {k} {label}",
            some="record the {k} {label}",
            done="then commit(draft_id) without accept_unverified; only for one with no official page, commit(draft_id, "
                 "accept_unverified=true).",
            rest="then commit(draft_id, accept_unverified=true): the other {m} item(s) have no automated check and are saved unverified."))
# A plan draft that brings in no unverified outside fact needs no accept_unverified (versions.brought_in). Two of the
# 33rd set's hosts saved a plan whose only open checks were empty days and still sent it: no receipt had said
# anything about it either way. Plan checks (chains, budget, empty days) never hold a commit back.
# The line asks the two gates commit applies: the draft's `ask` is brought_in, and a verifier report already on the
# draft goes through versions.verifier_allows_plain_commit (the same _verifier_gate). A report that comes after the
# line cannot be known at propose, so the line names that case; result's report.next then says what commit needs
# (pr46-review: a line sent before an incomplete report told the host to commit without accept_unverified, and
# commit refused).
COMMIT_PLAIN = dict(zh="这份草稿没新带来要核的外部事实（营业时间、时刻、天气、票、硬节点）：commit(draft_id='{draft}')，不带 "
                       "accept_unverified；只有核对员报 incomplete 时，照 result 回执的 report.next 带上。计划里写着“没核”的（如票价）"
                       "照常在回答里说。",
                    en="This draft brings in no unverified outside fact (opening hours, timetable, weather, ticket, hard node): "
                       "commit(draft_id='{draft}') without accept_unverified; only if the verifier reports incomplete, follow "
                       "result's report.next and add it. Say in the answer what the plan marks as not checked (a price, say).")
# The sentence a proactive answer ends with (2026-11-13: GPT-6 Luna saved in the same turn 2 times in 2 and named the
# unverified fact, but said nothing about undoing it).
# No version number (D-22, 2026-11-14): before the commit the number is not known for certain (a host that commits the
# message's requirements first makes another version; GLM said “我恢复到第 5 版” when the undo went back to 3). The exact
# number is only in the commit receipt's tell_user.say.
UNDO_SAY = dict(zh="不想要这次改动，回“撤回”，我帮你退回去。", en="If you don't want this change, reply “undo” and I'll take it back.")
# The sentence every plan change saved in the proactive mode ends with (the user, 2026-11-14: "第一轮回复完后可以提示：
# 当前在主动模式，现在开始更新页面；如果想撤回可以直接回复'撤回'"). commit returns it, so it does not rest on the model
# remembering it; `page` when a public page is connected (it is rebuilt in the background), `plain` otherwise.
PROACTIVE_SAY = dict(zh=dict(page="当前是主动模式：改动已存，现在开始更新页面；想撤回，直接回复“撤回”。",
                             plain="当前是主动模式：改动已存；想撤回，直接回复“撤回”。"),
                     en=dict(page="You're in proactive mode: the change is saved and the page is being updated now; to undo it, just reply “undo”.",
                             plain="You're in proactive mode: the change is saved; to undo it, just reply “undo”."))
# After an undo: the plan is back, and the first time this user undoes a change, the cautious mode is offered once
# (the user, 2026-11-14: "用户回复撤回后，再告诉他我们有谨慎模式可选，建议他考虑谨慎模式"; once, not on every undo).
RESTORED_SAY = dict(zh=dict(page="已撤回：计划回到第 {restored} 版，页面也在更新。", plain="已撤回：计划回到第 {restored} 版。",
                            taken="随撤回一起撤掉：{what}。", join="；",
                            keep="其中哪条要留，再说一次就行。", back="随回到这一版恢复：{what}。",
                            tickets="这些票和预订也随撤回撤了：{what}；票本身要你自己去退或留。",
                            still="你之前定的「{what}」仍然有效，和现在的计划不一致；要不要改，你说。",
                            offer="另外我们有谨慎模式：改计划前先把改动给你看，你同意了再存。建议考虑；想用就回“以后先问我”。"),
                    en=dict(page="Undone: the plan is back to version {restored}, and the page is being updated.",
                            plain="Undone: the plan is back to version {restored}.",
                            taken="Taken back with it: {what}.", join="; ",
                            keep="If you want to keep one of them, say it again.", back="Back in force with this version: {what}.",
                            tickets="These bookings went with the undo: {what}; the tickets themselves are yours to cancel or keep.",
                            still="What you decided earlier, “{what}”, still stands and does not match the plan now; tell me if you want it changed.",
                            offer="We also have a cautious mode: I show you a change first and save it only after you agree. "
                                  "Worth considering; to switch, reply “ask me first from now on”."))
SAY_HOW = dict(zh="回答末尾原样带上 say。", en="End the answer with say as it is.")
# Whether this trip gets a public page (the user, 2026-12-12: 默认不部署；行程确认或网页回答完成后，由 Agent 主动询问
# 用户是否部署并告知风险). Asked once per trip, after a plan is saved, while a public repository is connected and the
# trip has no answer; the commit receipt carries it in tell_user.say, else the next turn in ask. `kept`: the trip had
# a page before this rule, which now stays as it was until the user answers.
SHARE_ASK = dict(
    zh=dict(new="要不要把这趟行程发成公开网页，方便分享和导航？先说清：发了以后，计划里的内容会照原样公开在 GitHub 的公开仓库和公开网页上，"
                "包括住址、同行人名字、住的地方、查到的班次和人数，拿到链接或翻到仓库的人都能看到；之后每次改计划，页面跟着更新。"
                "密钥和令牌、银行卡号、证件号、订单号和取票码不会发出去。要发就说一声；不回就不发，以后想发随时说。",
            kept="这趟行程已有公开网页（{url}）。现在改成发前先问你：从这一版起它不再自动更新，网上留着旧版。要继续更新吗？先说清：继续的话，"
                 "页面会照计划原样显示住址、同行人名字、住的地方、班次和人数，公开在 GitHub 的公开仓库和公开网页上，谁都能看到。"
                 "说“继续”就更新，说“撤掉”就删掉这页；不回就保持旧版不动。",
            default="用户没答，这趟不发公开网页", kept_default="用户没答，公开网页保持旧版、不更新"),
    en=dict(new="Shall I put this trip on a public web page, for sharing and finding the way? First, what that means: the plan "
                "goes public as it is, in a public GitHub repository and on a public page, with the addresses, the names of the "
                "people travelling, where you stay, the departures found and how many travel; anyone with the link or who finds "
                "the repository can read it, and each later change of the plan updates it. Keys and tokens, card numbers, ID "
                "numbers and booking or ticket references are never published. Say yes if you want it; without an answer "
                "nothing is published, and you can ask for it any time.",
            kept="This trip already has a public page ({url}). Pages are now published only after you say so: from this "
                 "version on it is not updated, and the old version stays online. Shall I keep it up to date? First, what that "
                 "means: the page then shows the plan as it is, with the addresses, the names of the people travelling, where "
                 "you stay, the departures and how many travel, in a public GitHub repository and on a public page anyone "
                 "can read. Say “keep it updated” to update it or “take it down” to remove it; without an answer it stays "
                 "as it is.",
            default="The user did not answer; no public page for this trip",
            kept_default="The user did not answer; the public page stays as it was, without updates"))
SHARE_THEN = ("Record the user's answer in turn's record as this setting, with the user's own words in quote: value on (publish "
              "and keep it updated), no (do not publish; a page already online stays as it is) or off (remove the page). "
              "Never record it without the user's words. After on, the page is built and pushed in the background within "
              "about a minute; state(view='sync') gives its address under public_pages.")
# What `propose(ctx_id, restore_version=N)` tells the host to do next: the version is saved already (2026-11-28: the host
# decides which version the user wants back; the service only does it, in this one call).
RESTORE_NEXT = dict(zh=dict(taken="撤回已经做好了（服务已回到第 {number} 版，那几轮记下的条目随撤回撤掉）：不要再 commit，"
                                  "照 undo.say 原样告诉用户，说回到第几版、撤掉了哪几条；用户说哪条要留，再记一次。",
                            plain="撤回已经做好了（服务已回到第 {number} 版，没有条目要撤）：不要再 commit，照 undo.say 原样告诉用户，说回到第几版。"),
                    en=dict(taken="The undo is done (the service is back at version {number}, and the entries those turns recorded went "
                                  "with it): do not commit; tell the user as undo.say says, naming the version and what was taken back. "
                                  "When the user says which to keep, record it again.",
                            plain="The undo is done (the service is back at version {number}; no entries were taken back): do not commit; "
                                  "tell the user as undo.say says, naming the version."))
# What the main agent does once the verifier's report is recorded (analysis 5.14): by verdict, and for an incomplete
# check by save mode. The cautious question comes with options, as ask_user's do.
REPORT_NEXT = dict(
    zh=dict(passed="核对员判通过：可以 commit。",
            conflict="核对员判冲突：这份草稿存不下。照它说的冲突改草稿、重新 propose，再派核对员。",
            ask="核对员有没核到的：先问用户，至多三个选项，每个一句后果：① 照这样存，没核到的到时自己看一眼（推荐）；② 我先补核再存；③ 不改（不回话就按这个）。"
                "用户回话后 commit(accept_unverified=true)。",
            tell="核对员有没核到的：现在是主动模式，commit(accept_unverified=true) 存下，回答里逐条说没核到的和后果，末尾说想退回就告诉我。",
            incomplete="核对员判不完整，但没列出没核到的：可以 commit。"),
    en=dict(passed="The verifier passed the draft: commit.",
            conflict="The verifier found a conflict: this draft cannot be saved. Change the draft as it says, propose again and dispatch the verifier again.",
            ask="The verifier could not check everything: ask the user first, with at most three options, each with its consequence: "
                "1 save as it is and look at the unchecked items on the spot (recommended); 2 check them first, then save; "
                "3 no change (taken without an answer). After the answer, commit(accept_unverified=true).",
            tell="The verifier could not check everything; the save mode is proactive: commit(accept_unverified=true), say each unchecked "
                 "item and what follows from it, and end with how to undo the change.",
            incomplete="The verifier found the draft incomplete but listed nothing unchecked: commit."))


def verifier_report(report) -> dict:
    """The shape result(report=...) accepts: a verdict, one sentence per item it could not check, one per conflict."""
    if not isinstance(report, dict):
        raise ValueError("report is an object {verdict, unchecked, conflicts}")
    verdict = report.get("verdict")
    if verdict not in ("passed", "conflict", "incomplete"):
        raise ValueError(f"report.verdict is passed, conflict or incomplete, got {verdict!r}")
    lines = {}
    for key in ("unchecked", "conflicts"):
        value = report.get(key) or []
        if isinstance(value, str):
            value = [value]
        if not isinstance(value, list) or not all(isinstance(line, str) and line.strip() for line in value):
            raise ValueError(f"report.{key} is a list of sentences, one per item")
        lines[key] = [line.strip() for line in value]
    if verdict == "conflict" and not lines["conflicts"]:
        raise ValueError("report.conflicts names each conflict in one sentence when the verdict is conflict")
    unknown = set(report) - {"verdict", "unchecked", "conflicts"}
    if unknown:
        raise ValueError(f"report takes verdict, unchecked and conflicts; unknown: {', '.join(sorted(unknown))}")
    return dict(verdict=verdict, **lines)


# How the user switches the save mode (consider.save_mode), returned with every turn.
SAVE_MODE_HOW = dict(zh="用户说“以后直接改，不用问我”或“以后先问我”这类话时，在这条 turn 的 record 里记一条 setting：key=save_mode，"
                        "value 写 proactive（主动）或 cautious（谨慎），long_term=true（写在条目上），turn 带 speaker。只记用户自己说的，不替用户选。",
                     en="When the user says “from now on just change it” or “ask me first from now on”, record a setting in this "
                        "turn's record: key=save_mode, value proactive or cautious, long_term=true on the item, with the turn's speaker. Record only "
                        "what the user said; never choose for the user.")
# A refused draft goes back to the user anyway: the unverified facts its change brings in are said in the same reply,
# so the corrected draft does not need one more round for them (2026-11-12, Fable: a draft refused for a conflict, the
# user chose an option, and the facts had never been pointed out).
ASK_WITH_REFUSAL = dict(zh="草稿没被接受（见 notice、checks.conflicts）。这次改动还新带来 {n} 条没核的事实：回头问用户怎样改时，一并说明哪几条没核、"
                           "各自的后果与备选。用户回话后先调 turn；改好的草稿在用户同意后 commit(draft_id, accept_unverified=true)。",
                        en="The draft was not accepted (see notice and checks.conflicts). Its change also brings in {n} unverified "
                           "fact(s): when you ask the user how to change it, say which facts are unknown, what follows from each and "
                           "the alternative. After the answer call turn; commit the corrected draft with accept_unverified=true if "
                           "the user agrees.")
WAITING = dict(zh="草稿 {draft} 在等用户这句回话（{n} 条没核的事实）。用户同意照这样存：commit(draft_id='{draft}', accept_unverified=true)，"
                  "不用重新 propose；用户要改：按新说的重新 propose。",
               en="Draft {draft} was waiting for this reply ({n} unverified fact(s)). If the user agrees to save it as it is: "
                  "commit(draft_id='{draft}', accept_unverified=true), no new propose; if the user changes something: propose again.")
WAITING_STALE = dict(zh="草稿 {draft} 在等用户这句回话（{n} 条没核的事实），但账本或计划在那之后变了。用户同意照这样存：照同样的改动重新 propose，"
                        "再 commit(accept_unverified=true)；用户答过的事实不再问。",
                     en="Draft {draft} was waiting for this reply ({n} unverified fact(s)), but the ledger or plan changed since. If the "
                        "user agrees to save it as it is: propose the same change again, then commit(accept_unverified=true); "
                        "facts the user has answered are not asked again.")
# trip60: the one instruction before the first message. Nothing else in it invites a lookup or a state read first
# (replays of 2026-11-22: with “state(view='memory') 可看” and “按坐标或站名查” in the same field, hosts read the plan,
# the memory and the files for 1 to 6 minutes before writing anything).
OPEN_FIRST = dict(
    zh="先写第一条消息，再查：1—5 行首句直接给能照着走的动作（不用套话与表格；条件写在动作前），"
       "只照 first_part、opening_material、consider 和常识直出；存档时刻写“存档写 X，还没核”，未存写“没核”。"
       "能在后台跑子代理的宿主：派一个后台 tripwright-researcher（任务照抄 second_part.brief），随即把第一条写成这次回复的结尾、结束回复，"
       "自己不查、不等它；它回来会叫醒你，那时调 result(second_part.job_id) 写第二段。"
       "没有后台的，或不用查、只要存改动的：第一条先写成正文，再调 result(second_part.job_id) 照它自己查、自己存。存档就能答全又不用存的，一条答完。" + SEPARATE_PARTS["zh"] + WORK_NOTES["zh"],
    en="Write the first message before any lookup: 1–5 action-first lines you can act on (no filler or tables) "
       "from first_part, opening_material, consider and common sense; "
       "stored times go as “the plan stores X, not checked yet”. If you can run subagents: dispatch one background "
       "tripwright-researcher with second_part.brief, then end this reply with the first message; look nothing up, "
       "do not wait: its report wakes you, then result(second_part.job_id) gives part 2. Without them, or with only "
       "a change to save: the first message as text, then look up and save by that result. If what is "
       "stored answers it all, that is the answer. "
       + SEPARATE_PARTS["en"] + " " + WORK_NOTES["en"])
NON_USER_LEAD = dict(
    zh="本轮为系统/非用户唤醒：只核对或更新服务端状态，输出末尾不向用户提任何问题（ask 已清空），也不发催办提醒。",
    en="System/non-user turn: check or update server state only; ask nothing at the end (ask is empty) and send no reminders.")
RECALL_LIMIT = 6  # entries a turn's `recall` lists
RECALL_TEXT = 140  # characters of each entry's text in a turn
# After query(kind="conflict") (decide.py): what the host does with the question, and with the next message.
DECIDE_HOW = dict(
    zh="把 say 原样放进这次回答（第二段开头），只问这一问；计划先不改。用户下一句话就是回答：照他选的那项 propose；没选就照默认，不再问。"
       "同一时段只开一问：这一问回来 queued=true 时先别问，turn 会在那一问答完后把它放到 ask 里。",
    en="Put `say` into this answer as it is (at the start of the second part) and ask only this; do not change the plan "
       "yet. The user's next message is the answer: propose the option they chose, or keep the default if they chose none; "
       "do not ask again. One question is open at a time: when this one comes back queued=true, do not ask it; turn puts "
       "it in ask after the open one is answered.")
DECIDED_LEAD = dict(
    zh="这句话是在回之前那一问（decided）：照用户选的那项改计划（propose），回答里说清选的是哪项；这句话没选就照默认，不再问。",
    en="This message answers the earlier question (decided): change the plan to the option the user chose (propose) and "
       "say which one; if the message chooses none, keep the default and do not ask again.")
# One question is open at a time (decide.py): a second conflict waited; this answer asks it, once.
ASK_OPEN = dict(
    zh="另有一问刚才在排队，这一问现在问（ask 里的 {id}）：把它的 say 原样放进这次回答，只问这一问；下一句再算它的回答。",
    en="One question was waiting its turn; ask it now (ask: {id}): put its say into this answer as it is and ask only "
       "this one; the next message is its answer.")
QUESTION_WAITS = dict(
    zh="还有一问没回（{id}）：这一问先别问，把它的 say 和选项留着；等那一问定了，turn 会把它放到 ask 里，那时再问。",
    en="A question is still unanswered ({id}): do not ask this one yet; keep its say and options. Once that one is "
       "settled, turn puts this one in ask; ask it then.")
# A finding that contradicts the decided plan: how to hand it to the user (decide.py).
CONFLICT_USE = dict(
    zh="查到或用户说的事和已定的计划、预订、决定对不上：不自己改计划，调一次 query(kind='conflict')（参数见工具说明），把它给的 say 问用户一次。",
    en="When something found or said contradicts the decided plan, a booking or a decision: do not change the plan yourself; "
       "call query(kind='conflict') once (arguments in the tool description) and ask its `say` once.")
AFTER_OPEN = dict(zh="第一条发出去以后照这里做：", en="After the first message is sent: ")
# Q19 (2026-11-23): the user's repository is the database. `recall` lists what it already holds for this message;
# what it lacks is looked up, and what is looked up goes back into it.
# 2026-11-24 (hold-out): the text is `recall.use`, inside `recall`, so no rewrite of `after_first_part` can lose it; the
# answer's `after_first_part` only points to it (RECALL_POINTER).
# 2026-11-24 (route F, the catalog): `recall.found` is still the lexical six; `recall.catalog` lists every entry as one row so the
# host picks by meaning what the words missed, and fetches those with `ids`. The text is the host's instruction for it: read the
# catalog from the top, take only what this message needs (none is allowed: a message that needs nothing from the repository
# must not pull entries in), fetch before the second message, an expired row says where to look again. Two sentences beyond the
# designed text say what `+n` and `omitted` are and how `list` opens them (without them a merged row's other members, and the
# entries the budget left out, cannot be reached by id).
RECALL_USE = dict(
    zh=f"recall.found 是字面最像的几条，每条只给开头 {RECALL_TEXT} 字，短的就是全文（opening_material 里“仓里存的”是其中最好的）：没过期的直接用、写出处，不重查。"
       "recall.catalog 是仓里现有条目的目录，一行一条：id、类别、开头几十个字（短的整条都在；行尾 +n 是开头相同、并在这一行的条数）。"
       "写回答前把 catalog 从头看一遍，只挑回答这句话真用得上的——票的规则、订了什么、用户以前说过的、以前查过的事——"
       "即使和用户的说法没有一个词相同；用 query(kind='saved', arguments={ids:[…]}) 一次取回全文和出处，最多 8 条；用不上就一条也不取。"
       "着急的第一段先用 found 和 catalog 里已经写全的行，取回放在第二段之前。标“过期”的行不能直接用，但说明以前查过、去哪重查。"
       "catalog.omitted 是装不下、没列出的条数：看哪一组就 query(kind='saved', arguments={list: 那一组的 list 值，条数多时加 offset 翻页})；点行末带 +n 的行（用 ids 取它的 id）会连同并在一起的几条一起取回，随行的成员在回执里标 via_row。"
       "catalog 里没有的，就说仓里没存，再去查；用词找用 query(kind='saved', arguments={text: 用户的词加当地语言词})——地名只写中文常对不上仓里的当地拼法。"
       "网上读到、写进回答的事实，一页一次 query(kind='web_evidence') 记进仓。"
       # 2026-11-25: the four cases for a point the repository may not hold; this wording is the one measured with simulated hosts
       "仓里没有怎么办：每个要答的点，取回之前先判它是哪一种。①仓里有、没过期：用它，写出处。②仓里有、标了过期：按那一行说的地方重查。"
       "③仓里没有，而这是公开能查到的事（营业时间、票价、规则、活动、交通、景点）：说仓里没存，用你自己的网页搜索查，搜当地语言的关键词加城市名，官方页优先，最多 3 页；"
       "读到要写进回答的，一页一次 query(kind='web_evidence') 记进仓，asks 写用户这句原话。④仓里没有，而这事只有用户自己知道（订了什么、偏好、以前说过什么）：说仓里没存，问用户，不上网。",
    en=f"recall.found is the few entries that match the words best, each to its first {RECALL_TEXT} characters, so a short one is whole "
       "(the “In the repository” lines of opening_material are the best "
       "of them): use what has not expired, with its source, without looking again. recall.catalog lists everything the repository holds, "
       "one row each: id, kind, the first few dozen characters (a short entry is whole; a trailing +n counts the entries with the same "
       "beginning merged into the row). Before writing the answer read the catalog from the top and pick only what this message really needs "
       "— the ticket rules, what is booked, what the user said before, what was looked up before — even when it shares no word with what "
       "the user wrote; fetch them with one query(kind='saved', arguments={ids:[…]}) for the full text and source, at most 8; fetch none "
       "when none is needed. In an urgent first message use found and the catalog rows that are already whole; fetch before the second "
       "message. A row marked expired cannot be used as it stands, but it says something was looked up before and where to look again. "
       "catalog.omitted counts what did not fit and is not listed: to see a group, query(kind='saved', arguments={list: that group's list "
       "value, with offset to page a big group}); fetching a row that ends in +n (its id) brings the merged entries with it, marked via_row in "
       "the answer. What the catalog lacks: say the repository does not "
       "hold it, then look it up; to search by words use query(kind='saved', arguments={text: the user's words and the local-language "
       "words}) — a place named only in Chinese often does not match the local spelling in the repository. A fact read on the web that "
       "goes into the answer is recorded with query(kind='web_evidence'), once per page. "
       "When the repository lacks it: for each point to answer, decide which case it is before fetching. (1) In the repository and not expired: "
       "use it, with its source. (2) In the repository but marked expired: look again where that row says. (3) Not in the repository, and a public "
       "fact (opening hours, prices, rules, events, transport, sights): say the repository does not hold it and look it up with your own web search "
       "— local-language keywords plus the city, official pages first, at most 3 pages; record each page that goes into the answer once with "
       "query(kind='web_evidence'), with the user's own words as asks. (4) Not in the repository, and only the user knows it (what was booked, "
       "preferences, what they said before): say the repository does not hold it and ask the user; do not search the web.")
# Opens recall.use when an entry was cut to RECALL_TEXT (recall.pushed), with the call that fetches the cut ones whole, filled
# in. 2026-12-12 precision measurements: an entry the question needed was cut and recall.use called found whole, so two hosts
# said the repository held no travel time although the whole entry had it. The call goes first and filled in: in the fare
# replays of 2026-12-12 hosts followed a call they read first, and not a general sentence further on.
RECALL_CUT = dict(
    zh="found 或 opening_material 里标“（已截）”的只给了开头：这句要用到其中哪条，回答前先取全文 "
       "query(kind='saved', arguments={{ids:{ids}}})，只留真要用的编号；没取全文之前，不说仓里没有。",
    en="Entries marked “(cut)” in found or opening_material show only their beginning: if this message needs one, fetch "
       "the full text before answering with query(kind='saved', arguments={{ids:{ids}}}), keeping only the ids you need; "
       "until then, do not say the repository lacks it. ")
RECALL_POINTER = dict(zh="仓里已有的东西见 recall：先读 recall.use。", en="What the repository already holds is in recall: read recall.use first. ")
AFTER_FIRST = dict(zh="用户回了话、或 researcher 的报告回来之后照这里做，不再调 turn：",
                   en="After the user replies or the researcher's report returns, do this without calling turn again: ")
# explain(record_id) (S5): the ledger tables a record ID is looked up in, and the fields each adds to the record
RECORD_TABLES = (("items", "item"), ("facts", "fact"), ("decisions", "decision"), ("pending_checks", "pending_check"),
                 ("undecided", "question"))
RECORD_FIELDS = dict(item=("kind", "key", "strength", "condition", "valid_until", "reason", "always", "long_term"),
                     fact=("key", "value", "true_from", "valid_until"),
                     decision=("decided_by", "must", "reason", "depends_on", "revisit_when", "locked_paths"),
                     pending_check=("due_at", "responsible", "consequence", "alternative", "result"),
                     question=("options", "default", "item_ids"))


class RecordEntry(BaseModel):
    """What placeholder_sources reads of a record entry: an object whose source, when sent, is an object too. The rest is
    checked with the ledger's models after the placeholder is filled in."""
    model_config = ConfigDict(extra="allow")
    source: dict[str, Any] = Field(default_factory=dict)


RecordShape = create_model("RecordShape", __config__=ConfigDict(extra="allow"), **{part: (list[RecordEntry], []) for part in TURN_RECORDS})
RECORD_MODELS = dict(items=Item, facts=Fact, pending_checks=PendingCheck, relate=Relation, carry=Carry)
# The keys a wrong record entry is told it needs, e.g. `record.facts.0 must be an object {key, value, …}, got array`.
RECORD_SHAPES = {f"record.{part}.*": "{" + ", ".join(name for name, field in model.model_fields.items() if field.is_required()) + "}"
                 for part, model in RECORD_MODELS.items()} | {
                 f"record.{part}.*.source": '{event ("this" for this message), optional nature and basis}' for part in TURN_RECORDS}


def checked_record(record) -> dict:
    """The shape of turn.record, checked before anything reads it (B3g): the record and each of its parts' entries and
    their sources must be objects in arrays. A wrong one is refused with its field path, what it needs and what was sent
    (the X1a form), before placeholder_sources fills in the message and the ledger's models check the rest."""
    if not isinstance(record, dict):
        raise ValueError(f"Invalid record: record must be an object, got {json_type(record)}")
    try:
        RecordShape.model_validate(record)
    except ValidationError as error:
        raise ValueError("Invalid record: " + "; ".join(input_problems(error, "record", RECORD_SHAPES))) from None
    return encode_copy(record)


def placeholder_sources(record: dict, event_id: str, *, downgraded_verbatim: bool = False) -> dict:
    """Records sent with a turn name their message as "this" (its ID does not exist yet). `record` has passed
    checked_record. When the turn downgraded `user_verbatim` to `host_restatement` solely because `native_ref` was
    omitted, align `source.nature` on `"this"` entries so the record is not rejected as a nature upgrade."""
    record = encode_copy(record)
    for part in TURN_RECORDS:
        for entry in record.get(part, []):
            source = entry.setdefault("source", {})
            if source.get("event") in (None, "", "this"):
                source["event"] = event_id
                if downgraded_verbatim and source.get("nature") == "user_verbatim":
                    source["nature"] = "host_restatement"
    return record


def person_id(value, plan: dict | None, field: str):
    """Resolve a trip person by ID or display name, without guessing partial matches or mapping generic placeholders
    like 'user'/'用户' (D-49 speaker admission and raw log immutability)."""
    if value is None or plan is None:
        return value
    if not isinstance(value, str):
        return value
    if value == "*":
        return value
    people = plan.get("people", [])
    folded = value.strip().casefold()
    matches = [person for person in people if folded in (person["id"].casefold(), person["name"].casefold())]
    if len(matches) == 1:
        return matches[0]["id"]
    choices = ", ".join(f"{person['id']} ({person['name']})" for person in people) or "no people in this trip"
    if field == "speaker" and len(people) == 1:
        hint = f" — pass speaker={people[0]['id']!r} (or omit speaker when not changing locks or settings)"
    elif field == "speaker" and people:
        hint = " — pass one of those person IDs (or omit speaker when not changing locks or settings)"
    else:
        hint = ""
    raise ValueError(f"{field}: unknown person {value!r}; this trip's people are {choices}{hint}")


def person_list(value, plan: dict | None, field: str):
    if not isinstance(value, list) or plan is None:
        return value
    return [person_id(entry, plan, f"{field}.{index}") for index, entry in enumerate(value)]


def normalize_record_people(record, plan: dict | None, root: str):
    if not isinstance(record, dict):
        return record
    result = encode_copy(record)
    for part, entries in result.items():
        if not isinstance(entries, list):
            continue
        for index, entry in enumerate(entries):
            if isinstance(entry, dict) and "subject" in entry:
                entry["subject"] = person_list(entry["subject"], plan, f"{root}.{part}.{index}.subject")
            # long_term belongs to the item; GPT-6 Luna put it into source 3 times in 6 runs (2026-11-13), and the whole
            # record was refused for it.
            source = entry.get("source") if isinstance(entry, dict) else None
            if part == "items" and isinstance(source, dict) and "long_term" in source and "long_term" not in entry:
                entry["long_term"] = source.pop("long_term")
    return result


def plan_patch(arguments: dict) -> dict:
    patch = {key: arguments[key] for key in PLAN_PATCHES if arguments.get(key) is not None}
    if patch and arguments.get("plan") is not None:
        raise ValueError("Send either the complete plan or days/places/bookings/blocks patches, not both")
    return patch


def merged_plan(current: dict | None, days=None, places=None, bookings=None) -> dict:
    """Merge whole-day and by-ID patches, then let the normal Trip and lock checks judge the result."""
    if current is None:
        raise ValueError("Partial plan changes need an existing plan; use state(view='blank') and propose(plan=...)")
    if not all(isinstance(value, list) for value in (days, places, bookings)):
        raise ValueError("days, places and bookings must be arrays")
    result = encode_copy(current)
    for name, values, key in (("days", days, "date"), ("places", places, "id"), ("bookings", bookings, "id")):
        for index, value in enumerate(values):
            if not isinstance(value, dict) or not isinstance(value.get(key), str) or not value[key]:
                raise ValueError(f"{name}.{index}.{key} is required and must be a string")
            found = next((position for position, entry in enumerate(result[name]) if str(entry[key]) == value[key]), None)
            if found is None:
                result[name].append(encode_copy(value))
            else:
                result[name][found] = encode_copy(value)
    result["days"].sort(key=lambda day: day["date"])
    return result


BLOCK_FIELDS = ("start", "end", "kind", "place", "options", "text", "certainty", "mode", "source", "app", "fare", "booking",
                "note", "transfer_minutes", "walk_minutes", "baggage_holder", "equipment", "critical_facts", "origin",
                "destination", "line")


def merged_blocks(plan: dict, blocks) -> dict:
    """`propose(blocks=[...])` (analysis 5.21, 2026-11-13): change or delete single blocks by ID instead of sending a
    whole day back (WorkBuddy's client failed on propose's long arguments). Each entry is {id, the fields to set (null
    removes one), delete?, date?, plan?}; date and plan (the option's name) only pick among blocks that share an ID.
    The result goes through the same checks as a whole-day patch."""
    if not isinstance(blocks, list):
        raise ValueError("blocks must be an array")
    result = encode_copy(plan)
    for index, entry in enumerate(blocks):
        where = f"blocks.{index}"
        if not isinstance(entry, dict) or not isinstance(entry.get("id"), str) or not entry["id"]:
            raise ValueError(f"{where}.id is required: a block ID from state(view='day')")
        unknown = set(entry) - {"id", "delete", "date", "plan", *BLOCK_FIELDS}
        if unknown:
            raise ValueError(f"{where}: unknown fields {', '.join(sorted(unknown))}; a block takes {', '.join(BLOCK_FIELDS)}")
        found = [(day, option, track, block) for day in result["days"] if entry.get("date") in (None, str(day["date"]))
                 for option in day.get("plans", []) if entry.get("plan") in (None, option.get("name"))
                 for track in option.get("tracks", []) for block in track.get("blocks", []) if block["id"] == entry["id"]]
        if not found:
            raise ValueError(f"{where}: no block {entry['id']!r}" + (f" on {entry['date']}" if entry.get("date") else "")
                             + "; state(view='day') lists the block IDs")
        if len(found) > 1:
            places = ", ".join(f"{day['date']} {option.get('name')}" for day, option, _, _ in found)
            raise ValueError(f"{where}: block {entry['id']!r} is in {len(found)} places ({places}); add date and plan to pick one")
        _, _, track, block = found[0]
        if entry.get("delete"):
            if set(entry) & set(BLOCK_FIELDS):
                raise ValueError(f"{where}: delete takes no fields to set")
            track["blocks"].remove(block)
            continue
        for field in BLOCK_FIELDS:
            if field in entry:
                if entry[field] is None:
                    block.pop(field, None)
                else:
                    block[field] = encode_copy(entry[field])
    return result


def checked_plan(plan) -> None:
    """A plan of the wrong shape is refused with one line per field path, what it needs and what was sent (B3f X1a),
    plus deduplicated expected object shapes for structural errors so a host can fix the shape in one retry."""
    try:
        Trip.model_validate(plan)
    except ValidationError as error:
        raise ValueError("Invalid plan: " + "; ".join(plan_problems(error))) from None


def encode_copy(value):
    import json

    return json.loads(encode(value))


def whole_sentences(text: str, limit: int) -> str:
    """At most `limit` characters, cut after the last whole sentence that fits, never inside one."""
    if len(text) <= limit:
        return text
    cut = max(text.rfind(end, 0, limit) for end in ("。", ". ", "；"))
    return text[:cut + 1].rstrip() if cut > 0 else text[:limit]


def _add_turn_hint(response: dict, hint: str, language: str, *, bound: int, lookup: bool = False) -> None:
    """Insert a turn hint without removing or altering existing text (original strings remain subsequences). A `lookup` hint
    of a turn that opens with a first message goes only into `after_first_part`: named beside "write first", it was done first."""
    sep = " " if language == "en" else ""
    if response.get("after_first_part"):
        after = response["after_first_part"]
        prefix = next((p for p in (AFTER_OPEN[language], AFTER_FIRST[language]) if after.startswith(p)), "")
        response["after_first_part"] = prefix + hint + sep + after[len(prefix):]
        if not (lookup and prefix == AFTER_OPEN[language]) and len(response["next"]) + len(sep) + len(hint) <= bound:
            response["next"] = response["next"] + sep + hint
    elif response.get("next"):
        response["next"] = response["next"] + sep + hint


def with_fares(response: dict, language: str, *, bound: int, plan: dict | None = None) -> dict:
    """A turn that answers a price question (fares.asks): the `fares` block right after `next`, the field a host reads
    first, and one sentence pointing to it in `next` when it fits the bound (not when a first message comes before any
    lookup) and at the head of `after_first_part`. A
    stored plan whose legs put a night on the way (stays.nights) adds that night's step to the block (2026-12-13)."""
    pointer = fares.POINTER["en" if language == "en" else "zh"]
    space = " " if language == "en" else ""
    said = dict(response)
    opens = str(said.get("after_first_part") or "").startswith(AFTER_OPEN[language])
    if not opens and len(said["next"]) + len(space) + len(pointer) <= bound:
        said["next"] = said["next"] + space + pointer
    if said.get("after_first_part"):
        opening = AFTER_OPEN[language] if said["after_first_part"].startswith(AFTER_OPEN[language]) else ""
        said["after_first_part"] = opening + pointer + space + said["after_first_part"][len(opening):]
    head = {key: said.pop(key) for key in list(said) if key == "next"}
    legs, booked = stays.plan_legs(plan)
    found = stays.nights(legs, booked=booked)
    return dict(head, fares=fares.block(language, stays.block(found, language) if found else None), **said)


class Tripwright:
    def __init__(self, store: Store, *, query_router: QueryRouter | None = None, query_timeout: float = 30,
                 deep_timeout: float = 120, repository=None, commit_wait: float = 0.0, language: str = "zh"):
        self.store = store
        self.events = Events(store)
        self.ledger = Ledger(store)
        self.jobs = Jobs(store)
        self.versions = Versions(store, self.jobs)
        self.outbox = Outbox(store)
        self.jobs.handlers["deep_check"] = self.versions.deep_check
        self.jobs.handlers["plan_day"] = self._plan_day
        self.query_router = query_router or QueryRouter(store)
        self.query_router.repository = repository  # `query(kind="saved")` finds entries through the repository's index
        self.query_timeout = query_timeout
        self.deep_timeout = deep_timeout
        # How long commit waits for the Git commit and push (and so for write.state `effective`). 0: it returns once the
        # version is in the index, and the committer commits, pushes and schedules the page in the background (the
        # user, 2026-11-14: the reply must not wait for saving and the site update; they belong to the second half).
        # On a local bare remote the wait was 0.4-2.8 s of every commit, by machine (a fictional trip, 2026-11-14: 2.0-2.8 s on
        # a loaded Mac, 0.44-0.61 s on a Linux server).
        self.commit_wait = commit_wait
        self.language = language
        self.flow = Flow()
        self.versions.requery = self._requery
        self.jobs.async_cleanup = lambda: self.query_router.aclose()
        self.repository = repository
        self.committer = None
        if repository is not None:
            from tripwright.repo.committer import Committer

            self.committer = Committer(self, repository)
            self.committer.attach()

    # --- repository wiring (used by the committer) -------------------------------------

    def bound(self, owner: str):
        if self.repository is not None and owner != self.repository.owner:
            raise ValueError(f"This trip repository is bound to the local identity {self.repository.owner!r}")

    def current_trip(self, owner: str) -> str | None:
        if self.committer is not None:
            return (self.committer.head_record() or {}).get("trip")
        plan = self.versions.current(owner)["plan"]
        return plan["id"] if plan else None

    def trip_folder(self, owner: str) -> str | None:
        trip = self.current_trip(owner)
        return layout.trip_folder(trip) if trip and self.repository is not None else None

    def many_trips(self) -> bool:
        """Whether this service holds several trips side by side. Alone, only a trip repository does; a host that keeps
        each trip under its own owner (platform/trip_engine.py) says so here and overrides the methods around it."""
        return self.repository is not None

    def earlier_trips(self, owner: str) -> dict | None:
        """What the first message of a trip takes over from the traveler's other trips, as `memory.switch` returns it. None
        here: with a repository it comes with the switch that opens the trip."""
        return None

    def _trips(self, owner: str) -> list[dict]:
        """Compact summary of every trip in this repository, with the active trip overlaid from in-memory state."""
        if self.repository is None:
            return []
        return trips.catalog(self.repository, current_trip=self.current_trip(owner),
                             current_plan=self.versions.current(owner)["plan"])

    @contextmanager
    def _commit_pending_fares(self, owner: str):
        """Remove adopted pending fares from memory only after the enclosing SQLite transaction commits."""
        drop: list[set[str]] = []
        yield drop
        ids = set().union(*drop) if drop else set()
        if ids:
            self.query_router.drop_pending_fares(owner, ids)

    def _take_matching_fares(self, owner: str, trip_id: str) -> tuple[list[dict], set[str]]:
        """Insert matching in-memory pending fares into `trip_id` and return `(stored, matched_ids)` to drop after commit."""
        from tripwright.query import stored_web

        entry = next((item for item in self._trips(owner) if item["id"] == trip_id), None)
        if entry is None:
            return [], set()
        matched = self.query_router.matching_pending_fares(
            owner, lambda record: trips.fare_fits_trip(record.get("claim"), entry, date=record.get("date"))
        )
        if not matched:
            return [], set()
        present = {record["id"] for record in self.store.all("evidence", owner)}
        kept = []
        for record in matched:
            if record["id"] in present or stored_web(self.store, owner, record) is not None:
                continue
            self.store.put("evidence", owner, record, insert=True)
            present.add(record["id"])
            kept.append(record)
        return kept, {record["id"] for record in matched}

    def repository_files(self, tables, *, trip, upto, repo, at, notices):
        return repo_files.repository_files(self, tables, trip=trip, upto=upto, repo=repo, at=at, notices=notices)

    def replay(self, scratch, owner, op):
        return replay.replay(self, scratch, owner, op)

    def conflict_notice(self, owner, op, reason, canonical):
        return notices.conflict(self.store, owner, op, reason, canonical)

    def open_notices(self, owner):
        return notices.open_notices(self.store, owner)

    def settle_notices(self, owner, op):
        notices.settle(self.store, owner, op)

    def adopt_manual_edits(self):
        from tripwright.repo import manual

        return manual.adopt(self) if self.committer is not None else None

    def take_in(self):
        """Before a write: plan files edited without the tool become a version first (A15), so this write builds on
        them and the commit that follows does not write the previous version's plan over them."""
        if self.committer is not None:
            self.committer.adopt()

    def _has(self, table: str, owner: str, record_id: str) -> bool:
        try:
            self.store.get(table, owner, record_id)
        except ValueError:
            return False
        return True

    def write_ref(self, owner: str, op: dict | None) -> dict:
        return self.outbox.ref(owner, op)

    # --- tools -------------------------------------------------------------------------

    def turn(self, owner: str, text: str, request_id: str | None = None, *, nature: str = "host_restatement",
             native_ref: str | None = None, channel: str = "conversation", subject: list[str] | None = None,
             scope: dict | None = None, scenario: str = "plan", focus_keys: list[str] | None = None,
             exclude_keys: list[str] | None = None, speaker: str | None = None, record: dict | None = None,
             new_trip: str | None = None, trip: str | None = None, points: list | None = None,
             from_user: bool = True) -> dict:
        self.bound(owner)
        language = message_language(text)
        if trip and new_trip and trip != new_trip:
            raise ValueError("Pass either trip or new_trip, not two different trip IDs")
        requested_trip = trip or new_trip
        # A bad point never refuses the message (trip60): what passes is kept, a place the user's words contradict is
        # replaced by the one they name, and points_note says what changed.
        points, points_note = first_part.lenient_points(points)
        request_id = request_id or identifier("REQ")
        prior = self.outbox.find(owner, "turn", request_id)
        nature_key = "host_restatement" if nature == "user_verbatim" and not native_ref else nature
        base_collision = next(
            (event for event in self.store.all("events", owner)
             if event.get("request_id") == request_id and (
                 event["received"].get("text") != text
                 or event["received"].get("nature") != nature_key
                 or event["received"].get("channel") != channel
                 or event["received"].get("native_ref") != native_ref
                 or event["received"].get("from_user", True) != bool(from_user)
             )),
            None,
        )
        if base_collision is not None:
            request_id = identifier("REQ")
            prior = None
        self.take_in()
        switch_to: str | None = None
        if requested_trip and prior is None:
            if self.committer is None:
                memory.prepare_new_trip(self, owner, requested_trip)
            else:
                layout.trip_folder(requested_trip)
                if requested_trip != self.current_trip(owner):
                    memory.prepare_new_trip(self, owner, requested_trip)
                    switch_to = requested_trip

        def resolve_people_and_record(plan_for_people: dict | None):
            resolved_speaker = person_id(speaker, plan_for_people, "speaker")
            resolved_subject = person_list(subject, plan_for_people, "subject")
            resolved_record = normalize_record_people(record, plan_for_people, "record")
            if isinstance(resolved_record, dict) and resolved_record.get("pending_checks"):
                resolved_record = dict(resolved_record, pending_checks=check_objects(resolved_record["pending_checks"]))
            # S5: a record of the wrong shape (or one the ledger refuses, below) never refuses the turn: the message is
            # received and the first part drafted as without it; recorded.not_recorded says what was left out and where to
            # send it again
            refused = None
            try:
                parsed = (checked_record(resolved_record) if resolved_record is not None else None) or None
            except ValueError as error:
                parsed, refused = None, str(error)
            return resolved_speaker, resolved_subject, resolved_record, parsed, refused

        refused_record = None
        record_input = None
        if switch_to is None:
            current_plan = self.versions.current(owner)["plan"]
            speaker, subject, record, record_input, refused_record = resolve_people_and_record(current_plan)
            incoming = dict(text=text, nature=nature_key, channel=channel, native_ref=native_ref,
                            speaker=speaker, suspicious_words=[], **(dict(from_user=False) if not from_user else {}))
            collision = next((event for event in self.store.all("events", owner)
                              if event.get("request_id") == request_id and encode(event["received"]) != encode(incoming)), None)
            if collision is not None or (prior is not None and encode(prior["replay"].get("input")) != encode(record_input)):
                request_id = identifier("REQ")
                prior = None
        adopted_fares: list[str] = []
        with self.store.lock, self._commit_pending_fares(owner) as drop_pending, self.store.transaction():
            opened = (memory.switch(self, owner, switch_to) if switch_to else self.earlier_trips(owner)) if prior is None else None
            active_plan = self.versions.current(owner)["plan"]
            if switch_to is not None:
                speaker, subject, record, record_input, refused_record = resolve_people_and_record(active_plan)
            adopt_target = switch_to or (requested_trip if requested_trip and prior is None else None)
            if adopt_target:
                adopted_records, matched_ids = self._take_matching_fares(owner, adopt_target)
                if matched_ids:
                    drop_pending.append(matched_ids)
            else:
                adopted_records = []
            adopted_fares = [record["id"] for record in adopted_records]
            if points:
                points, replaced_places = packs.placed_by_words(active_plan, points)
                points_note += replaced_places
            receipt = self.events.receive(owner, text, request_id, nature=nature, native_ref=native_ref,
                                          channel=channel, speaker=speaker, from_user=from_user)
            event_id = receipt["event_id"]
            recorded = dict(changed=[], not_recorded=[], warnings=[], needs_replan=False)
            if prior is None:
                imported = memory.import_entries(self, owner, opened, switch_to or self.current_trip(owner), event_id) if opened else []
                imports = dict(items=[self.store.get("items", owner, entry) for entry in imported if self._has("items", owner, entry)],
                               carry=[self.store.get("carry", owner, entry) for entry in imported]) if opened else None
                changes = None
                if record_input:
                    try:
                        with self.store.attempt():
                            downgraded_verbatim = nature == "user_verbatim" and not native_ref
                            entries = placeholder_sources(record_input, event_id, downgraded_verbatim=downgraded_verbatim)
                            if entries.get("pending_checks"):
                                entries["pending_checks"] = complete_checks(entries["pending_checks"], plan=active_plan, event_id=event_id,
                                                                            at=receipt["received_at"], language=language)
                            changes, recorded = self._record(
                                owner,
                                entries,
                                event_id,
                                language=language,
                            )
                    except ValueError as error:
                        refused_record = str(error)
                # trip60: a standing rule the user says in passing is recorded with the user's words even when the host
                # records none of it (standing.py); the reply says what was recorded, and an undo takes it back.
                own = [item.get("quote") for item in self.store.all("items", owner)
                       if (item.get("source") or {}).get("event") == event_id]
                said = standing.items(text, event_id, recorded_quotes=own) if from_user else []
                if said:
                    try:
                        with self.store.attempt():
                            _, kept = self._record(owner, dict(items=said), event_id, language=language)
                        recorded = dict(recorded, changed=[*recorded["changed"], *kept["changed"]],
                                        standing=[dict(id=item["id"], quote=item["quote"]) for item in self.store.all("items", owner)
                                                  if item["id"] in kept["changed"] and item["key"].startswith(standing.KEY)])
                    except ValueError:
                        pass  # the ledger refused it (e.g. a stable entry): the host's own record path still applies
                if refused_record:
                    recorded = dict(recorded, not_recorded=[*recorded["not_recorded"],
                                                            self._refused_record(record, refused_record, event_id, language=language)])
                if self.committer is not None and any(item.get("key") == "share_page" for item in self.store.all("items", owner)
                                                      if item["id"] in recorded["changed"]):
                    self.committer.publisher.answered()  # the answer about the public page: publish after this turn's commit
                ineffective = self._settings_not_in_effect(owner, [item for item in self.store.all("items", owner)
                                                                    if (item.get("source") or {}).get("event") == event_id], language)
                if ineffective:
                    recorded = dict(recorded, not_in_effect=ineffective)
                # What the last turn asked and this message leaves unanswered takes its default (M1, R-58, R-67).
                # Non-user turns (wake-up, upgrade, reconnect, researcher report) never count as user silence.
                before = self._asked(owner, event_id) if from_user else []
                silent = consider.defaults(self.store, owner, before, record_input, at=now(), language=language)
                # a gap (gaps.py) is asked once whatever the answer is: the host reads the answer, the service does not
                closed = [dict(id=question["id"], scope=question.get("scope") or {}) for question in before
                          if str(question["id"]).startswith(gaps.KINDS)]
                if silent:
                    recorded = dict(recorded, defaulted=silent)
                self.ledger.ensure_profile(owner)
                event = self.store.get("events", owner, event_id)
                op = self.outbox.add(owner, kind="turn", tool="turn", key=request_id, event=event_id, records=recorded["changed"],
                                     replay=dict(event=event, input=record_input, changes=changes, new_trip=switch_to, imports=imports),
                                     state="received" if self.committer else "effective", recorded=recorded)
                if adopted_records and self.committer is not None:
                    self.outbox.add(owner, kind="job", tool="job", key=f"adopt:{event_id}",
                                    records=[record["id"] for record in adopted_records],
                                    replay=dict(evidence=adopted_records))
            else:
                op, closed = prior, []
                recorded = prior.get("recorded", recorded)
            context_id = identifier("CTX")
            context = self.versions.context(owner, event_id, subject=subject, scope=dict(scope or {}, channel=channel),
                                            scenario=scenario, focus_keys=focus_keys, exclude_keys=exclude_keys, context_id=context_id)
            # The memory this question must weigh, what it must ask and the offer to draft a question (M1). What
            # silence settled is stored with this context first, so this turn does not ask it again.
            context.update(language=language, settled=[*recorded.get("defaulted", []), *closed])
            self.store.put("contexts", owner, context)
            shown = self.present_pack(owner, kind="narrow", scenario=scenario, pack_id=context_id, snapshot=context["snapshot"],
                                      at=context["snapshot"]["taken_at"], subject=subject, scope=dict(scope or {}, channel=channel),
                                      live=True)
            current = self.versions.current(owner)
            plan = current["plan"] or {}
            at = context["snapshot"]["taken_at"]
            known = consider.sources(self.store, owner, plan or None, at=at, language=language)
            asked = consider.asks(self.store, owner, plan or None, scenario=scenario, scope=scope, at=at, language=language, known=known)
            share_question = self._share_question(owner, plan or None, language) if current["number"] else None
            if share_question:
                asked.append(share_question)
            # What tomorrow's times or tonight's deadline hang on is asked alone; the setup questions wait a turn.
            urgent = gaps.asks(self.store, owner, plan or None, text, at=at, language=language) if from_user and scenario != "system" else []
            asked = urgent or asked
            considered = consider.build(self.store, owner, pack=shown["pack"], plan=plan or None, scenario=scenario, at=at, language=language)
            context.update(pack=shown["pack"], asked=[dict(id=question["id"], scope=question.get("scope", {})) for question in asked],
                           options_pending=bool(recorded.get("crowding")))
            self.store.put("contexts", owner, context)
            anchors = self._hard_nodes(owner, plan, subject, scope, at, language=language)
            write = self.write_ref(owner, op)
            pending = memory.pending_entries(self.store, owner)
            turn_places, turn_dates = self._turn_places_and_dates(plan, scope, points, text)
            from tripwright.contradictions import CONTRADICTIONS_NOTE, compact_turn_notice

            possible = [
                compact_turn_notice(notice)
                for notice in self.ledger.possible_contradictions(
                    owner, context["bundle"]["items"], subject=subject,
                    scope=scope, places=turn_places or None,
                    dates=turn_dates or None,
                    limit=policy.POSSIBLE_CONTRADICTIONS_LIMIT,
                )
            ]
            response = dict(now=self._clock(owner, at, language), request_id=receipt.get("request_id", request_id),
                            receipt=receipt, ctx_id=context_id, base_version=current["number"],
                            snapshot=context["snapshot"],
                            write=write, notices=self.open_notices(owner),
                            pack=dict(markdown=shown["markdown"], meta=shown["meta"], tokens=shown["tokens"]),
                            recorded=recorded, possible_contradictions=possible,
                            **(dict(possible_contradictions_note=CONTRADICTIONS_NOTE["en" if language == "en" else "zh"])
                               if possible else {}),
                            current_summary=dict(trip=self.current_trip(owner), title=plan.get("title"), days=[day["date"] for day in plan.get("days", [])],
                                                 needs_replan=current.get("needs_replan", False) or recorded["needs_replan"],
                                                 warnings=current.get("warnings", [])),
                            hard_nodes=anchors,
                            inbox=[dict(job_id=message["job_id"], state=message["state"]) for message in self.store.all("inbox", owner)
                                   if message["state"] in ("generated", "available") and message["base_version"] == current["number"]])
            # Round 4, 2.2: what a recording step used to fetch with state(view="ledger") and state(view="graph") comes
            # with the turn that records the message: the entries and decisions in force, the declared links and what
            # needs review. Lean shapes: the agent reads it to link what it records, not to render a page.
            ledger_now, links = self.ledger.current(owner, at=at), self.ledger.graph(owner)
            response["records"] = dict(
                items=[{key: item[key] for key in ("id", "kind", "key", "text", "strength", "status") if key in item}
                       for item in ledger_now["items"]],
                decisions=[{key: decision[key] for key in ("id", "question", "choice", "must", "depends_on", "locked_paths", "status")
                            if key in decision} for decision in ledger_now["decisions"]],
                links=links["text"], review=links["review"])
            if pending:
                response["memory"] = dict(pending=pending, ask=MEMORY_ASK[language])
                if not urgent:
                    asked.append(dict(id="memory", say=response["memory"]["ask"], default=packs.WORDS[language]["memory_default"],
                                  record=dict(carry=[dict(id=entry["id"], status="confirmed or not_used") for entry in pending])))
            told = packs.point_facts(self.store, owner, plan or None, points, anchors, at, language,
                                     person=packs.asker(plan, speaker, subject), words=text) if points is not None and plan else None
            first = (self._quick_first(text, scenario, response["now"], anchors, plan or None, told, language=language)
                     if from_user else None)
            # A road question with no draft to send opens with a short message instead (round 4 review): the user waits
            # for the walk, not for the lookups. "Road" is the quick scenario or the words of a latest/missed question.
            road = bool(not first and (scenario == "quick" or first_part.asks_latest(text)
                                      or first_part.MISSED.search(text or "")))
            # trip60 (the user, 2026-10-30: “每次我们在旅行部分的输出你都可以考虑两个部分 一个是及时快速的……先告诉我”): every
            # trip message opens with a short first message written before any other tool, on the road or not; the
            # service's first_part, when there is one, is material for it, not a text to send as it is (replays of
            # 2026-11-22: two of three drafts sent as they were did not answer the question).
            opens = bool(from_user and scenario != "system" and self._reply_flow() == "two")
            opening = opening_material(plan or {}, at, language) if road or opens else None
            recalled = self._recall(owner, plan or None, text, points, at, event_id, language)
            cut = recalled["cut"]  # counted before the opening takes its lines out of found: those lines carry the mark too
            recalled = {key: value for key, value in recalled.items() if key != "cut"}
            held = bool(recalled["found"] or recalled.get("catalog"))  # the repository held something (in recall or the opening)
            # W-2: only a message from the user answers an open question — an inspection or system turn must not
            # consume it, and it asks nothing
            decision = (decide.answer(self.store, owner, event_id, receipt["received_at"], aware) if from_user
                        else dict(answered=[], opened=[]))
            decided, opened = decision["answered"], decision["opened"]
            for question in opened:  # the question that waited its turn is asked in this answer, once
                asked.append(dict(id=question["id"], say=question["say"], default=question["default"],
                                  options=question.get("options"), recommended=question.get("recommended"),
                                  urgency="now",
                                  then=DECIDED_LEAD[language]))
            # W-2 urgency filter (computed in consider.pending_asks): `ask` holds only what blocks this turn or reached
            # its ask moment; non-user turns always return `ask == []` and touch no pending check's asked_count.
            if not from_user:
                asked = []
            elif not urgent:
                asked += consider.pending_asks(self.store, owner, at, subject=subject, scope=scope,
                                               from_user=from_user, language=language)
            if opening is not None and recalled["found"]:
                # what the repository holds beyond the ledger (the ledger is in consider): places, plan, bookings, checks
                shown = recall.lines(recalled, language, limit=2, kinds=("place", "plan", "booking", "web", "lookup", "said", "guide"))
                opening = opening + shown
                # what the opening lines carry is not listed twice
                recalled = dict(recalled, found=[entry for entry in recalled["found"] if entry["id"] not in {line["id"] for line in shown}])
            second_title = SECOND_TITLES[language] if first or road or opens else None
            context.update(points=packs.point_record(told),
                           frame=dict(scenario=scenario, asks_latest=first_part.asks_latest(text)),
                           request_id=request_id, promises_second=bool(first), first_text=first["text"] if first else None,
                           continues=None, from_user=from_user,
                           asked=[dict(id=question["id"], scope=question.get("scope", {})) for question in asked])
            self.store.put("contexts", owner, context)
            instructions = self._next(considered, asked, recorded, first=first, second_title=second_title,
                                      latest=first_part.asks_latest(text),
                                      unknown=self._unknown_places(plan, told, language=language), language=language,
                                      scenario=scenario, options=bool(possible or recorded.get("crowding")), road=road,
                                      opens=opens, has_plan=bool(plan))
            # Claude reads the first fields first: the immediate action and both service-written headings lead.
            if opens:
                lead = OPEN_FIRST["en" if language == "en" else "zh"]
                notes = self._first_notes(considered, asked, recorded, language=language, scenario=scenario,
                                          options=bool(possible or recorded.get("crowding")))
                lead += (" " if language == "en" else "") + notes
                if recorded.get("standing"):
                    quotes = "；".join(f"「{entry['quote']}」" for entry in recorded["standing"])
                    lead += (f" End the first message with one line: recorded as a standing rule: {quotes} (say “undo” to take it back)."
                             if language == "en" else f"第一条末尾加一行：记下了，以后照做：{quotes}（不对就回“撤回”）。")
                if language == "en":
                    lead = REPLY_IN_ENGLISH + " " + lead
                response = dict(next=lead, first_part=first, opening_material=opening, second_part_title=second_title,
                                after_first_part=AFTER_OPEN[language] + instructions,
                                second_part=dict(job_id=context_id, brief=second_part.brief(context_id, text, language)), **response)
            elif first and from_user and self._reply_flow() == "two":
                first = dict(first, later=first_part.LATER[language])
                send = SEND_IN_ENGLISH if language == "en" and message_language(first["text"]) == "zh" else SEND_AND_END[language]
                response = dict(next=send, first_part=first, second_part_title=second_title,
                                after_first_part=AFTER_FIRST[language] + instructions, **response)
            else:
                lead_text = (NON_USER_LEAD["en" if language == "en" else "zh"] + (" " if language == "en" else "") + instructions
                             if not from_user else instructions)
                response = dict(next=lead_text, first_part=first, second_part_title=second_title, **response)
            if road and not opens:
                response["opening_material"] = opening
            if decided:
                response["decided"] = [{key: question.get(key) for key in ("id", "say", "options", "recommended", "default", "by")}
                                       for question in decided]
                response["next"] = whole_sentences(DECIDED_LEAD[language] + (" " if language == "en" else "") + response["next"], 1100)
            if opened:
                lead = ASK_OPEN[language].format(id=opened[0]["id"])
                response["next"] = whole_sentences(lead + (" " if language == "en" else "") + response["next"], 1100)
            if recalled["found"] or recalled.get("catalog"):
                # the instruction for `recall` travels inside it (hold-out 2026-11-24: with a dispatch the answer's
                # `after_first_part` is written again and the text put into it was lost; no later step rewrites this)
                cut_lead = RECALL_CUT[language].format(ids="[" + ", ".join(f"'{item}'" for item in cut) + "]") if cut else ""
                response["recall"] = dict(use=cut_lead + RECALL_USE[language], **recalled)

            def with_use(text: str) -> str:
                """`text` (an `after_first_part`) with what the host does with a conflict, and where `recall` is read."""
                use = (RECALL_POINTER[language] if held else "") + CONFLICT_USE[language]
                return text.replace(AFTER_OPEN[language], AFTER_OPEN[language] + use, 1) \
                    if text.startswith(AFTER_OPEN[language]) else text + use

            if "after_first_part" in response:
                response["after_first_part"] = with_use(response["after_first_part"])
            mode = consider.save_mode(self.store, owner, at=at)
            from tripwright.verify_ledger import build_verify_todos, verify_todo_guide

            verify_todos = build_verify_todos(self.store, owner, at, subject=subject, scope=scope)
            response.update(consider={key: considered[key] for key in ("entries", "more", "more_how") if key in considered},
                            ask=asked, offer=consider.offer(known["languages"], language),
                            save_mode=dict(mode=mode["mode"], by=mode["by"], how=SAVE_MODE_HOW[language]),
                            **(dict(verify_todo=verify_todos) if verify_todos else {}))
            if verify_todos:
                todo_line = verify_todo_guide(verify_todos, language=language)
                if todo_line:
                    if "after_first_part" in response:
                        sep = " " if language == "en" else ""
                        response["after_first_part"] = response["after_first_part"] + sep + todo_line
                    else:
                        sep = " " if language == "en" else ""
                        response["next"] = response["next"] + sep + todo_line
            review = self.ledger.needs_review(owner)
            if review:
                response["review"] = review
            waiting = self._waiting_draft(owner, event_id, language) if self.asks_first(owner) else None
            # A road question with no first part opens with a short message, and its whole flow says that too (round 4 review).
            response["flow"] = self.flow.turn(owner, clock(), scenario=scenario, language=language,
                                              second=bool(first), latest=first_part.asks_latest(text),
                                              unknown=bool(self._unknown_places(plan, told, language=language)),
                                              verify_todo=bool(verify_todos),
                                              ids=dict(event_id=event_id, ctx_id=context_id, base_version=current["number"]),
                                              line=SHORT_ROAD[language] if road else None,
                                              full_line=FULL[language]["quick_road"] if road else None)
            # The agent acts on the instruction it reads first: whom to dispatch leads it (2026-11-12 live runs: as a
            # separate field only, a short planning edit went to the requirements role 2 times in 10).
            # A reply that opens with a first message has it in second_part.brief: whoever reads `after_first_part` does the lookups.
            named = response["flow"]["dispatch"]
            if named and scenario in PLANNING and not opens:  # on the road the first instruction stays the first part or the answer
                lead = ("Dispatch " if language == "en" else "先派 ") + ("; " if language == "en" else "；").join(
                    f"{entry['role']} ({entry['why']})" if language == "en" else f"{entry['role']}（{entry['why']}）" for entry in named)
                lead += ". " if language == "en" else "。"
                head = REPLY_IN_ENGLISH + " " if response["next"].startswith(REPLY_IN_ENGLISH + " ") else ""  # it opens the reply
                response["next"] = whole_sentences(head + lead + response["next"][len(head):], 600)
            if recorded.get("not_in_effect"):
                # read first: a setting the user asked for that did not take effect changes what this answer may claim
                said = "；".join(f"{entry['key']}：{entry['why']}" for entry in recorded["not_in_effect"]) if language != "en" else \
                    "; ".join(f"{entry['key']}: {entry['why']}" for entry in recorded["not_in_effect"])
                lead = (f"The setting just recorded does not take effect ({said}); see recorded.not_in_effect for how to record it again. "
                        if language == "en" else f"刚记的设置没生效（{said}），怎样重记见 recorded.not_in_effect。")
                response["next"] = whole_sentences(lead + response["next"], 900)
            if waiting:
                response["waiting_draft"] = waiting
                if not first:  # a first part keeps its own first instruction; the pointer is in waiting_draft all the same
                    response["next"] = whole_sentences(waiting["say"] + (" " if language == "en" else "") + response["next"], 600)
            # The newest versions, always: which one a user who wants to go back means is the host's call, from these and
            # from what the conversation was doing (2026-11-28); nothing here reads the user's words.
            brief = self._versions_brief(owner, current, language)
            if brief:
                response["versions"] = brief
            if told is not None:
                response["points"] = told
            if points_note:
                response["points_note"] = points_note
            lang_key = "en" if language == "en" else "zh"
            ask_fares = scenario != "system" and fares.asks(text)
            next_bound = 1100 if opens else 600
            hint_bound = next_bound - (len(" " if lang_key == "en" else "") + len(fares.POINTER[lang_key]) if ask_fares else 0)
            if scenario != "system" and asks_page(text):
                _add_turn_hint(response, PAGE_HINT[lang_key], lang_key, bound=hint_bound)
            if scenario in ("plan", "replan", "compare"):
                _add_turn_hint(response, PLAN_VENUES[lang_key], lang_key, bound=hint_bound, lookup=True)
            if ask_fares:
                response = with_fares(response, language, bound=next_bound, plan=plan)
        if self.many_trips():
            if adopted_fares:
                response["adopted_fares"] = adopted_fares
            listed_trips = self._trips(owner)
            if len(listed_trips) > 1:
                note = trips.multi_trip_note(listed_trips, self.current_trip(owner), language)
                if note:
                    sep = " " if language == "en" else ""
                    if response.get("after_first_part"):
                        after = response["after_first_part"]
                        opening_prefix = AFTER_OPEN[language] if after.startswith(AFTER_OPEN[language]) else ""
                        fare_pointer = fares.POINTER["en" if language == "en" else "zh"]
                        if after[len(opening_prefix):].startswith(fare_pointer):
                            opening_prefix = opening_prefix + fare_pointer + sep
                        response["after_first_part"] = opening_prefix + note + sep + after[len(opening_prefix):]
                    elif response.get("next"):
                        response["next"] = response["next"] + sep + note
                lead_keys = ("next", "fares", "first_part", "opening_material", "second_part_title", "after_first_part")
                ordered = {key: response[key] for key in lead_keys if key in response}
                ordered["trips"] = listed_trips
                for key, value in response.items():
                    if key not in ordered:
                        ordered[key] = value
                response = ordered
        if self.committer is not None:
            response["sync"] = self.committer.status()
            self.committer.poke()
        return response

    def asks_first(self, owner: str | None = None) -> bool:
        """Whether a host agent's accept_unverified counts only after another message has arrived through turn
        (versions.commit): the cautious save mode. The user chooses it per trip or for good (a `save_mode` setting,
        consider.save_mode, 2026-11-13: two modes, the user picks); without one the default is proactive (the user,
        2026-11-14), and TRIPWRIGHT_SAVE_UNVERIFIED=ask makes it cautious for a deployment. Either way a changed must, a bought or
        booked item, a hard node and competing preferences are refused as before."""
        mode = consider.save_mode(self.store, owner, at=now()) if owner is not None else dict(mode=consider.deployment_mode())
        return mode["mode"] == "cautious"

    def _versions_brief(self, owner: str, current: dict, language: str) -> list[dict]:
        """The newest versions, newest first, for the host agent to choose the one a user who wants to go back means
        (`version_brief`). Nothing here reads the user's words; `turn` carries it on every receipt once there is a version
        to go back to (2026-11-28)."""
        if current.get("number", 0) < 2:
            return []
        zone = (current.get("plan") or {}).get("timezone") or "UTC"
        versions = sorted(self.store.all("versions", owner), key=lambda version: version["number"])
        before = {version["number"]: version for version in versions}
        brief = []
        for version in reversed(versions[-version_brief.SHOWN:]):
            try:
                draft = self.store.get("drafts", owner, version["draft_id"]) if version.get("draft_id") else None
            except ValueError:
                draft = None  # a version replayed from another machine has no draft here
            try:
                said = self.store.get("events", owner, version["source_event"])["received"]["text"] if version.get("source_event") else None
            except ValueError:
                said = None
            taken = [entry for entry in ((draft or {}).get("changes") or {}).get("withdraw") or [] if entry.get("filled_by") == "service"]
            brief.append(version_brief.entry(
                version, previous=before.get(version["number"] - 1), said=said, why=((draft or {}).get("changes") or {}).get("why"),
                taken_back=len(taken), language=language,
                local_at=packs.clock(version["committed_at"], zone)["at"][:16].replace("T", " ")))
        return brief

    def _restore_now(self, owner: str, arguments: dict) -> dict:
        """`propose(ctx_id, restore_version=N)`: the host has decided which version the user wants back, and the service
        does it in this one call: the draft and its commit, with the answer `undo` says (2026-11-28; before, the service
        read the user's words and went to one fixed version). The lock, requirement, booking and verifier checks do not
        hold it, and the cautious mode saves it as it saves any undo. The same call sent again returns the same version
        and the same words, without the cautious-mode offer a second time."""
        number = arguments["restore_version"]
        self.bound(owner)
        key = arguments["idempotency_key"]
        default = key == f"restore:{arguments['ctx_id']}:{number}"
        done = [entry for entry in self.store.all("drafts", owner) if entry["status"] == "committed"
                and (entry.get("idempotency_key") == key or (default and str(entry.get("idempotency_key", "")).startswith(key + "@")))]
        draft = max(done, key=lambda entry: self.store.get("versions", owner, entry["version_id"])["number"], default=None)
        current = self.versions.current(owner)
        if draft is not None and default and draft["version_id"] != current["id"]:
            # the default key, but versions were saved after it (the host went 2 -> 1 -> 2 for one message): this is a new
            # undo, not the same call again (2026-11-28 review); its key carries the version it starts from
            draft, arguments = None, dict(arguments, idempotency_key=f"{key}@{current['number']}")
        replay = draft is not None  # the same call again: what was saved then, not worked out again from the ledger as it is now
        if replay:
            version = self.store.get("versions", owner, draft["version_id"])
        else:
            draft = self.store.get("drafts", owner, self._propose_tool(owner, **arguments)["draft_id"])
            version = self._commit_tool(owner, draft["id"], f"undo:{draft['id']}")
        language = "en" if self._reply_language(owner) == "en" else "zh"
        undo = self._undo_said(owner, version, number, language, replay=replay)
        said = RESTORE_NEXT[language]["taken" if undo.get("taken_back") else "plain"]
        return self._flowed(owner, "propose", dict(draft_id=draft["id"], status="committed", base_version=draft["base_version"],
                                                    version=version["number"], undo=undo,
                                                    next=said.format(number=number)))

    def _undo_said(self, owner: str, version: dict, target: int, language: str, *, replay: bool = False) -> dict:
        """What `propose(restore_version)` returns: the version restored, the entries taken back and the answer as the
        receipt has it (`_saved_say`), so the agent writes the user's words from the service. `replay`: the same call
        again, whose undo is already saved; its answer is the first one without the offer that is made only once."""
        draft = self.store.get("drafts", owner, version["draft_id"]) if version.get("draft_id") else None
        tell = (self._saved_say(owner, draft, version, False, replay=replay) if draft else None) or {}
        return dict(restore_version=target, version=version["number"], done=True,
                    say=tell.get("say"), how=tell.get("how"),
                    **{key: tell[key] for key in ("taken_back", "put_back", "offer") if key in tell})

    def _waiting_draft(self, owner: str, event_id: str, language: str) -> dict | None:
        """The plan draft this message answers: proposed for the message before this one, still on the current
        version, with unverified facts no message had answered until now. Only the next message gets the pointer:
        it is the one versions.unanswered takes as the answer, and a draft the user never came back to does not
        follow every later turn."""
        messages = self.versions.messages(owner)
        this = next((event for event in messages if event["id"] == event_id), None)
        before = [event for event in messages if this and event["id"] != event_id and event["received"]["text"] != this["received"]["text"]]
        if not before:
            return None
        number = self.versions.current(owner)["number"]
        said = {event["id"]: event["received"]["text"] for event in messages}
        drafts = [draft for draft in self.store.all("drafts", owner)
                  if draft["status"] == "proposed" and draft.get("ask") and draft["base_version"] == number
                  and said.get(draft["source_event"]) == before[-1]["received"]["text"]]
        if not drafts:
            return None
        draft = max(drafts, key=lambda entry: aware(entry["created_at"]))
        if self.versions.unanswered(owner, draft["ask"])[0]:
            return None
        stale = bool(self.versions.fresh(owner, draft.get("snapshot")))
        words = (WAITING_STALE if stale else WAITING)["en" if language == "en" else "zh"]
        return dict(draft_id=draft["id"], unverified=[check["id"] for check in draft["ask"]], stale=stale,
                    say=words.format(draft=draft["id"], n=len(draft["ask"])))

    def _recall(self, owner: str, plan: dict | None, text: str, points, at: str, event_id: str, language: str) -> dict:
        """What the repository already holds for this message (recall.search over its text and the points' words),
        without what this message itself recorded; compact entries for the turn's `recall`."""
        words = " ".join([text or ""] + [str(point.get("said") or "") + " " + str(point.get("place") or "")
                                         for point in points or [] if isinstance(point, dict)])
        zone = (plan or {}).get("timezone") or (self.repository.timezone() if self.repository is not None else None)
        found = recall.search(self.store, owner, plan, words, at=aware(at), zone=zone, language=language, limit=RECALL_LIMIT,
                              exclude_events={event_id}, kind_cap=recall.KIND_CAP, repository=self.repository, pool=True)
        # the catalog (catalog.py): a row for every entry the repository holds, so the host can pick by meaning what
        # the lexical top few missed; computed from the same entries, without this message's own records
        listed = catalog.build(found["pool"]["entries"], at=aware(at), zone=zone, language=language, scores=found["pool"]["scores"])
        texts = [recall.pushed(entry["text"], RECALL_TEXT, language, already_cut=bool(entry.get("truncated")))
                 for entry in found["found"]]
        # `cut`: the ids of the entries pushed cut, for RECALL_CUT; the turn takes it out before the host sees the block
        return dict(found=[dict({key: entry[key] for key in ("found", "id", "source", "path", "line", "commit", "snippet",
                                                              "snippet_line", "snippet_exact", "cited_as") if key in entry},
                                text=text, **({} if entry["in_force"] else dict(in_force=False)))
                           for entry, (text, _) in zip(found["found"], texts)],
                    cut=list(dict.fromkeys(entry["id"] for entry, (_, is_cut) in zip(found["found"], texts) if is_cut)),
                    **(dict(catalog=listed) if listed["lines"] or listed["omitted"] else {}))

    def _quick_first(self, text: str, scenario: str, clock: dict, anchors: list[dict], plan: dict | None,
                     told: dict | None, *, language: str | None = None) -> dict | None:
        """A first part whenever stored data answers at least one named point (W-2, 2026-12-17: no longer a
        `scenario=="quick"` privilege — outside quick a stored place or route the message asks about gives a
        `[存档未核]` excerpt) or, in quick only, when the service reads an intent of the trip in the message."""
        if scenario == "system" or told is None or not plan:
            return None

        def useful(point):
            facts = point["facts"]
            if point["kind"] == "go":
                return any(facts.get(key) for key in ("frame", "train", "way", "nodes"))
            if point["kind"] == "eat":
                return bool(facts.get("stored"))
            if point["kind"] == "do":
                return bool(facts.get("places"))
            if point["kind"] == "ticket":
                return bool(facts.get("tickets"))
            return False

        # The host's points come first. When it marked every point `other` (it named no place, so no stored place can
        # stand in for one it named, which A12 and S4h guard against), an intent the service reads in the words
        # themselves backs it up. One intent so far: a latest-time question gets the plan's hard nodes (H-02: no long
        # silence; 2026-11-12, GPT marked “最最迟的时间……机场能不能进去” all `other` and the first reply came 8 to 27 s
        # later). The host's `at` is a mark too: such a draft says where the plan has the user. Another intent goes
        # here, measured the same way first.
        unread = bool(told["points"]) and all(point["kind"] == "other" for point in told["points"])
        missed = None
        if not any(useful(point) for point in told["points"]):
            if scenario != "quick":
                # outside quick the first part comes only from a stored hit on a named point — the service never
                # guesses an intent there
                return None
            # the second intent: a missed connection, answered only with what the plan stores for that leg
            missed = first_part.MISSED.search(text) and packs.missed_leg(plan, clock["date"], clock["time"], told.get("person"),
                                                                         language or self.language)
            if not missed and not (unread and first_part.LATEST.search(text)):
                return None
            # drafted from the words, so where the plan has the user, said as assumed; the host's `at` only when the
            # plan has no place now
            told = dict(told, at=told.get("planned") or told["at"])
        first = (first_part.missed_draft(missed, language or self.language) if missed
                 else first_part.draft(text, clock, anchors, plan, language or self.language, told))
        kept = []
        for line in first["lines"]:
            if line.startswith(("没核：", "Not checked:")):
                continue
            promised = "第二段" in line or "part 2" in line.lower()
            stored = any(mark in line for mark in ("存档", "查过", "现在关着", "archived", "checked at", "closed now"))
            if promised and not stored:
                continue
            kept.append(line)
        if not kept:
            return None
        language = message_language(text)
        title = FIRST_TITLES[language]
        if scenario != "quick":
            # a stored excerpt outside quick carries its unchecked mark in brackets (W-2)
            title = ("[存档未核] " if language != "en" else "[stored, unchecked] ") + title
        lines = [title, *kept[:7]]
        return dict(first, text="\n".join(lines), lines=lines)

    def _refused_record(self, record, reason: str, event_id: str, *, language: str) -> dict:
        """recorded.not_recorded for a turn.record left out as a whole (S5), with where the corrected entries go: the same
        request_id now holds this receipt, so they go into this question's propose (or the next turn's record)."""
        count = sum(len(value) for value in record.values() if isinstance(value, list)) if isinstance(record, dict) else 0
        en = language == "en"
        return dict(part="record", records=count, reason=reason,
                    fix=(f"Nothing of record was kept; the message was received. Send the corrected entries in this question's propose "
                         f"(source.event \"{event_id}\"), not again with this request_id." if en else
                         f"record 一条没记，原话已收。改好后放进这一问的 propose（source.event 写 \"{event_id}\"），不要用同一个 request_id 重发 turn。"))

    def _hard_nodes(self, owner: str, plan: dict, subject: list[str] | None, scope: dict | None, at: str, *,
                    language: str) -> list[dict]:
        """turn's hard nodes: the plan's anchors for the subject and scope, each with its latest departure clock, where
        its time comes from, its archived claims and whether it has passed (passed ones last)."""
        anchors = [dict(date=day["date"], **anchor) for day in plan.get("days", []) for anchor in day.get("anchors", [])
                   if (not subject or "*" in subject or set(subject) & set(anchor["subject"]))
                   and (not scope or (not scope.get("start") or day["date"] >= scope["start"]) and (not scope.get("end") or day["date"] <= scope["end"]))]
        versions = packs.committed(self.store.all("versions", owner))
        for anchor in anchors:
            anchor["latest_departure"] = departure_clock(anchor["time"], anchor["buffer_minutes"], anchor["travel_minutes"], day=anchor["date"], zone=plan["timezone"])
            # Where the time comes from and whether it is already behind us (A2): a passed node's consequence
            # ("only the 23:53 is left") is history, not tonight's options.
            anchor.update(packs.node_timing(self.store, owner, versions, anchor["date"], anchor, at))
            # A9 (D-64): a stored "末班 / 只剩 / 最晚" sentence is marked as archive (when written, source), never a
            # current fact; a later departure found this session voids it.
            anchor.update(packs.archived_claims(self.store, owner, plan or None, anchor["date"], anchor, anchor, at,
                                                language=language))
            instant = local_instant(anchor["date"], anchor["time"], plan["timezone"])
            anchor["passed"] = instant is not None and instant <= aware(at)
        anchors.sort(key=lambda anchor: anchor["passed"])
        return anchors

    def draft_first_part(self, owner: str, text: str, *, points: list | None = None, speaker: str | None = None,
                         subject: list[str] | None = None) -> dict:
        """turn's first part without turn, for a host whose TripWright tools are down (A16, quality judge 8, off_r1: the
        host wrote its own from the plan's files, with the stored “最晚 21:50 出门” and “23:53 末班” on its first line). It
        reads the trip and records nothing: the message is not received, no context is kept. Returns the clock, the
        draft (`first_part`, as turn's) and what to do with it (`next`)."""
        self.bound(owner)
        language = message_language(text)
        points = self._checked_places(owner, first_part.checked_points(points))
        plan = self.versions.current(owner)["plan"] or {}
        at = now()
        anchors = self._hard_nodes(owner, plan, subject, None, at, language=language) if plan else []
        told = packs.point_facts(self.store, owner, plan, points, anchors, at, language,
                                 person=packs.asker(plan, speaker, subject), words=text) if points is not None and plan else None
        clock = self._clock(owner, at, language)
        first = self._quick_first(text, "quick", clock, anchors, plan or None, told, language=language)
        en = language == "en"
        return dict(now=clock, first_part=first, second_part_title=SECOND_TITLES["en" if en else "zh"] if first else None,
                    **(dict(points=told) if told is not None else {}),
                    next=("Write first_part.text before any other tool. After checking, use second_part_title and say differences first."
                          if en else "先把 first_part.text 写出来，再调其他工具；核完用 second_part_title，先讲和第一段的不同。"))

    def _checked_places(self, owner: str, points: list[dict] | None) -> list[dict] | None:
        """Points whose place and words name two different stored places are refused before anything is recorded
        (S4h-a, ns_on_r1 question 2), with what to send instead; the same request_id may be sent again."""
        conflicts = packs.place_conflicts(self.versions.current(owner)["plan"], points) if points else []
        if conflicts:
            raise ValueError("Invalid points: " + "; ".join(conflicts))
        return points

    def _unknown_places(self, plan: dict | None, told: dict | None, *, language: str | None = None) -> list[str]:
        """What `next` says of the places in points that are no stored place and no coordinates (S4h-a, mcponly_r1
        question 1: “airport” was left unread and the first part said only that the time needs checking): which, that
        the first part names none of them and never the plan's place in their stead, and the stored IDs to send."""
        unknown = list(dict.fromkeys([point["unknown"] for point in (told or {}).get("points", []) if point.get("unknown")]
                                     + ([told["at"]["unknown"]] if (told or {}).get("at") and told["at"].get("unknown") else [])))
        if not unknown:
            return []
        en = (language or self.language) == "en"
        said = (", " if en else "、").join(f"“{value}”" for value in unknown)
        return [f"These places in points were not recognized: {said}. Continue without another turn; query by coordinates "
                f"or stop name." if en else
                f"points 里这些地方没认出：{said}。不用再调 turn，按坐标或站名查。"]

    def _asked(self, owner: str, event_id: str) -> list[dict]:
        """What the previous user turn asked (the latest user context of another message): must-go places, real-time data."""
        earlier = [context for context in self.store.all("contexts", owner)
                   if context.get("source_event") != event_id and context.get("from_user", True)]
        latest = max(earlier, key=lambda context: aware(context["created_at"]), default=None)
        return (latest or {}).get("asked") or []

    @staticmethod
    def _turn_places_and_dates(plan: dict | None, scope: dict | None, points: list[dict] | None,
                               text: str | None) -> tuple[set[str], set[str]]:
        """Places and ISO dates touched by this turn's scope, points or message text, for filtering
        `possible_contradictions` down to the notices relevant to this turn."""
        places: set[str] = set()
        dates: set[str] = set()
        if isinstance(scope, dict):
            if scope.get("place") and scope["place"] != "*":
                places.add(str(scope["place"]))
            for key in ("start", "end"):
                if scope.get(key):
                    dates.add(str(scope[key]))
        for point in points or []:
            if isinstance(point, dict) and point.get("place"):
                places.add(str(point["place"]))
        msg = text or ""
        for match in re.findall(r"\b\d{4}-\d{2}-\d{2}\b", msg):
            dates.add(match)
        if plan and msg:
            lowered = msg.casefold()
            for place in plan.get("places") or []:
                pid = str(place.get("id") or "")
                names = [pid, place.get("name"), place.get("name_local"), *(place.get("aliases") or [])]
                if any(isinstance(name, str) and len(name.strip()) >= 2 and name.strip().casefold() in lowered for name in names):
                    if pid:
                        places.add(pid)
        return places, dates

    def _reply_flow(self) -> str:
        return "one" if os.environ.get("TRIPWRIGHT_REPLY_FLOW", "two").lower() == "one" else "two"

    def _first_notes(self, considered: dict, asked: list[dict], recorded: dict, *, language: str | None = None,
                     scenario: str | None = None, options: bool = False) -> str:
        """What shapes the first message itself, after OPEN_FIRST in `next` (trip60): competing preferences become
        options, the questions in `ask` are asked, and a replaced entry is said. No lookup and no state read here; the
        entry-by-entry weighing of consider (which in the replays sent hosts reading the ledger first) and every lookup
        follow the first message in `after_first_part`."""
        en = (language or self.language) == "en"
        notes = []
        if options and scenario in ("plan", "compare"):
            notes.append("These preferences compete: give two or three options with the recommended one marked, record the "
                         "user's words, but do not change the plan until the user chooses an option." if en else
                         "这些偏好互相挤：第一条给两三套方案、标出推荐的；这一条只记用户说的偏好，不改计划；等用户选了一套再改。")
        if recorded.get("replaced"):
            w = consider.words(language or self.language)
            notes.append(("Say what changed: " if en else "回答里说一句这次改了什么：")
                         + w["join"].join(f"{line['old']} → {line['new']}" for line in recorded["replaced"]) + ("." if en else "。"))
        if asked:
            notes.append(consider.words(language or self.language)[
                "ask_urgent" if str(asked[0]["id"]).startswith(gaps.KINDS) else "ask_next"])
        notes.extend(considered.get("hints", []))  # whose line is whose, and the user's line wins: the first message too
        separator = " " if en else ""
        kept = []
        for note in notes:
            if len(separator.join([*kept, note])) <= 420:
                kept.append(note)
        return separator.join(kept)

    def _next(self, considered: dict, asked: list[dict], recorded: dict, *, first: dict | None,
              second_title: str | None, latest: bool = False, unknown: list[str] = (), language: str | None = None,
              scenario: str | None = None, options: bool = False, road: bool = False, opens: bool = False,
              has_plan: bool = True) -> str:
        """Only this message's next actions, bounded for a chat tool result. With `opens` the first message's
        instruction is turn's `next` (OPEN_FIRST), and this is what follows it."""
        en = (language or self.language) == "en"
        parts = []
        if first and self._reply_flow() == "one":
            parts.append("Send first_part.text to the user now (the user is waiting); call query only after sending it." if en else
                         "现在就把 first_part.text 发给用户（用户在等这第一段）；发出去之后再调 query。")
        if road and not opens:
            # round 4 review: no first part on the road is no reason to go silent through the lookups (baseline
            # 2026-11-19: the first text came 4 to 19 minutes after the question in 13 of 15 runs). Review 4: the one
            # sentence comes first, and its material is stored data, not a lookup.
            parts.append(ROAD_OPENING["en" if en else "zh"])
        if en and not opens:
            parts.append(REPLY_IN_ENGLISH)
        # Round 4 review, the user's order (2026-10-29): the answer first, then the save; the page follows the answer.
        parts.append(SAY_BEFORE_SAVE["en" if en else "zh"])
        if opens:
            parts.append(SEPARATE_PARTS["en" if en else "zh"] + FIRST_ARCHIVED["en" if en else "zh"])
            parts.append(WORK_NOTES["en" if en else "zh"])
        elif first:
            parts.append(f"After checking, write {second_title!r} as the second heading; first say what differs "
                         "from first_part, or 'Same as above, checked.'" if en else
                         f"核完后写第二段标题“{second_title}”；标题下先讲和第一段的不同，没有不同就写“和上面一样，已核”。")
            parts.append(SEPARATE_PARTS["en" if en else "zh"] + FIRST_ARCHIVED["en" if en else "zh"])
            parts.append(WORK_NOTES["en" if en else "zh"])
        elif road:
            parts.append(SEPARATE_PARTS["en" if en else "zh"])
            parts.append(WORK_NOTES["en" if en else "zh"])
        else:
            parts.append("Answer this message directly after its necessary lookups; do not invent a first part."
                         if en else "完成必要的查询后直接答这一问，不造第一段。")
            parts.append(WORK_NOTES["en" if en else "zh"])
        if options and scenario in ("plan", "compare") and not opens:
            parts.append("These preferences compete: record the user's words, but do not change the plan until the user chooses "
                         "an option." if en else "这些偏好互相挤：这一条只记用户说的偏好，不改计划；等用户选了一套再改。")
        elif options and scenario in ("plan", "compare"):
            parts.append("Do not change the plan until the user chooses an option." if en else "等用户选了一套再改计划。")
        elif scenario in ("plan", "replan"):
            if has_plan:
                parts.append("For an actual plan edit: state(view='day',date=...), edit its json, propose(days=[json]), commit; "
                             "do not resend the whole trip." if en else
                             "真要改计划：state(view='day',date=...)，改返回的 json，propose(days=[json])，再 commit；不重发整份行程。")
            else:
                parts.append("New plan: call state(view='blank') for the full Trip/Day/notes/tracks/blocks shape, then "
                             "propose(plan=...) and commit." if en else
                             "新建计划：先调 state(view='blank') 看完整字段结构（含 days[].notes 与 plans[].tracks[].blocks[] 示例），再 propose(plan=...)、commit。")
        refused = [line for line in recorded.get("not_recorded", []) if line.get("part") == "record"]
        refused_extra = 0
        if refused:
            reason = str(refused[0].get("reason") or "").strip()
            fix = str(refused[0].get("fix") or "").strip()
            parts.append((f"record ({reason}): {fix}" if reason else f"record: {fix}") if en else
                         (f"record 没记（{reason}）：{fix}" if reason else f"record 没记：{fix}"))
            if opens and reason:
                refused_extra = min(len(reason), 160) + 4
        if recorded.get("replaced") and not opens:
            w = consider.words(language or self.language)
            parts.append(("Say what changed: " if en else "回答里说一句这次改了什么：")
                         + w["join"].join(f"{line['old']} → {line['new']}" for line in recorded["replaced"]) + ("." if en else "。"))
        # What fills the rest of the bound, most useful first. The blind comparison of 2026-11-11 put the web line here:
        # without it hosts stated web findings they had not fetched through the service.
        optional = []
        if latest:
            optional.append("For tonight's latest, call query(kind='latest_departure', arguments={origin,destination}) and use "
                            "its first_line and window." if en else
                            "问今晚最晚：query(kind='latest_departure', arguments={origin,destination})，照它的 first_line、sentences 和 window 说。")
        if first or road or opens:
            optional.append("Something found online: fetch its sentence with query(kind='web_evidence') first, or label it "
                            "unchecked; no process remarks." if en else
                            "网上查到的说法先用 query(kind='web_evidence') 取到原句再写，取不到就标没核；不写过程话。")
        optional.extend([*unknown, considered["next"]])
        if asked and not opens:
            optional.append(consider.words(language or self.language)["ask_next"])
        if considered.get("more_how"):
            optional.append(considered["more_how"])
        if opens or first or road:
            optional.append(PROGRESS_LINE["en" if en else "zh"])
        separator = " " if en else ""
        cap = 600 + refused_extra
        for part in optional:
            if len(separator.join([*parts, part])) <= cap:
                parts.append(part)
        # The first/title/refusal instructions are mandatory; a pathological server-side refusal is still bounded.
        return separator.join(parts)[:cap]

    def _record(self, owner: str, record: dict, event_id: str | None = None, *, language: str) -> tuple[dict, dict]:
        """Apply what a message states in the same transaction as its receipt, so this turn's package already has it.
        Facts never wait for the rest of the message (B3c): an invalid other part leaves them recorded alone. An item
        that would replace a stable entry without the user's own words in this message is left out and listed in
        not_recorded with what to ask (M1); `replaced` lists the entries the others replaced."""
        extra = [part for part, value in record.items() if value and part not in TURN_RECORDS]
        redirect = ""
        if extra:
            redirect = f"turn records {', '.join(TURN_RECORDS)}; send {', '.join(extra)} with propose and commit"
            # For misplaced decisions, also show what needs fixing before the host retries via propose.
            if "decisions" not in extra:
                raise ValueError(redirect)
        try:
            changes = Changes.model_validate(record)
        except ValidationError as error:
            # Each problem with its path in the record, what it needs and what was sent (B3f X1a), e.g.
            # `record.facts.0.true_from: must be an ISO time with a timezone offset (…), got 'this'`.
            message = "Invalid record: " + changes_validation_message(error, "record")
            raise ValueError(f"{redirect}. {message}" if redirect else message) from None
        if redirect:
            raise ValueError(redirect)
        plan = self.versions.current(owner)["plan"]
        if plan is not None:
            people = {person["id"] for person in plan["people"]} | {"*"}
            for entry in [*changes.items, *changes.facts, *changes.pending_checks]:
                if not set(entry.subject) <= people:
                    raise ValueError("Ledger subject is outside trip people")
        noted = []
        normalized_items = []
        for item in changes.items:
            if item.kind == consider.SETTING and (note_key := consider.auto_note_key(item.key)) is not None:
                noted.append(consider.setting_as_note_receipt(item.id, item.key, note_key, language=language))
                item = item.model_copy(update={"key": note_key})
            normalized_items.append(item)
        if noted:
            changes = changes.model_copy(update={"items": normalized_items})
        not_recorded = []
        refused = [(item, self.ledger.stable_refusal(owner, item, Proposal(answered=event_id))) for item in changes.items]
        refused = [(item, reason) for item, reason in refused if reason]
        if refused:
            changes = changes.model_copy(update=dict(items=[item for item in changes.items if item not in [entry for entry, _ in refused]]))
            not_recorded.append(dict(part="items", records=len(refused), ids=[item.id for item, _ in refused],
                                     reason="; ".join(reason for _, reason in refused),
                                     ask="这条定了基本不变，用户本轮没说要改：先问用户，用户说了再记。" if language != "en" else
                                         "This entry is set once and the user did not say to change it this turn: ask the user first."))
        dumped = changes.model_dump(mode="json")
        try:
            with self.store.attempt():
                applied = self.ledger.apply(owner, dumped, answered=event_id, language=language)
        except ValueError as error:
            others = [part for part in TURN_RECORDS if part != "facts" and dumped.get(part)]
            if not (changes.facts and others):
                raise
            not_recorded += [dict(part=part, records=len(dumped[part]), reason=str(error)) for part in others]
            dumped = Changes(facts=changes.facts).model_dump(mode="json")
            applied = self.ledger.apply(owner, dumped, answered=event_id, language=language)
        warnings = []
        if plan is not None and (changes.facts or changes.items):
            report = check_plan(self.store, owner, Trip.model_validate(plan))
            warnings = [check for check in report["checks"] if check["status"] == "conflict" and check["critical"]]
        replaced = []
        for item in changes.items:
            for old_id in self.store.get("items", owner, item.id).get("relations", {}).get("supersedes", []) if item.id in applied["changed"] else []:
                old = self.store.get("items", owner, old_id)
                kind = consider.kind_of(old)
                replaced.append(dict(id=item.id, replaces=old_id, kind=kind, stability=consider.stability(kind), old=old["text"], new=item.text))
        alongside = [dict(id=entry["id"], alongside=entry["alongside"], note=ALONGSIDE[language].format(**entry))
                     for entry in applied.get("alongside", []) if entry["id"] in applied["changed"]]
        kept_noted = [entry for entry in noted if entry["id"] in applied["changed"]]
        return dumped, dict(changed=applied["changed"], not_recorded=not_recorded, warnings=warnings, needs_replan=bool(warnings),
                            crowding=applied["crowding"], **(dict(replaced=replaced) if replaced else {}),
                            **(dict(alongside=alongside) if alongside else {}),
                            **(dict(noted=kept_noted) if kept_noted else {}),
                            **(dict(schedule_warnings=applied["schedule_warnings"]) if applied.get("schedule_warnings") else {}))

    def present_pack(self, owner: str, **arguments) -> dict:
        pack = packs.build(self.store, owner, trip_folder=self.trip_folder(owner), language=self._reply_language(owner), **arguments)
        return packs.present(pack)

    def clock(self, owner: str, at: str | None = None) -> dict:
        return self._clock(owner, at, self._reply_language(owner))

    def _clock(self, owner: str, at: str | None, language: str) -> dict:
        """What "now" is for an answer (A2): the moment of the read in the trip's time zone (the plan's, else the
        repository's default, else UTC), with the sentence the pack's first line uses."""
        from tripwright.render.pack import now_line

        plan = self.versions.current(owner)["plan"]
        zone = plan["timezone"] if plan else (self.repository.timezone() if self.repository is not None else None) or "UTC"
        found = packs.clock(at or now(), zone)
        return dict(found, text=now_line(found, language))

    def _flowed(self, owner: str, tool: str, response, extra: list[dict] | None = None):
        """Every tool result but turn's carries one short reminder of the flow, and whom to dispatch when a step names
        someone (2026-11-12; flow.py)."""
        if not isinstance(response, dict):
            return response
        return dict(response, flow=self.flow.tool(owner, clock(), tool, language=self._reply_language(owner), extra=extra))

    def _reply_language(self, owner: str) -> str:
        return (self.store.latest("contexts", owner) or {}).get("language", self.language)

    def _answer_instruction(self, owner: str) -> dict | None:
        """The first text itself for one-reply hosts, never a second-message flow's state."""
        if self._reply_flow() == "two":
            return None
        latest = self.store.latest("contexts", owner, field="first_text")
        if latest is None:
            return None
        text = self.store.get("events", owner, latest["source_event"])["received"]["text"]
        instruction = ("还没把第一段发给用户的话，最终回答以这段开头，再写 second_part_title 和第二段。"
                       if message_language(text) == "zh" else
                       "If you have not sent the first part, start the final response with this text, then write "
                       "second_part_title and the second part.")
        return dict(text=latest["first_text"], instruction=instruction)

    async def query(self, owner: str, kind: str, arguments: dict, *, from_host: bool = False) -> dict:
        """`from_host`: the call came through the MCP tools, so a lookup no recent turn led to opens with `next`
        (flow.unturned); the command line leaves it False."""
        unturned = self.flow.unturned(owner, clock(), self._reply_language(owner)) if from_host else None
        response = self._flowed(owner, "query", await self._query_tool(owner, kind, arguments))
        return dict(next=unturned, **response) if unturned and isinstance(response, dict) and "next" not in response else response

    async def _query_tool(self, owner: str, kind: str, arguments: dict) -> dict:
        self.bound(owner)
        language = self._reply_language(owner)
        plan = self.versions.current(owner)["plan"]
        if kind == "conflict":
            return self._conflict(owner, arguments, plan, language)
        arguments = checked_arguments(kind, arguments, plan)
        if kind == "transit" and arguments.get("action") == "plan_day":
            from tripwright.solver import prepare

            day = prepare(arguments["day"])
            job = self.jobs.enqueue(owner, "plan_day", dict(day=day, timeout=min(300, max(0.01, float(arguments.get("timeout", 120))))),
                                    self.versions.current(owner)["number"], arguments["idempotency_key"])
            return dict(job_id=job["id"], status=job["status"], notice="Retrieve with result; cancel with result(cancel=true). Solver results require a separate plan proposal.")
        target = arguments.get("target")
        draft_id = target.get("draft_id") if isinstance(target, dict) else None
        if draft_id:
            draft = self.store.get("drafts", owner, draft_id)
            if draft["base_version"] != self.versions.current(owner)["number"] or draft["revision"] != self.ledger.revision(owner):
                raise ValueError("Fact target draft is stale; propose again")
            plan = draft["plan"]
        elif kind == "web_evidence" and isinstance(target, dict):
            from tripwright.evidence import locate as locate_target

            in_committed = False
            if plan is not None:
                try:
                    locate_target(plan, target)
                    in_committed = True
                except ValueError:
                    in_committed = False
            if not in_committed:
                current_num = self.versions.current(owner)["number"]
                current_rev = self.ledger.revision(owner)
                fresh_drafts = [
                    d for d in self.store.all("drafts", owner)
                    if d.get("base_version") == current_num
                    and d.get("revision") == current_rev
                    and d.get("status") != "committed"
                    and isinstance(d.get("plan"), dict)
                ]
                fresh_drafts.sort(key=lambda d: (d.get("status") == "proposed", d.get("created_at") or ""), reverse=True)
                for candidate_draft in fresh_drafts:
                    try:
                        _day, _subj, node, _orig, _dest = locate_target(candidate_draft["plan"], target)
                    except ValueError:
                        continue
                    if target.get("place_id") and node.get("place") != target.get("place_id"):
                        continue
                    plan = candidate_draft["plan"]
                    arguments = dict(arguments, target=dict(target, draft_id=candidate_draft["id"]))
                    break

        # Local times in the answer are the trip's (A5): the plan's zone, else the repository's default.
        zone = (plan or {}).get("timezone") or (self.repository.timezone() if self.repository is not None else None)
        if kind == "latest_departure":
            self._keep_frame(owner, arguments, plan, zone)
        defer_mismatch = None
        if kind == "web_evidence" and arguments.get("type") == "fare" and self.many_trips():
            fare_dates = trips.fare_dates(arguments.get("claim"), date=arguments.get("date"))
            defer_mismatch = trips.date_mismatch(
                self._trips(owner), self.current_trip(owner), fare_dates,
                kind="fare", current_has_plan=bool(plan), language=language,
            )

        current_trip_id = self.current_trip(owner)

        async def lookup():
            async with asyncio.timeout(self.query_timeout):
                return await self.query_router.query(owner, kind, arguments, plan, zone=zone, at=now(), language=language,
                                                     defer_trip_mismatch=defer_mismatch, trip_id=current_trip_id)

        before = {record["id"] for record in self.store.all("evidence", owner)}
        try:
            result = await asyncio.wrap_future(self.jobs.submit(lookup()))
        except TimeoutError:
            # A11: a timed-out departure lookup says nothing was checked; “retain the plan” sent a host to its stored “末班”
            return {**dict(status="unverified", reason="The data-source query exceeded its time budget.",
                           consequence="This fact could not be verified in time.", alternative="Confirm locally or retain the previous safe plan."),
                    **(lookup_failed("timeout", language) if kind in ("latest_departure", "transit") else {})}
        self.record_evidence(owner, before, key=f"query:{identifier('Q')}")
        instruction = self._answer_instruction(owner)
        return dict(reply_begins_with=instruction, **result) if instruction else result

    def _keep_frame(self, owner: str, arguments: dict, plan: dict | None, zone: str | None) -> None:
        """A quick question whose turn asked for the latest departure is framed by the service (A10, D-67): its lookups
        name no hard node (S4h-a, stage 4 exit judge, codex_r1 question 1: the host added the plan's 05:45 queue as
        anchor_id after the frame's lookup, and its second part moved the user's night at the airport to leaving at
        dawn). Within FRAME_MINUTES of that turn (a “继续” turn carries it), latest_departure with anchor_id, or with
        `by` or `board_at` at a hard node's own time, is refused with what to send. A time the user names is not a hard
        node's and passes, as do other scenarios and lookups after the half hour."""
        from tripwright.query import anchors as plan_anchors, moment

        named = [key for key in ("anchor_id", "by", "board_at") if arguments.get(key)]
        if not named:
            return
        at = aware(now())
        written = [context for context in self.store.all("contexts", owner) if aware(context["created_at"]) <= at + timedelta(minutes=1)]
        latest = max(reversed(written), key=lambda context: aware(context["created_at"]), default=None)  # the later written of a tie
        frame = (latest or {}).get("frame") or {}
        if not frame.get("asks_latest") or SKELETON.get(frame.get("scenario")) != "quick" or \
                aware(latest["created_at"]) < at - timedelta(minutes=FRAME_MINUTES):
            return
        if "anchor_id" in named:
            key, node = "anchor_id", arguments["anchor_id"]
        else:
            key = named[0]
            try:
                instant = moment(arguments[key], arguments.get("date"), ZoneInfo(arguments.get("timezone") or zone or "UTC"), key)
            except ValueError:
                return  # its own check says what is wrong with it
            node = next((anchor["id"] for _, anchor, found in plan_anchors(plan) if found == instant), None)
            if node is None:
                return
        request = latest.get("continues") or latest.get("request_id")
        raise ValueError(f"Invalid query arguments: arguments.{key}: this question (turn request_id {request}) asks for the latest "
                         f"departure, and the service frames it: send origin and destination only (no anchor_id, by or board_at"
                         f"{f'; {arguments[key]!r} is hard node {node!r}' if key != 'anchor_id' else ''}). The result gives "
                         f"tonight's last connection and the next time to keep after it with when to leave for it (hard_node); "
                         f"the second part opens with its first_line.")

    def _conflict(self, owner: str, arguments, plan: dict | None, language: str) -> dict:
        """query(kind="conflict") (decide.py): one question for a conflict found after the plan was decided, stored in
        the repository like evidence (an outbox operation carries it), with `say` ready to send."""
        if not isinstance(arguments, dict):
            raise ValueError(f"arguments must be an object, got {json_type(arguments)}")
        evidence = None
        if arguments.get("evidence_id"):
            evidence = self.store.get("evidence", owner, arguments["evidence_id"])
        written = [context for context in self.store.all("contexts", owner)]
        latest = max(written, key=lambda context: aware(context["created_at"]), default=None)
        zone = (plan or {}).get("timezone") or (self.repository.timezone() if self.repository is not None else None)

        def local(value):
            if not value:
                return None
            moment = aware(value)
            return (moment.astimezone(ZoneInfo(zone)) if zone else moment).strftime("%m-%d %H:%M")

        question = decide.record(self.store, owner, plan, arguments, evidence=evidence,
                                 source_event=(latest or {}).get("source_event"), language=language, local=local)
        if self.committer is not None and not question.get("reused"):
            self.take_in()
            with self.store.transaction():
                self.outbox.add(owner, kind="job", tool="job", key=f"conflict:{question['id']}", records=[question["id"]],
                                replay=dict(undecided=[question]))
            self.committer.poke()
        how = DECIDE_HOW["en" if language == "en" else "zh"]
        queued = question.get("status") == "pending"
        if queued:
            how = QUESTION_WAITS["en" if language == "en" else "zh"].format(id=question["queued_after"])
        return dict(status="recorded", kind="conflict", id=question["id"], say=question["say"], options=question["options"],
                    recommended=question["recommended"], default=question["default"], by=question.get("by"),
                    reused=bool(question.get("reused")), queued=queued, ask_now=not queued,
                    **({"queued_after": question["queued_after"]} if queued else {}), next=how)

    def record_evidence(self, owner: str, before: set[str], *, key: str):
        """Evidence written by a lookup or a deep job is canonical (evidence/); an outbox operation carries it so a
        rejected push can replay it."""
        if self.committer is None:
            return
        self.take_in()
        with self.store.transaction():
            added = [record for record in self.store.all("evidence", owner) if record["id"] not in before]
            if added:
                self.outbox.add(owner, kind="job", tool="job", key=key, records=[record["id"] for record in added],
                                replay=dict(evidence=added))

    async def _requery(self, owner: str, plan: dict, *, draft_id: str | None = None):
        before = {record["id"] for record in self.store.all("evidence", owner)}
        try:
            async with asyncio.timeout(self.deep_timeout):
                return await self.query_router.recheck(owner, plan, draft_id=draft_id)
        except TimeoutError:
            raise ValueError("Deep verification exceeded its time budget; unresolved facts remain unverified") from None
        finally:
            self.record_evidence(owner, before, key=f"deep:{identifier('Q')}")

    async def _plan_day(self, owner: str, payload: dict):
        from tripwright.providers.common import request_scope
        from tripwright.solver import solve_day

        if not all(hasattr(self.query_router.transit, method) for method in ("resolve", "day")):
            return dict(status="unverified", reason="Day solving requires a configured whole-day transit provider.")
        with request_scope(client=owner):
            return await solve_day(payload["day"], provider=self.query_router.transit, timeout=payload["timeout"])

    def propose(self, owner: str, **arguments) -> dict:
        arguments = self._this_message(owner, arguments)
        # G16: a client may leave the bookkeeping out. The key is made from the whole call here, before the
        # requirements are split off, so the same call sent again finds both of its drafts.
        restoring = arguments.get("restore_version") is not None and arguments.get("ctx_id")
        arguments = dict(arguments, idempotency_key=arguments.get("idempotency_key") or (
            f"restore:{arguments['ctx_id']}:{arguments['restore_version']}" if restoring else proposal_key(arguments)))
        if arguments.get("restore_version") is None:
            self._preflight_repo_destination(owner, arguments)
        first = None
        try:
            arguments, first = self._requirements_first(owner, arguments)
            if restoring:
                # the host decided which version the user wants back: one call does it (2026-11-28), no commit after it
                response = self._restore_now(owner, arguments)
                return dict(response, recorded_first=first) if first else response
            response = self._propose_tool(owner, **arguments)
            if first:
                response = dict(response, recorded_first=first)
                if first.get("committed") and response["status"] == "rejected":
                    # The requirements are already in the ledger: say so, not "nothing will be recorded", so the agent
                    # neither tells the user nothing was kept nor proposes the same entries again.
                    reasons = [reason.replace("commit preferences without a plan, then change the plan after the user chooses",
                                              "they are recorded; change the plan after the user chooses")
                               for reason in self.store.get("drafts", owner, response["draft_id"]).get("refused") or []]
                    response["notice"] = (f"The message's requirements are recorded (version {first['version']}); only the plan change "
                                          "was refused" + (": " + "; ".join(reasons) if reasons else "") + ".")
            draft = self.store.get("drafts", owner, response["draft_id"])
            scenario = self.store.get("contexts", owner, draft["ctx_id"])["bundle"]["scenario"]
            ids = dict(draft_id=response["draft_id"], job_id=draft.get("job_id"), ctx_id=draft["ctx_id"], event_id=draft["source_event"],
                       base_version=self.versions.current(owner)["number"])
            named = self.flow.after_propose(draft, scenario, self._reply_language(owner), ids)
            return self._flowed(owner, "propose", response, named)
        finally:
            if self.committer is not None and first and first.get("committed"):
                self.committer.poke()

    def _restored(self, owner: str, number: int, arguments: dict) -> dict:
        """`propose(restore_version=N)`: the draft is version N's whole plan with the records the turns after it made taken
        back, and the records that were in force at N and were taken back only by an earlier undo put back (2026-11-28:
        going forward again to a version an undo had passed must bring its entries back too); `_restore_now` commits it."""
        if any(arguments.get(name) is not None for name in ("plan", "days", "places", "bookings", "blocks")):
            raise ValueError("restore_version takes that version's whole plan; send no plan, days, places, bookings or blocks with it")
        if isinstance(number, bool) or not isinstance(number, int):
            raise ValueError(f"restore_version is a version number, got {number!r}")
        old = next((version for version in self.store.all("versions", owner) if version["number"] == number), None)
        if old is None or not old.get("plan"):
            raise ValueError(f"No saved plan in version {number}; state(view='history') lists the versions")
        changes = dict(arguments.get("changes") or {})
        english = self._reply_language(owner) == "en"
        changes.setdefault("why", (f"restores version {number}" if english else f"恢复到第 {number} 版"))
        named = {entry.get("id") for entry in changes.get("withdraw") or [] if isinstance(entry, dict)}
        taken = [dict(id=record["id"], filled_by="service",
                      reason=(f"taken back with the undo to version {number}" if english else f"随撤回到第 {number} 版撤掉"))
                 for record in self._undone_records(owner, number) if record["id"] not in named]
        if taken:
            changes["withdraw"] = [*(changes.get("withdraw") or []), *taken]
        back = [dict(id=record["id"], reason=(f"back in force with the return to version {number}" if english
                                                else f"随回到第 {number} 版恢复"))
                for record in self._put_back_records(owner, number)]
        if back:
            changes["reinstate"] = back
        return dict(arguments, plan=encode_copy(old["plan"]), changes=changes)

    def _undone_events(self, owner: str, number: int, *, besides: str | None = None) -> set:
        """The messages whose versions came after version `number` (the turns an undo to it takes back)."""
        return {version.get("source_event") for version in self.store.all("versions", owner)
                if version["number"] > number and version["id"] != besides} - {None}

    def _undone_records(self, owner: str, number: int) -> list[dict]:
        """The active records the versions after `number` recorded: requirements, decisions and facts. An undo takes all
        of them back, not only the ones the service can tell for certain broke something (round 4, 2.1: a judgement
        made on a wrong plan must not stand in the way). A record from before `number` is never taken."""
        events = self._undone_events(owner, number)
        return [record for table in ("items", "decisions", "facts") for record in self.store.all(table, owner)
                if record.get("status") == "active" and record["source"].get("event") in events]

    def _put_back_records(self, owner: str, number: int) -> list[dict]:
        """The records that were in force at version `number` and that only an undo after it took back (`withdrawn.by` is
        `service`, and at `number` it was still in force: `_out_at`): going back to `number` puts them in force again.
        One an undo had already taken back by version `number` was not in force then and stays out (2026-11-28 review:
        v4, an undo to v1, took a must back; going back to v4 must not bring it in force). A record the user took back, or
        the host did on the user's words, stays out; so does one whose statement is in force again by a newer record."""
        events = self._undone_events(owner, number)
        out = self._out_at(owner, number)
        active = {(table, record.get("key") or record.get("question")) for table in ("items", "decisions", "facts")
                  for record in self.store.all(table, owner) if record.get("status") == "active"}
        return [record for table in ("items", "decisions", "facts") for record in self.store.all(table, owner)
                if record.get("status") == "superseded" and (record.get("withdrawn") or {}).get("by") == "service"
                and not out(record)
                and record["source"].get("event") not in events
                and (table, record.get("key") or record.get("question")) not in active]

    def _out_at(self, owner: str, number: int):
        """Whether the service had taken a record back at version `number`: its withdrawals and puts-back (the
        `changes.withdraw` entries marked `filled_by: service` and `changes.reinstate` of each version's draft), played in
        version order up to `number`, the last one standing. By version, not by message: one message can make an undo
        version and then another change, and the same record can be taken back, put back and taken back again
        (2026-11-28 review, probes A, H, I). A version whose draft is not stored here (replayed from another machine)
        counts by the record's own withdrawal: its message made that version."""
        state, missing = {}, set()
        for version in sorted(self.store.all("versions", owner), key=lambda version: version["number"]):
            if version["number"] > number:
                break
            draft = None
            if version.get("draft_id"):
                try:
                    draft = self.store.get("drafts", owner, version["draft_id"])
                except ValueError:
                    draft = None
            if draft is None:
                missing.add(version.get("source_event"))
                continue
            changes = draft.get("changes") or {}
            for entry in changes.get("withdraw") or []:
                if isinstance(entry, dict) and entry.get("filled_by") == "service":
                    state[entry.get("id")] = True
            for entry in changes.get("reinstate") or []:
                if isinstance(entry, dict):
                    state[entry.get("id")] = False
        missing.discard(None)
        return lambda record: state.get(record["id"], (record.get("withdrawn") or {}).get("event") in missing)

    def _settings_not_in_effect(self, owner: str, items: list[dict], language: str) -> list[dict]:
        """The settings among `items` that do not take effect, each with why and how to record it again
        (consider.setting_not_in_effect)."""
        at = now()
        return [found for item in items if item.get("kind") == consider.SETTING
                for found in [consider.setting_not_in_effect(self.store, owner, item, at=at, language=language)] if found]

    def _this_message(self, owner: str, arguments: dict) -> dict:
        """`source.event: "this"` in propose's changes is the message of its `ctx_id`, as it is in turn's record
        (2026-11-12 runs: 7 of 12 first proposals sent "this" and were refused). Any other value is left to the checks."""
        changes, ctx_id = arguments.get("changes"), arguments.get("ctx_id")
        if not isinstance(changes, dict) or not ctx_id:
            return arguments
        named = [entry for part in changes.values() if isinstance(part, list) for entry in part
                 if isinstance(entry, dict) and isinstance(entry.get("source"), dict) and entry["source"].get("event") == "this"]
        if not named:
            return arguments
        try:
            event_id = self.store.get("contexts", owner, ctx_id)["source_event"]
        except ValueError:
            return arguments  # an unknown ctx_id is refused by propose itself
        changes = encode_copy(changes)
        for part in changes.values():
            for entry in part if isinstance(part, list) else []:
                if isinstance(entry, dict) and isinstance(entry.get("source"), dict) and entry["source"].get("event") == "this":
                    entry["source"]["event"] = event_id
        return dict(arguments, changes=changes)

    def _message_recorded(self, owner: str, event_id: str) -> bool:
        return any((record.get("source") or {}).get("event") == event_id
                   for table in ("items", "facts", "decisions") for record in self.store.all(table, owner))

    def _preflight_repo_destination(self, owner: str, arguments: dict, *, first_trip: str | None = None) -> None:
        """Check the destination before a split requirements commit can select a trip or change its ledger."""
        if not self.many_trips():
            return
        self.bound(owner)
        patch = plan_patch(arguments)
        plan = arguments.get("plan")
        trip = self.current_trip(owner)
        incoming_dates = trips.plan_dates(plan, days=patch.get("days"), bookings=patch.get("bookings"))
        if arguments.get("restore_version") is None and incoming_dates:
            mismatch = trips.date_mismatch(
                self._trips(owner), trip, incoming_dates,
                kind="plan", current_has_plan=bool(self.versions.current(owner)["plan"]),
                language="en" if self._reply_language(owner) == "en" else "zh",
            )
            if mismatch is not None:
                raise ValueError(mismatch["say"])
        if plan is not None:
            if not isinstance(plan, dict) or "id" not in plan:
                checked_plan(plan)
            wanted = plan["id"]
        elif first_trip is not None:
            wanted = first_trip
        elif not patch and self.committer is not None and not trip:
            raise ValueError("Open a trip with turn(new_trip=...) before saving ledger records without a plan")
        else:
            return
        if not isinstance(wanted, str) or not wanted.strip():
            raise ValueError("plan.id must be a non-empty trip ID")
        folder = layout.trip_folder(wanted)
        if trip and wanted != trip:
            raise ValueError(
                f"plan.id must be the current trip {trip!r}; switch with turn(trip={wanted!r}) or open a new trip with turn(new_trip=...)"
            )
        if not trip and self.repository is not None and (self.repository.root / folder).exists():
            raise ValueError(f"Trip {wanted!r} already exists; select it with turn(trip={wanted!r})")

    def _requirements_first(self, owner: str, arguments: dict) -> tuple[dict, dict | None]:
        """A draft that both records what the message states and changes the plan: the records are committed first,
        as their own ledger-only version, and the plan is proposed on top of it (2026-11-12, the user: "these
        requirements must never be lost"). Before, the verifier finding the plan incomplete left the whole draft
        uncommitted, and the requirements with it (6 of 10 live runs). The records are what the user said; they need
        no plan check, as a turn's record needs none. When they cannot be committed alone, they stay in the draft."""
        changes = arguments.get("changes") or {}
        if arguments.get("restore_version") is not None and any(arguments.get(part) is not None for part in ("plan", *PLAN_PATCHES)):
            return arguments, None  # Let _restored reject the mixed request before any ledger write.
        records = {part: changes[part] for part in TURN_RECORDS if changes.get(part)}
        if not records or all(arguments.get(part) is None for part in ("plan", *PLAN_PATCHES, "restore_version")):
            return arguments, None
        key = f"{arguments.get('idempotency_key')}:requirements"
        done = next((draft for draft in self.store.all("drafts", owner) if draft.get("idempotency_key") == key), None)
        rest = {part: value for part, value in changes.items() if part not in records}
        if done is not None and done.get("status") == "committed":
            # the same call sent again (a client retrying): the records went first then; send the rest as then
            version = next((v["number"] for v in self.store.all("versions", owner) if v.get("draft_id") == done["id"]), None)
            return dict(arguments, changes=rest or None), dict(committed=True, draft_id=done["id"], version=version,
                                                                parts=sorted(records))
        context = self.store.get("contexts", owner, arguments.get("ctx_id")) if arguments.get("ctx_id") else None
        if context is None or self._message_recorded(owner, context["source_event"]):
            return arguments, None  # already in the ledger (the turn recorded it): nothing to put first
        plan = arguments.get("plan")
        first_trip = plan.get("id") if isinstance(plan, dict) else None
        if done is not None and done.get("status") == "proposed":
            if done.get("not_recorded"):
                return arguments, dict(committed=False, draft_id=done["id"], reason=done["status"])
            try:
                version = self._commit_tool(owner, done["id"], key, wait=0, first_trip=first_trip, poke=False)
            except ValueError as error:
                return arguments, dict(committed=False, draft_id=done["id"], reason=str(error))
            return dict(arguments, changes=rest or None), dict(
                committed=True, draft_id=done["id"], version=version["number"], parts=sorted(records),
                **({k: version[k] for k in ("settings_not_in_effect", "settings_noted") if k in version}),
            )
        try:
            ledger = self._propose_tool(owner, ctx_id=arguments.get("ctx_id"), base_version=arguments.get("base_version"),
                                        changes=records, idempotency_key=key, first_trip=first_trip)
            if ledger["status"] != "proposed" or ledger.get("not_recorded"):
                return arguments, dict(committed=False, draft_id=ledger["draft_id"], reason=ledger.get("notice") or ledger["status"])
            version = self._commit_tool(owner, ledger["draft_id"], key, wait=0, first_trip=first_trip, poke=False)
        except ValueError as error:
            return arguments, dict(committed=False, reason=str(error))
        return dict(arguments, changes=rest or None), dict(committed=True, draft_id=ledger["draft_id"], version=version["number"],
                                                            parts=sorted(records),
                                                            **({k: version[k] for k in ("settings_not_in_effect", "settings_noted") if k in version}))

    def _propose_tool(self, owner: str, *, first_trip: str | None = None, **arguments) -> dict:
        self.bound(owner)
        changes = arguments.get("changes")
        if isinstance(changes, dict) and isinstance(changes.get("withdraw"), list):
            # only the service marks what it takes back with an undo (filled_by=service); a host's mark is dropped
            arguments["changes"] = dict(changes, withdraw=[{key: value for key, value in entry.items() if key != "filled_by"}
                                                           if isinstance(entry, dict) else entry for entry in changes["withdraw"]])
        if isinstance(arguments.get("changes"), dict) and "reinstate" in arguments["changes"]:
            arguments["changes"] = {key: value for key, value in arguments["changes"].items() if key != "reinstate"}  # the service's only
        restored = arguments.get("restore_version")
        if restored is not None:
            arguments = self._restored(owner, restored, arguments)
        self._preflight_repo_destination(owner, arguments, first_trip=first_trip)
        arguments.pop("restore_version", None)
        patch = plan_patch(arguments)
        for name in PLAN_PATCHES:
            arguments.pop(name, None)
        if patch:
            current_before = self.versions.current(owner)["plan"]
            arguments["plan"] = merged_plan(current_before, days=patch.get("days") or [], places=patch.get("places") or [],
                                            bookings=patch.get("bookings") or [])
            if "blocks" in patch:  # after the whole days, so a block of a day sent whole can still be changed
                arguments["plan"] = merged_blocks(arguments["plan"], patch["blocks"])
        problems = []
        if arguments.get("plan") is not None:
            try:
                checked_plan(arguments["plan"])
            except ValueError as error:
                problems.append(str(error))
            for index, place in enumerate(arguments["plan"].get("places") or []):
                # a wrong shape (2026-11-12: hours_source sent as a sentence) is already in problems from checked_plan;
                # reading it as a mapping here raised AttributeError, and the host got only “unexpected server error”
                source = place.get("hours_source") if isinstance(place, dict) else None
                cited = source.get("evidence_id") if isinstance(source, dict) else None
                if cited and not self._has("evidence", owner, cited):
                    problems.append(f"Invalid plan: plan.places.{index}.hours_source.evidence_id: no evidence {cited!r} in this trip; "
                                    "record the page with query(kind=\"web_evidence\") first")
        arguments["changes"] = normalize_record_people(arguments.get("changes") or {}, arguments.get("plan") or
                                                         self.versions.current(owner)["plan"], "changes")
        if isinstance(arguments["changes"], dict) and arguments["changes"].get("pending_checks") and self._has("contexts", owner, arguments.get("ctx_id")):
            context = self.store.get("contexts", owner, arguments["ctx_id"])
            # at the turn's own time, so a retry of the same proposal is the same proposal
            arguments["changes"] = dict(arguments["changes"], pending_checks=complete_checks(
                arguments["changes"]["pending_checks"], plan=arguments.get("plan") or self.versions.current(owner)["plan"],
                event_id=context["source_event"], at=context["snapshot"]["taken_at"], language=context.get("language") or self.language))
        try:
            Changes.model_validate(arguments["changes"])
        except ValidationError as error:
            problems.append("Invalid changes: " + changes_validation_message(error))
        if arguments.get("usages") is not None:
            try:
                arguments["usages"] = checked_usages(arguments["usages"])
            except ValueError as error:
                problems.append(str(error))
        if problems:
            raise ValueError("Invalid proposal: " + " | ".join(problems))
        settings_noted = []
        if isinstance(arguments.get("changes"), dict) and isinstance(arguments["changes"].get("items"), list):
            language_for_note = "en" if self._reply_language(owner) == "en" else "zh"
            copied_items = []
            for entry in arguments["changes"]["items"]:
                if isinstance(entry, dict) and entry.get("kind") == consider.SETTING:
                    note_key = consider.auto_note_key(entry.get("key", ""))
                    if note_key is not None:
                        updated_entry = dict(entry)
                        updated_entry.setdefault("id", identifier("I"))
                        settings_noted.append(consider.setting_as_note_receipt(
                            updated_entry["id"], entry["key"], note_key, language=language_for_note
                        ))
                        updated_entry["key"] = note_key
                        copied_items.append(updated_entry)
                        continue
                copied_items.append(entry)
            if settings_noted:
                arguments["changes"] = dict(arguments["changes"], items=copied_items)
        self.take_in()
        before_ev = {record["id"] for record in self.store.all("evidence", owner)}
        draft = self.versions.propose(owner, restore_from=restored, **arguments)
        self.record_evidence(owner, before_ev, key=f"bind:{draft['id']}")
        context = self.store.get("contexts", owner, draft["ctx_id"])
        scenario = context["bundle"]["scenario"]
        if not ledger_only(draft) and scenario in ("plan", "compare") and (context.get("options_pending") or draft["checks"].get("crowding")):
            # Keep both preferences on record only through a separate ledger draft; never choose a plan for the user.
            draft.update(options_pending=True, status="rejected",
                         refused=[*draft.get("refused", []),
                                  "Competing preferences need the user's option; commit preferences without a plan, then change the plan after the user chooses"])
            self.store.put("drafts", owner, draft)
        if "verify" not in draft or settings_noted:
            with self.store.transaction():
                draft = self.store.get("drafts", owner, draft["id"])
                if "verify" not in draft:
                    pack_id = identifier("CTX")
                    shown = self.present_pack(owner, kind="wide", scenario=self.store.get("contexts", owner, draft["ctx_id"])["bundle"]["scenario"],
                                              pack_id=pack_id, snapshot=draft["snapshot"], at=draft["snapshot"]["taken_at"], candidate=draft["id"])
                    draft["verify"] = dict(pack=shown["pack"], markdown=shown["markdown"], meta=shown["meta"], tokens=shown["tokens"])
                if settings_noted and not draft.get("settings_noted"):
                    draft["settings_noted"] = settings_noted
                self.store.put("drafts", owner, draft)
        unchanged_plan = ledger_only(draft)
        notice = None
        if draft.get("refused"):
            # D-51: a user decision that only touches an old lock refuses the proposal; lock_changes says where to decide again.
            notice = "Refused, nothing will be recorded: " + "; ".join(draft["refused"]) + "."
        elif draft.get("not_recorded"):
            notice = ("Facts will be recorded; not recorded: " + "; ".join(
                f"{part['part']} ({part['records']}): {part['reason']}" for part in draft["not_recorded"])
                + ". Correct those parts and propose them again.")
        elif unchanged_plan and draft["checks"]["conflicts"]:
            notice = "The ledger change will be recorded; the unchanged plan conflicts with it and will be marked needs_replan."
        elif draft["status"] == "rejected" and draft["changes"].get("facts"):
            notice = "A rejected plan proposal records nothing, including its facts; propose the facts without a plan to record them now."
        # What the proposal does to user locks, said in the answer (D-36, D-49): made from the operations the ledger
        # admitted in the preview (ledger.lock_receipt); a correction waits for the user.
        locks = draft.get("lock_changes")
        asks = self.asks_first(owner)
        ask = self.versions.unanswered(owner, draft.get("ask") or [])[0] if asks else draft.get("ask") or []
        words = ASK_WITH_REFUSAL if draft["status"] != "proposed" else ASK_USER if asks else TELL_USER
        language = "en" if self._reply_language(owner) == "en" else "zh"
        from tripwright.evidence import (
            opening_hours_record, opening_hours_target, place_has_price_evidence,
            place_official_urls, place_verified_hours_urls, verify_noise_reason,
        )

        verify_calls = [
            dict(id=check["id"], reason=check["reason"], **check["record"])
            for check in ask
            if check.get("record") and verify_noise_reason(draft["plan"], check) is None
        ]
        auto_check = None
        if self.query_router.pages is not None and draft.get("job_id") and not unchanged_plan:
            plan_obj = draft.get("plan") or {}
            places_by_id = {p.get("id"): p for p in (plan_obj.get("places") or [])
                            if isinstance(p, dict) and p.get("id")}
            unverified_hours_pids = {
                ((call.get("arguments") or {}).get("target") or {}).get("place_id")
                for call in verify_calls
                if ((call.get("arguments") or {}).get("target") or {}).get("fact") == "opening_hours"
            }
            auto_places: list[dict] = []
            seen_pids: set[str] = set()
            for day in plan_obj.get("days") or []:
                for option in day.get("plans") or []:
                    for track in option.get("tracks") or []:
                        for block in track.get("blocks") or []:
                            if block.get("kind") not in ("visit", "meal"):
                                continue
                            pid = block.get("place")
                            if not pid or pid in seen_pids or pid not in places_by_id:
                                continue
                            stub = dict(
                                id=f"evidence:{day['date']}:{block['id']}:opening_hours",
                                details=dict(place=pid),
                                record=opening_hours_record(opening_hours_target(block["id"], day["date"], place_id=pid)),
                            )
                            if verify_noise_reason(plan_obj, stub) is not None:
                                continue
                            h_urls = place_official_urls(places_by_id[pid]) if pid in unverified_hours_pids else []
                            p_urls = (
                                place_official_urls(
                                    places_by_id[pid],
                                    extra_urls=place_verified_hours_urls(self.store, owner, pid, at=now()),
                                )
                                if not place_has_price_evidence(self.store, owner, pid, at=now())
                                else []
                            )
                            need_h = bool(h_urls)
                            need_p = bool(p_urls)
                            if not (need_h or need_p):
                                continue
                            urls = p_urls or h_urls
                            seen_pids.add(pid)
                            facts = [f for f, flag in (("opening_hours", need_h), ("price", need_p)) if flag]
                            auto_places.append(dict(place_id=pid, facts=facts, urls=[u for _, u in urls]))
            if auto_places:
                auto_check = dict(
                    job_id=draft["job_id"],
                    places=auto_places,
                    note=("后台 deep_check 正在按官网地址自取营业时间与门票价，不拖慢当前回执；可调 result(job_id) 查看核验结果与不可读原因。"
                          if language == "zh" else
                          "Background deep_check is fetching these official URLs for opening hours and ticket prices "
                          "without delaying propose; call result(job_id) to inspect bound facts or unavailable reasons."),
                )
        base_how = words[language].format(n=len(ask))
        if ask and words is TELL_USER and verify_calls:
            verifiable = len(verify_calls)
            unverifiable = len(ask) - verifiable
            all_oh = all(((v.get("arguments") or {}).get("target") or {}).get("fact") == "opening_hours" for v in verify_calls)
            label = (("条营业时间" if all_oh else "条") if language == "zh" else
                     ("opening_hours item(s)" if all_oh else "item(s)"))
            steps = VERIFY_FIRST[language]
            how_text = steps["how"].format(
                n=len(ask),
                lead=(steps["some"] if unverifiable else steps["all"]).format(k=verifiable, label=label),
                after=(steps["rest"] if unverifiable else steps["done"]).format(m=unverifiable))
        elif ask and words is not ASK_WITH_REFUSAL:
            verifiable = len(verify_calls)
            unverifiable = len(ask) - verifiable
            all_oh = bool(verify_calls) and all(
                ((v.get("arguments") or {}).get("target") or {}).get("fact") == "opening_hours" for v in verify_calls
            )
            label_zh = "条营业时间" if all_oh else "条"
            label_en = "opening_hours item(s)" if all_oh else "item(s)"
            if verifiable and not unverifiable:
                tail = (
                    f"先核再存：这 {verifiable} {label_zh}可先照 verify 记官网证据，记完直接 commit(draft_id)（不必带 accept_unverified）；查不到官网再照上面处理。"
                    if language == "zh" else
                    f"Verify first: all {verifiable} {label_en} can be verified via verify, then commit(draft_id) without accept_unverified; if unavailable, follow above."
                )
            elif verifiable and unverifiable:
                tail = (
                    f"其中 {verifiable} {label_zh}可先照 verify 记官网证据；其余 {unverifiable} 条目前无工具可核，可带着未核提交。"
                    if language == "zh" else
                    f"Verify the {verifiable} {label_en} via verify first; the other {unverifiable} item(s) have no automated check and may be committed unverified."
                )
            else:
                tail = (
                    f"这 {unverifiable} 条目前无工具可核，可以带着未核提交。"
                    if language == "zh" else
                    f"These {unverifiable} item(s) have no automated check and may be committed unverified."
                )
            how_text = base_how + (" " if language == "en" else "") + tail
        else:
            how_text = base_how
        asking = {"ask_user" if asks else "tell_user": dict(
            how=how_text,
            **(dict(verify=verify_calls) if verify_calls else {}),
            unverified=[{key: check[key] for key in ("id", "text", "details", "consequence", "alternative")} for check in ask],
            **({} if words is ASK_WITH_REFUSAL else dict(options=save_options(asks, len(ask), draft["base_version"], language))),
            **({} if asks or words is ASK_WITH_REFUSAL else dict(say=UNDO_SAY[language])))} if ask else {}
        commit_line = (dict(commit=COMMIT_PLAIN[language].format(draft=draft["id"]))
                       if draft["status"] == "proposed" and not ask and self.versions.verifier_allows_plain_commit(owner, draft)
                       else {})
        from tripwright.checks import missing_coords_reminder

        coords_hint = (missing_coords_reminder(draft["plan"], language)
                       if not unchanged_plan and draft["status"] == "proposed" else None)
        from tripwright.contradictions import CONTRADICTIONS_NOTE
        from tripwright.verify_ledger import scan_plan_unverified

        verify_triage: str | None = None
        if not unchanged_plan and draft["status"] == "proposed":
            draft_refs = {
                c["source_ref"]
                for c in (draft.get("changes") or {}).get("pending_checks", [])
                if isinstance(c, dict) and c.get("source_ref")
            }
            _, verify_triage = scan_plan_unverified(
                self.store, owner, draft["plan"], event_id=draft["source_event"],
                at=now(), language=language, extra_existing_refs=draft_refs,
            )
            if verify_triage and "tell_user" in asking:
                asking["tell_user"]["verify_triage"] = verify_triage

        draft_contradictions = draft["checks"].get("possible_contradictions", [])
        schedule_warnings = draft["checks"].get("schedule_warnings") or []
        response = dict(draft_id=draft["id"], base_version=draft["base_version"], status=draft["status"], **asking, **commit_line,
                    **(dict(missing_coords=coords_hint) if coords_hint else {}),
                    **(dict(verify_triage=verify_triage) if verify_triage else {}),
                    **(dict(schedule_warnings=schedule_warnings) if schedule_warnings else {}),
                    checks=draft["checks"], job_id=draft.get("job_id"), usages=draft["usages"], snapshot=draft["snapshot"],
                    **(dict(auto_check=auto_check) if auto_check else {}),
                    **(dict(lock_changes=locks) if locks else {}), changelog=draft.get("changelog", []),
                    warnings=draft["checks"]["conflicts"] if unchanged_plan else [],
                    not_recorded=draft.get("not_recorded", []), notice=notice, crowding=draft["checks"].get("crowding", []),
                    possible_contradictions=draft_contradictions,
                    **(dict(possible_contradictions_note=CONTRADICTIONS_NOTE[language]) if draft_contradictions else {}),
                    **(dict(settings_noted=draft["settings_noted"]) if draft.get("settings_noted") else {}),
                    verify=dict(pack_id=draft["verify"]["pack"]["pack_id"], tokens=draft["verify"]["tokens"],
                                how=f"state(view='pack', draft_id='{draft['id']}') returns the wide pack and the complete candidate for the verifier"))
        return response

    def commit(self, owner: str, draft_id: str, idempotency_key: str | None = None, *, accept_unverified: bool = False,
               ask_first: bool = False, wait: float | None = None) -> dict:
        """`ask_first`: the call comes from a host agent, so accept_unverified counts only after another message has
        arrived through turn (versions.commit). The MCP adapter sets it from asks_first(); code that seeds or tests a
        trip vouches for the user itself."""
        return self._flowed(owner, "commit", self._commit_tool(owner, draft_id, idempotency_key, ask_first=ask_first,
                                                               accept_unverified=accept_unverified, wait=wait))

    def _commit_tool(self, owner: str, draft_id: str, idempotency_key: str | None = None, *, accept_unverified: bool = False,
                     ask_first: bool = False, wait: float | None = None, first_trip: str | None = None,
                     poke: bool = True) -> dict:
        self.bound(owner)
        try:
            draft = self.store.get("drafts", owner, draft_id)
        except ValueError:
            draft = {}  # not known here yet (a replay on a new head brings it): versions.commit says what is wrong
        if draft.get("restored_from") is not None and draft.get("status") == "committed":
            # propose(restore_version) saved it already; a host that still commits it gets that version again, not an error
            version = self.store.get("versions", owner, draft["version_id"])
            undo = self._saved_say(owner, draft, version, ask_first, replay=True)
            return dict(version, accepted=True, write=self.write_ref(owner, self.outbox.find(owner, "commit", version["idempotency_key"])),
                        **(dict(tell_user=undo) if undo else {}))
        prev_trip = self.current_trip(owner)
        idempotency_key = idempotency_key or commit_key(draft_id, accept_unverified)
        before_ev = {record["id"] for record in self.store.all("evidence", owner)}
        with self.store.transaction():
            prior = self.outbox.find(owner, "commit", idempotency_key)
            version = self.versions.commit(owner, draft_id, idempotency_key, accept_unverified=accept_unverified,
                                           ask_first=ask_first)
            if prior is None:
                if self.committer and version["plan"] is None and not self.current_trip(owner):
                    # Without a trip folder Git would acknowledge the write but store no ledger.
                    if not isinstance(first_trip, str) or not first_trip:
                        raise ValueError("Open a trip with turn(new_trip=...) before saving ledger records without a plan")
                    folder = layout.trip_folder(first_trip)
                    if (self.repository.root / folder).exists():
                        raise ValueError(f"Select the existing trip with turn(trip={first_trip!r}) before saving records")
                    self.committer.set_head(self.committer.head_record()["commit"], trip=first_trip)
                draft = self.store.get("drafts", owner, draft_id)
                context = self.store.get("contexts", owner, draft["ctx_id"])
                context.pop("second_part", None)  # the host's reading order, nothing a replay needs
                prior = self.outbox.add(owner, kind="commit", tool="commit", key=idempotency_key, draft_id=draft_id,
                                        version_id=version["id"], records=list(draft["changes"].get("items", []) and
                                                                               [item["id"] for item in draft["changes"]["items"]]),
                                        replay=dict(draft=draft, context=context, accept_unverified=accept_unverified,
                                                    version_id=version["id"],
                                                    **(dict(answered=version["answered"]) if version.get("answered") else {})),
                                        state="received" if self.committer else "effective")
                notices.settle(self.store, owner, prior) if self.committer is None else None
        if prev_trip is None:
            new_trip = self.current_trip(owner) or (version.get("plan") or {}).get("id")
            if new_trip is not None:
                self.query_router.bind_trip(owner, new_trip)
        self.record_evidence(owner, before_ev, key=f"bind-commit:{draft_id}")
        timeout = self.commit_wait if wait is None else wait
        if poke and self.committer is not None and prior["state"] == "received" and timeout <= 0:
            self.committer.poke()  # the background loop commits and pushes it after its batch window
        if poke and self.committer is not None and prior["state"] == "received" and timeout > 0:
            self.committer.wait(prior["id"], timeout)
            # Replayed on a newer head while we waited: the version as it now stands, with `redone` when it was redone (D-75).
            try:
                version = self.store.get("versions", owner, version["id"])
            except ValueError:
                pass
        # The user locks this commit changed, from the operations the ledger admitted and applied in it (D-49).
        draft = self.store.get("drafts", owner, draft_id)
        locks = draft.get("committed_lock_changes")
        # Saved with unverified facts the user did not answer about (the proactive mode): the answer the agent writes
        # next ends with how to undo it. The receipt is the last thing it reads before writing (2026-11-13: the same
        # sentence in propose's tell_user was not said in 2 runs of 2).
        undo = self._saved_say(owner, draft, version, ask_first)
        language = "en" if self._reply_language(owner) == "en" else "zh"
        page_info = None
        if not ledger_only(draft):
            # the plan is saved: the first time on this trip, ask whether it gets a public page, at the end of the answer
            question = self._share_question(owner, version.get("plan"), language)
            if question:
                gap = " " if language == "en" else ""
                undo = dict(undo or dict(how=SAY_HOW[language]), say=gap.join(filter(None, [(undo or {}).get("say"), question["say"]])),
                            share_page=question)
            trip_id = (version.get("plan") or {}).get("id") or self.current_trip(owner)
            page_info = self._page_info(owner, trip_id, language)
        ids = {item.get("id") for item in (draft.get("changes") or {}).get("items", [])}
        ineffective = self._settings_not_in_effect(owner, [item for item in self.store.all("items", owner) if item["id"] in ids],
                                                   self._reply_language(owner)) if ids else []
        noted = [entry for entry in draft.get("settings_noted") or [] if entry["id"] in ids]
        carried = self._carried(owner, draft, version) if draft.get("restored_from") is None else None
        return dict(**(dict(second_part=carried) if carried else {}), **version, accepted=True, write=self.write_ref(owner, prior),
                    **(dict(page=page_info) if page_info is not None else {}),
                    **(dict(lock_changes=locks) if locks else {}),
                    **(dict(tell_user=undo) if undo else {}), **(dict(settings_not_in_effect=ineffective) if ineffective else {}),
                    **(dict(settings_noted=noted) if noted else {}))

    def _carried(self, owner: str, draft: dict, version: dict) -> dict | None:
        """What the second message must carry after this commit: what this message's lookups and the places the version
        adds or changes have on record, and the questions only the user can answer that this draft raised."""
        context = self.store.get("contexts", owner, draft["ctx_id"])
        language = "en" if context.get("language") == "en" else "zh"
        before = self.store.get("versions", owner, version["base_version_id"])["plan"] if version["base_version_id"] else None
        found = self._findings(owner, context, version["plan"], places=second_part.changed_places(before, version["plan"]),
                               page_checks=draft.get("page_checks") or [])
        asks = ask_with_draft(self.store, owner, event_id=draft["source_event"], at=now(), language=language,
                              asked={entry["id"] for entry in context.get("asked") or []})
        return second_part.receipt(found, asks, (context.get("second_part") or {}).get("assumed") or [], language)

    def _saved_say(self, owner: str, draft: dict, version: dict, ask_first: bool, *, replay: bool = False) -> dict | None:
        """The sentence the answer ends with after this commit (tell_user.say), or None. An undo: the version it went back
        to, the older records still in force that the restored plan no longer meets, and the first time this user undoes a
        change in the proactive mode, the cautious mode offered once (`replay`: not again). Any other plan change saved in
        the proactive mode: the mode, the page being updated, and “撤回” to undo it. Nothing for a ledger-only commit, for
        the cautious mode (the user saw the change before it was saved) or an answered ask."""
        if ledger_only(draft) or version.get("answered"):
            return None
        proactive = not ask_first and not self.asks_first(owner)
        language = "en" if self._reply_language(owner) == "en" else "zh"
        page = "page" if self._page_publishing(owner) else "plain"
        restored = version.get("restored_from")
        if restored is not None:
            words = RESTORED_SAY[language]
            earlier = [entry for entry in self.store.all("versions", owner)
                       if entry.get("restored_from") is not None and entry["id"] != version["id"]]
            offer = proactive and not earlier and not replay and consider.save_mode(self.store, owner, at=now())["by"] != "user"
            taken = self._taken_back(owner, draft)
            gap = " " if language == "en" else ""
            say = words[page].format(restored=restored)
            if taken:
                # round 4, 2.1: the entries the undone turns recorded went with the undo; the answer names each one, so
                # the user can say which to keep instead of being asked before the undo.
                say += gap + words["taken"].format(what=words["join"].join(entry["text"].rstrip("。.；;，, ") for entry in taken))
                say += gap + words["keep"]
            back = self._put_back(owner, draft)
            if back:
                say += gap + words["back"].format(what=words["join"].join(entry["text"].rstrip("。.；;，, ") for entry in back))
            gone = self._bookings_gone(owner, draft, version)
            if gone:
                # the boundary the design names: a ticket bought in those turns is not the service's to cancel
                say += gap + words["tickets"].format(what=words["join"].join(gone))
            still = self._still_in_force(owner, version, restored)
            if still:
                # round 4 review: a decision point must not go silent. A record older than the undone turns stays in
                # force and can now disagree with the restored plan; the undo still goes through and asks nothing.
                say += gap + gap.join(words["still"].format(what=what) for what in still)
            say += gap + words["offer"] if offer else ""
            return dict(say=say, how=SAY_HOW[language], **({"taken_back": taken} if taken else {}),
                        **({"put_back": back} if back else {}), **({"offer": "cautious_mode"} if offer else {}))
        if not proactive:
            return None
        return dict(say=PROACTIVE_SAY[language][page], how=SAY_HOW[language], restore_version=version["base_version"])

    def _bookings_gone(self, owner: str, draft: dict, version: dict) -> list[str]:
        """The bought or booked arrangements the version this undo goes back to did not have: the record of them went
        with the undo, but the ticket itself is the user's to cancel or keep (round 4, 2.1)."""
        before = next((entry for entry in self.store.all("versions", owner) if entry["number"] == draft.get("base_version")), None)
        if before is None:
            return []
        now = {booking["id"] for booking in (version.get("plan") or {}).get("bookings", [])}
        return [f"{booking.get('what') or booking['id']}（{booking.get('date')}）" if self._reply_language(owner) != "en"
                else f"{booking.get('what') or booking['id']} ({booking.get('date')})"
                for booking in (before.get("plan") or {}).get("bookings", [])
                if booking["id"] not in now and booking.get("status") in ("bought", "booked")]

    def _still_in_force(self, owner: str, version: dict, restored: int) -> list[str]:
        """The records older than the undone turns that stay active while the restored plan no longer meets them (round 4
        review: an undo must not silence a decision point). A must decision is compared by its locks the way the lock check
        compares them; a must item by the times its own words state, against the plan's block of the same kind. Only what
        can be told for certain is named: the undo still goes through and nothing is asked."""
        from tripwright.definite import BLOCK_KINDS, objects_named
        from tripwright.ledger import lock_blocks, record_values
        from tripwright.locks import binding, lock_changes, stable_path

        plan = version.get("plan") or {}
        if not plan:
            return []
        undone = self._undone_events(owner, restored, besides=version.get("id"))

        def older(record: dict) -> bool:
            return record.get("status") == "active" and (record.get("source") or {}).get("event") not in undone

        blocks = lock_blocks(plan)
        found = []
        for decision in self.store.all("decisions", owner):
            if not decision.get("must") or not older(decision):
                continue
            for path, expected in (decision.get("locked_paths") or {}).items():
                if not binding(decision, path):
                    continue
                stable = stable_path(plan, path)
                if lock_changes(plan, stable, expected, (decision.get("placement") or {}).get(stable)):
                    found.append(f"{decision.get('question')}：{decision.get('choice')}")
                    break
        for item in self.store.all("items", owner):
            if not older(item) or item.get("strength") != "must":
                continue
            said = {value for field, value in record_values("items", item) if field == "time"}
            kinds = objects_named(" ".join(str(item.get(key) or "") for key in ("key", "text", "quote")))
            matching = [block for block in blocks.values() if BLOCK_KINDS.get(block.get("kind")) in kinds]
            if not said or not matching:  # its object or its time cannot be read from the plan: nothing to claim
                continue
            clocks = {str(block.get(edge) or "")[:5] for block in matching for edge in ("start", "end")}
            if not said & clocks:
                found.append(item.get("text") or item.get("key"))
        return found

    def _taken_back(self, owner: str, draft: dict, part: str = "withdraw") -> list[dict]:
        """What this commit withdrew (changes.withdraw), or put back in force (changes.reinstate), each with the words the
        answer names it by."""
        found = []
        for entry in (draft.get("changes") or {}).get(part) or []:
            for table in ("decisions", "items", "facts"):
                try:
                    record = self.store.get(table, owner, entry["id"])
                except ValueError:
                    continue
                text = f"{record['question']}：{record['choice']}" if table == "decisions" else record.get("text") or record["id"]
                found.append(dict(id=record["id"], text=text, reason=entry.get("reason")))
                break
        return found

    def _put_back(self, owner: str, draft: dict) -> list[dict]:
        return self._taken_back(owner, draft, "reinstate")

    def _page_info(self, owner: str, trip_id: str | None, language: str) -> dict:
        """Truthful trip web page address and access state for both commit receipts and state(view='sync')."""
        public_connected = self._page_connected()
        public_record = None
        if trip_id:
            try:
                rec = self.store.get("share", owner, trip_id)
                if rec.get("status") != "superseded":
                    public_record = rec
            except ValueError:
                public_record = None
        public_url = (
            public_record.get("url")
            if public_record and public_record.get("status") in ("published", "kept") and public_record.get("url")
            else None
        )
        remote_url = (
            self.repository.git.remote_url(self.repository.remote_name)
            if self.repository is not None
            else None
        )
        gh_base = github_web_base(remote_url)
        branch = self.repository.branch if self.repository is not None else "main"
        repo_page_url = (
            (f"{gh_base}/blob/{branch}/trips/{trip_id}/README.md" if trip_id else f"{gh_base}/tree/{branch}")
            if gh_base else None
        )
        repo_folder_url = (
            (f"{gh_base}/tree/{branch}/trips/{trip_id}" if trip_id else f"{gh_base}/tree/{branch}")
            if gh_base else None
        )
        if public_url:
            note = (
                "公开行程页已发布，拿到链接即可打开；仓库原页也可在 repo_page_url 查看。"
                if repo_page_url and language == "zh" else
                "公开行程页已发布，拿到链接即可打开。"
                if language == "zh" else
                "Public trip page is published and open to anyone with the link; the repository page is also at repo_page_url."
                if repo_page_url else
                "Public trip page is published and open to anyone with the link."
            )
            return dict(
                url=public_url,
                kind="public_page",
                requires_login=False,
                public_repo_connected=public_connected,
                public_url=public_url,
                **(dict(repo_page_url=repo_page_url, repo_folder_url=repo_folder_url) if repo_page_url else {}),
                **(dict(skipped_links=public_record["skipped_links"]) if public_record and public_record.get("skipped_links") else {}),
                note=note,
            )
        if repo_page_url:
            if language == "zh":
                pub_tail = (
                    "如需发给别人看的公开页，须先问用户并告知会公开，同意后再记 share_page=on。"
                    if public_connected else "当前未连接公开页仓库。"
                )
                note = f"行程页已写入 GitHub 仓库（私有仓需登录 GitHub 才能查看）。{pub_tail}"
            else:
                pub_tail = (
                    "For a public shareable page, ask the user first, note that it goes public, then record share_page=on."
                    if public_connected else "No public-page repository is connected."
                )
                note = f"Trip page is in the GitHub repository (if private, sign in to GitHub to view). {pub_tail}"
            return dict(
                url=repo_page_url,
                kind="github_repo",
                repo_page_url=repo_page_url,
                repo_folder_url=repo_folder_url,
                requires_login=True,
                public_repo_connected=public_connected,
                note=note,
            )
        if language == "zh":
            if public_connected:
                note = (
                    "没有网页地址，计划已存（当前行程仓为本地存储，无仓库网页链接）；已连接公开页仓库，如需公开页须先问用户并告知会公开，同意后再记 share_page=on，不用别的发页工具另做一页。"
                )
            else:
                note = (
                    "没有网页地址，计划已存（当前部署未连接 GitHub 仓库或公开页仓库）；请直接告诉用户计划已存、当前没有可打开的网页链接，不要另用别的发页工具生成页面。"
                )
        else:
            if public_connected:
                note = (
                    "No web page URL—the plan is saved (local trip storage). A public-page repository is connected; "
                    "ask the user first and note it goes public before recording share_page=on, and do not use another page tool."
                )
            else:
                note = (
                    "No web page URL—the plan is saved (no GitHub or public-page repository is connected). "
                    "Tell the user the plan is saved without a web link; do not create a separate page with another tool."
                )
        return dict(
            url=None,
            kind="none",
            requires_login=False,
            public_repo_connected=public_connected,
            note=note,
        )

    def _page_connected(self) -> bool:
        """A public repository is connected: a trip whose user said yes is rebuilt in the background after each new version."""
        if self.committer is None:
            return False
        from tripwright.site.publish import share_connection

        return share_connection(self.committer.publisher.data_dir) is not None

    def _share_choice(self, owner: str, trip: str | None) -> tuple[dict, dict | None]:
        """The trip's committed share.yaml (`{}` without one) and the user's newest answer in the ledger, or None."""
        from tripwright.site import publish

        committer = self.committer
        if committer is None:
            return {}, None
        try:
            settings = publish.choice(committer.repo, trip, committer.repo.canonical()) if trip else {}
        except (publish.PublishError, ValueError):
            settings = {"invalid": True}  # the publisher records why; a broken share.yaml is not asked about
        return settings, publish.answer(self.store, owner)

    def _page_publishing(self, owner: str) -> bool:
        """The current trip's page is rebuilt after each new version: connected, and the user said yes."""
        if not self._page_connected():
            return False
        settings, given = self._share_choice(owner, self.current_trip(owner))
        return bool((given["choice"] if given else settings).get("publish")) and not (given["choice"] if given else settings).get("off")

    def _share_question(self, owner: str, plan: dict | None, language: str) -> dict | None:
        """Once per trip, the question whether it gets a public page (SHARE_ASK); None when it is not to be asked: no
        public repository, no saved plan, an answer in share.yaml or the ledger, or asked already. Asking marks it."""
        from tripwright.site import publish

        if not plan or not plan.get("days") or self.committer is None or not self._page_connected():
            return None
        trip = plan.get("id")
        settings, given = self._share_choice(owner, trip)
        if settings.get("invalid") or publish.decided(settings) or given is not None:
            return None
        try:
            if self.store.get("share", owner, trip).get("asked"):
                return None
        except ValueError:
            pass
        words = SHARE_ASK["en" if language == "en" else "zh"]
        connection = publish.share_connection(self.committer.publisher.data_dir) or {}
        kept = settings.get("path")
        publish._record(self.store, owner, trip, asked=now())
        return dict(id="share_page",
                    say=words["kept"].format(url=publish._page_url(connection, kept)) if kept else words["new"],
                    default=words["kept_default" if kept else "default"], then=SHARE_THEN,
                    record=dict(items=[dict(kind=consider.SETTING, key=publish.SETTING, value="on, no or off", subject=["*"],
                                            strength="prefer", quote="<the user's words>", text="<one sentence>",
                                            source={"event": "this", "basis": "user_explicit"})]))

    def result(self, owner: str, job_id: str, *, cancel: bool = False, ack_events: list[str] | None = None,
               report: dict | None = None) -> dict:
        self.bound(owner)
        if second_part.is_second_part(job_id):
            return self._second_part(owner, job_id)
        # result keeps its contract's exact shape (CONTRACTS 1.4): no flow line here
        if cancel:
            return self.jobs.cancel(owner, job_id)
        response = self._job_result(owner, job_id, ack_events)
        return self._verifier_report(owner, response, report) if report is not None else response

    def hold_second_part(self, owner: str, response: dict) -> dict:
        """A turn's response as a host gets it: when the answer opens with a first message, what only the second one needs
        waits under `second_part.job_id` (second_part.py)."""
        if not isinstance(response, dict) or not response.get("second_part"):
            return response
        shown, kept = second_part.held(response)
        with self.store.transaction():
            context = self.store.get("contexts", owner, response["second_part"]["job_id"])
            if shown.get("versions"):  # going back to a version is the first message's business, and the kept flow explained it
                language = "en" if context.get("language") == "en" else "zh"
                full = (kept.get("flow") or {}).get("full") or ""  # said in full once, then short
                shown["versions_use"] = (UNDO_HOST if UNDO_HOST[language] in full else UNDO_SHORT)[language]
            self.store.put("contexts", owner, dict(context, second_part=kept))
        return shown

    def _findings(self, owner: str, context: dict, plan: dict | None, *, places: set[str] = frozenset(),
                  page_checks: list[dict] = ()) -> dict:
        since = self.store.get("events", owner, context["source_event"])["receipt"]["received_at"]
        return second_part.findings(self.store, owner, plan, since=since, at=now(), places=places, page_checks=page_checks,
                                    language="en" if context.get("language") == "en" else "zh")

    def _second_part(self, owner: str, job_id: str) -> dict:
        """result() of a turn's `second_part.job_id`: the work the turn kept back; once lookups are recorded, what they
        found, which part 2 must carry. The researcher reads it first, the main agent when it is woken; reading changes
        nothing, and it never goes stale: the user's message does not change."""
        context = self.store.get("contexts", owner, job_id)
        kept = context.get("second_part")
        if kept is None:
            raise ValueError(f"{job_id} holds no second part; pass the second_part.job_id a turn returned")
        language = "en" if context.get("language") == "en" else "zh"
        found = self._findings(owner, context, self.versions.current(owner)["plan"])
        carried = second_part.receipt(found, [], kept.get("assumed") or [], language)
        if not any(found.values()):
            work = {"next": kept.get("after_first_part"), "then": second_part.THEN[language],
                    **{key: value for key, value in kept.items() if key != "after_first_part"}}
        else:
            work = dict(next=second_part.REPORTED[language], second_part_title=kept.get("second_part_title"), **carried,
                        steps=kept.get("after_first_part"), offer=kept.get("offer"))
        return dict(job_id=job_id, status="second_part", result=work)

    def _verifier_report(self, owner: str, response: dict, report: dict) -> dict:
        """The verifier's own verdict, handed back with `result(job_id, report=...)` (analysis 5.14, 2026-11-13). Before,
        it reached only the main agent: reading the wide pack counted as checked, and a draft the verifier found
        incomplete was saved 2 times in 3 with nothing of its verdict on the version. Recorded on the draft only for a
        completed, fresh result; commit then follows it (versions.commit): a conflict is refused, an incomplete check
        waits for the user in the cautious mode and is saved with its unchecked lines in the proactive one. A conflict
        stays on its draft: a later report on the same draft does not replace it."""
        checked = verifier_report(report)
        if response.get("status") != "completed" or not response.get("result"):
            return dict(response, notice=response.get("notice") or f"Report not recorded: the result is {response.get('status')}")
        draft_id = response["result"]["draft_id"]
        language = self._reply_language(owner)
        with self.store.transaction():
            draft = self.store.get("drafts", owner, draft_id)
            earlier = draft.get("verifier_report") or {}
            if earlier.get("verdict") == "conflict" and checked["verdict"] != "conflict":
                # a conflict stays on this draft (fix3-judge V1b, 2026-11-13: a second report saying passed let the same
                # draft be saved): to save, change the draft and propose again, which gets its own check
                kept = {key: earlier[key] for key in ("verdict", "unchecked", "conflicts")}
                return dict(response, result=dict(response["result"], report=dict(
                    kept, recorded=False, next=REPORT_NEXT["en" if language == "en" else "zh"]["conflict"])),
                    notice="Report not recorded: this draft already has the verifier's conflict, which stays; change the draft and propose again")
            self.store.put("drafts", owner, dict(draft, verifier_report=dict(checked, at=now(), job_id=response["job_id"])))
        self.flow.verified(owner)
        cautious = self.asks_first(owner)
        say = REPORT_NEXT["en" if language == "en" else "zh"][
            checked["verdict"] if checked["verdict"] != "incomplete" or not checked["unchecked"] else ("ask" if cautious else "tell")]
        return dict(response, result=dict(response["result"], report=dict(checked, recorded=True, next=say)))

    def _job_result(self, owner: str, job_id: str, ack_events: list[str] | None) -> dict:
        return self.jobs.result(owner, job_id, ack_events=ack_events, body=lambda job, message: self._verdict(owner, job, message))

    def _verdict(self, owner: str, job: dict, message: dict) -> dict:
        """CONTRACTS 1.4: passed only without conflicts, unverified critical facts and unaddressed dispositions, and with
        every group of the wide pack complete; it says nothing about the answer the host writes."""
        if job["kind"] != "deep_check":
            return {}
        value = message["value"]
        checks = value.get("checks", {})
        usages = checks.get("usages", [])
        draft = self.store.get("drafts", owner, value["draft_id"])
        groups = ((draft.get("verify") or {}).get("meta") or {}).get("required", {}).values()
        if checks.get("conflicts"):
            verdict = "conflict"
        elif any(check.get("critical") for check in checks.get("unverified", [])) or any(
                usage.get("status") in ("unaddressed", "invalid") for usage in usages) or any(group["status"] != "complete" for group in groups):
            verdict = "incomplete"
        else:
            verdict = "passed"
        return dict(draft_id=value["draft_id"], verdict=verdict, usages=usages,
                    conflicts=[check["id"] for check in checks.get("conflicts", [])],
                    unverified=[check["id"] for check in checks.get("unverified", [])])

    def state(self, owner: str, view: str = "current", date: str | None = None, draft_id: str | None = None,
              role: str | None = None) -> dict:
        """Every view carries `now` (A2): what is current is read against the moment of the read."""
        self.bound(owner)
        if view == "role":
            # A role's steps for a host without the skill files (G1, 2026-11-13): the same text the skill ships.
            if not role:
                raise ValueError("view='role' needs role, one of: " + ", ".join(agents.ROLES))
            return self._flowed(owner, "state_role", dict(agents.role_steps(role), now=self.clock(owner)))
        return self._flowed(owner, "state_pack" if view == "pack" else "state",
                            dict(self._state(owner, view, date, draft_id), now=self.clock(owner)))

    def _state(self, owner: str, view: str, date: str | None, draft_id: str | None) -> dict:
        current = self.versions.current(owner)
        if view in ("current", "plan"):
            if self.many_trips():
                return dict(current, trips=self._trips(owner))
            return current
        if view == "trips":
            return dict(current=self.current_trip(owner), trips=self._trips(owner))
        if view == "blank":
            return dict(plan=blank_plan(), shapes=plan_shapes(),
                        note="Put unbooked fares or day notes in days[].notes (plans may be []); timed blocks go in days[].plans[].tracks[].blocks[].")
        if view == "day":
            # The text view remains; json is the same day object that propose(days=[...]) accepts.
            plan = current.get("plan")
            if not plan:
                raise ValueError("No committed trip")
            day = next((entry for entry in plan.get("days", []) if str(entry["date"]) == (date or "")), None)
            if day is None:
                start_str, end_str = str(plan.get("start") or ""), str(plan.get("end") or "")
                existing = [str(entry["date"]) for entry in plan.get("days", [])]
                in_range = False
                if date and start_str and end_str:
                    try:
                        in_range = Date.fromisoformat(start_str) <= Date.fromisoformat(date) <= Date.fromisoformat(end_str)
                    except ValueError:
                        in_range = False
                if in_range:
                    areas = list(plan.get("areas") or [])
                    template = dict(date=date, title="", area=areas[0] if areas else "", plans=[], notes="")
                    return dict(
                        version=current["number"],
                        needs_replan=current.get("needs_replan", False),
                        warnings=current.get("warnings", []),
                        exists=False,
                        text=(
                            f"{date} is within this trip ({start_str}..{end_str}) but has no day entry yet "
                            f"(existing days: {', '.join(existing) or 'none'}). "
                            f"To create it, fill in `template` (title and area from {areas}) and call propose(days=[day])."
                        ),
                        json=None,
                        template=template,
                        areas=areas,
                        shape=plan_shapes()["plan.days.*"],
                    )
                raise ValueError(
                    f"Unknown trip date: {date!r} is outside this trip's dates ({start_str}..{end_str}); "
                    f"existing days: {', '.join(existing) or 'none'}"
                )
            text = repo_files.day_text(self, owner, date or "")
            return dict(version=current["number"], needs_replan=current.get("needs_replan", False),
                        warnings=current.get("warnings", []), text=text, json=day)
        if view == "ledger":
            return dict(self.ledger.current(owner),
                        possible_contradictions=self.ledger.possible_contradictions(owner))
        if view == "profile":
            return dict(profile=self.ledger.profile(owner), preferences=[item for item in self.ledger.current(owner)["items"] if item["kind"] == "preference"],
                        memory=memory.memory_data(self.store, owner, trip=self.current_trip(owner), at=now()))
        if view == "memory":
            return dict(memory.memory_data(self.store, owner, trip=self.current_trip(owner), at=now()), **self._memory_all(owner))
        if view == "pack":
            if not draft_id:
                raise ValueError("view='pack' needs draft_id")
            draft = self.store.get("drafts", owner, draft_id)
            verify = draft.get("verify") or {}
            return dict(draft_id=draft_id, job_id=draft.get("job_id"), markdown=verify.get("markdown"), meta=verify.get("meta"),
                        candidate=draft["plan"], checks=draft["checks"], changes=draft["changes"],
                        **(dict(page_checks=draft["page_checks"]) if draft.get("page_checks") else {}),
                        stale=self.versions.fresh(owner, draft.get("snapshot")))
        if view == "sync":
            sync = self.committer.status() if self.committer else dict(canonical=None, unsynced=0, note="single-database mode")
            # site/publish.py records every attempt: where each trip's public page is, or why it is not there
            pages = [{key: item[key] for key in ("trip", "status", "url", "plan_version", "blocked", "error", "skipped_links") if item.get(key) is not None}
                     for item in self.store.all("share", owner) if item.get("status") != "superseded"]
            language = "en" if self._reply_language(owner) == "en" else "zh"
            trip_id = self.current_trip(owner) or ((current.get("plan") or {}).get("id") if isinstance(current, dict) else None)
            page_info = self._page_info(owner, trip_id, language)
            return dict(sync, page=page_info, **(dict(public_pages=pages) if pages else {}))
        if view == "decisions":
            return self.ledger.explain(owner)
        if view == "graph":
            return self.ledger.graph(owner)
        if view == "history":
            # D-53: what each version changed, field by field, who changed it, on what basis and why.
            return dict(versions=[dict(version=version["number"], committed_at=version["committed_at"], source_event=version.get("source_event"),
                                       origin=version.get("origin"), changelog=version.get("changelog"),
                                       **({"restored_from": version["restored_from"]} if version.get("restored_from") is not None else {}))
                                  for version in sorted(self.store.all("versions", owner), key=lambda version: version["number"])])
        if view == "export":
            return {"format": "tripwright-state-v1", "version": current, "ledger": self.ledger.current(owner),
                    "records": {table: self.store.all(table, owner) for table in ("events", "items", "facts", "decisions", "pending_checks", "journal")},
                    "notice": "For a round-trip directory export including jobs and history, use the local export CLI."}
        raise ValueError("Unknown state view")

    def _memory_all(self, owner: str) -> dict:
        """Everything turn's consider can list, for the whole trip and everyone (M1): `consider` and `sources`."""
        at = now()
        plan = self.versions.current(owner)["plan"]
        language = self._reply_language(owner)
        listed = consider.build(self.store, owner, pack=None, plan=plan, scenario="plan", at=at, language=language, limit=None)
        return dict(consider=listed["entries"], sources=consider.sources(self.store, owner, plan, at=at, language=language))

    def explain(self, owner: str, record_id: str | None = None, version: int | None = None) -> dict:
        return self._flowed(owner, "explain", self._explain_tool(owner, record_id, version))

    def _explain_tool(self, owner: str, record_id: str | None = None, version: int | None = None) -> dict:
        self.bound(owner)
        explanation = self.ledger.explain(owner, record_id)
        versions = self.store.all("versions", owner)
        if version is not None:
            versions = [candidate for candidate in versions if candidate["number"] == version]
            if not versions:
                raise ValueError("Unknown version")

        def constraints(candidate):
            # Contexts are runtime state: a version rebuilt from the repository or adopted from a hand edit has none.
            try:
                return self.store.get("contexts", owner, candidate["ctx_id"])["bundle"] if candidate.get("ctx_id") else None
            except ValueError:
                return None

        card = self._record_card(owner, record_id) if record_id else None
        if card is None:
            explanation["version_usage"] = [dict(version=candidate["number"], ctx_id=candidate.get("ctx_id"), usages=candidate.get("usages", []),
                                                  origin=candidate.get("origin"), constraints=constraints(candidate),
                                                  changelog=candidate.get("changelog"))
                                            for candidate in versions]
            return explanation
        # S5 (METHOD 2.9 second level): one record by its ID, also over MCP alone: the record itself and, unless a
        # version is asked for, only the latest version, with this record's usage, whether its pack carried it and the
        # change-log lines that name it.
        if version is None:
            versions = sorted(versions, key=lambda candidate: candidate["number"])[-1:]
        explanation["record"] = card
        explanation["version_usage"] = [dict(version=candidate["number"], ctx_id=candidate.get("ctx_id"), origin=candidate.get("origin"),
                                              usages=[usage for usage in candidate.get("usages", []) if usage.get("item_id") == record_id],
                                              carried=record_id in json.dumps(constraints(candidate) or {}),
                                              changelog=[line for line in candidate.get("changelog") or [] if record_id in json.dumps(line)])
                                        for candidate in versions]
        return explanation

    def _record_card(self, owner: str, record_id: str) -> dict | None:
        """One ledger record for explain (S5): its words, whose it is (consider's layer words), the message it comes from
        (packs.message: also an imported long-term entry's), its status, what replaced it and the record in effect now,
        its relations and the agent's entries that give way to it. None for an ID that is no ledger record."""
        for table, name in RECORD_TABLES:
            if self._has(table, owner, record_id):
                found = self.store.get(table, owner, record_id)
                break
        else:
            return None
        events = {event["id"]: event for event in self.store.all("events", owner) if "received" in event}
        basis = (found.get("source") or {}).get("basis")
        code = ("user" if found["decided_by"] == "user" else "agent") if name == "decision" else consider.basis_layer(basis) if basis else None
        items = self.store.all("items", owner) if name == "item" else []
        replaced_by = ([item["id"] for item in items if record_id in item.get("relations", {}).get("supersedes", [])] if name == "item" else
                       [found["superseded_by"]] if found.get("superseded_by") else [])
        current, seen = record_id, {record_id}
        while True:  # the end of the replacement chain: the record in effect now
            following = ([item["id"] for item in items if current in item.get("relations", {}).get("supersedes", [])] if name == "item" else
                         [self.store.get(table, owner, current).get("superseded_by")] if name == "decision" else [])
            following = [entry for entry in following if entry and entry not in seen]
            if not following:
                break
            current = following[-1]
            seen.add(current)
        text = (f"{found['question']} → {found['choice']}" if name == "decision" else found.get("text") or found.get("question"))
        card = dict(id=record_id, table=name, status=found["status"], text=text, quote=found.get("quote"), basis=basis,
                    layer=consider.words(self._reply_language(owner))["layer"][code] if code else None, said=packs.message(found, events),
                    subject=found.get("subject"), scope=packs.bare_scope(found.get("scope")), superseded_by=replaced_by,
                    current=current, relations=found.get("relations") or {})
        card.update({key: found[key] for key in RECORD_FIELDS[name] if found.get(key) is not None})
        conflicted = [item["id"] for item in items if record_id in item.get("relations", {}).get(consider.CONFLICTS_USER, [])]
        if conflicted:
            card["conflicted_by"] = conflicted
        return card
