"""One sentence on the website becomes a change the traveler sees first, keeps or drops, and can take back.

``draft`` asks the model (``change_model``) and has the engine judge the result inside a preview that is rolled back, so a
draft leaves nothing in the trip: no message, no request, no version. ``adopt`` gives the engine the same sentence and the
same days again and commits them in one transaction, on the version the draft was made from. ``undo`` is the engine's own
return to that version. The engine keeps every rule; an AI app sees the result as any other version.
"""
from __future__ import annotations

import asyncio
import logging
import secrets
import threading
import time
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any
from zoneinfo import ZoneInfo

from starlette.concurrency import run_in_threadpool

from tripwright.evidence import verify_noise_reason
from tripwright.genui.bridge import handle_commit, handle_propose, handle_turn
from tripwright.platform import change_model, day_slots
from tripwright.platform.adopted_replies import adopted_requests
from tripwright.platform.allowance import CHANGE, Allowance
from tripwright.platform.change_model import Answer, RefusedEdit, UnusableAnswer
from tripwright.platform.model_router import AnswerLost, BudgetExceededError, HaikuInputLimitError, ModelRouter, ProviderError
from tripwright.platform.trip_workspace import CloudTripWorkspace, WorkspaceError, acceptable, all_or_nothing, word
from tripwright.platform.typed_requests import as_items, receive
from tripwright.repo import snapshot
from tripwright.version_brief import change_sentence
from tripwright.storage import Erased

log = logging.getLogger("tripwright.trip_changes")
SENTENCE_LIMIT = 600
ROUNDS = 5  # answers per sentence: lookups, and what the engine refused, each take one
LOOKUPS = 3
PATIENCE_S = 85.0  # the proxy in front of the site gives up at 100
ANSWER_S = 40.0  # for one answer: the slowest of 42 test sentences took 23, and now and then Gemini never answers
MAX_OUTPUT_TOKENS = 8_000
# For each vendor the cheapest model and effort that pass docs/WEBSITE_CHANGES.md's test sentences: Claude Haiku 5.5, Gemini 3.8 Flash.
ASKED = {"anthropic": ("fast", "medium"), "vertex": ("reasoning", "low")}
KEPT_FOR_S = 23 * 3600  # /privacy says a day; old ones are cleared once an hour
# These open a version's idempotency key, before what made it and the version it was made from: one sentence, and a whole trip
# planned by the site (planner). Both can be taken back on the page.
KEY, PLANNED = "website-change", "website-plan"


@dataclass
class Draft:
    """An answer waiting for the traveler. Kept in memory: after a restart the sentence has to be said again."""

    id: str
    ledger: str
    sentence: str
    base: int
    seen: dict[str, Any]  # the engine's snapshot of the plan and the requests the model read
    view: dict[str, Any]
    days: list[dict[str, Any]] | None = None
    new_requests: list[str] = field(default_factory=list)
    also_recorded: list[str] = field(default_factory=list)  # what the engine itself takes from the sentence as said for good
    usages: list[dict[str, Any]] = field(default_factory=list)
    say: str = ""
    lang: str = "zh"
    made_at: float = field(default_factory=time.monotonic)


class Refused(Exception):
    """The engine or the edit rules do not take this change. ``for_model`` says why in the engine's words."""

    def __init__(self, for_model: str | list[str], reasons: list[dict[str, Any]]) -> None:
        super().__init__(for_model if isinstance(for_model, str) else " | ".join(for_model))
        self.for_model, self.reasons = for_model, reasons


class TripChanges:
    def __init__(self, workspace: CloudTripWorkspace, router: ModelRouter, allowance: Allowance | None = None) -> None:
        """Without ``allowance`` the number of changes a person may accept has no limit."""
        self.workspace, self.router, self.vendor, self.allowance = workspace, router, router.vendor, allowance
        self.service, self.store = workspace.service, workspace.store
        self._drafts: dict[str, Draft] = {}  # by ledger: a trip has one open draft, the latest
        self._guard = threading.Lock()

    # --- what the pages and the API call -----------------------------------------------------------------------------

    def waiting(self, user_id: str, trip_id: str) -> dict[str, Any] | None:
        draft = self._open(self.workspace.require_trip(user_id, trip_id).ledger_key)
        return draft.view if draft else None

    def undoable(self, user_id: str, trip_id: str) -> int | None:
        """The version an undo returns to, while the current version is one accepted here."""
        return self._made_from(self.service.versions.current(self.workspace.require_trip(user_id, trip_id).ledger_key))

    def list_versions(self, user_id: str, trip_id: str, *, lang: str = "zh") -> list[dict[str, Any]]:
        """Every saved version, newest first, with the current one marked. Nothing is deleted when switching."""
        ledger = self.workspace.require_trip(user_id, trip_id).ledger_key
        ascending = sorted(self.store.all("versions", ledger), key=lambda version: int(version.get("number") or 0))
        current = int(self.service.versions.current(ledger).get("number") or 0)
        out, previous = [], None
        for version in ascending:
            plan = version.get("plan") or {}
            number = int(version.get("number") or 0)
            out.append({
                "number": number,
                "id": version.get("id"),
                "committed_at": version.get("committed_at"),
                "restored_from": version.get("restored_from"),
                "current": number == current,
                "title": plan.get("title") or "",
                "days_count": len(plan.get("days") or []),
                "summary": change_sentence(previous, plan if version.get("plan") else None, lang),
            })
            previous = plan if version.get("plan") else previous
        return list(reversed(out))

    def switch_version(self, user_id: str, trip_id: str, version: int, *, lang: str = "zh") -> dict[str, Any]:
        """Switch to any saved version (older or newer). The chosen plan is saved as a new head version; every version stays."""
        ledger = self.workspace.require_trip(user_id, trip_id).ledger_key
        if isinstance(version, bool) or not isinstance(version, int):
            raise WorkspaceError("version must be a number", code="invalid_version", status_code=400)
        with self.workspace.writing, all_or_nothing(self.store):
            versions = {int(one.get("number") or 0): one for one in self.store.all("versions", ledger)}
            target = versions.get(version)
            if target is None or not target.get("plan"):
                raise WorkspaceError("No such saved version", code="version_not_found", status_code=404)
            current = self.service.versions.current(ledger)
            if int(current.get("number") or 0) == version:
                return self.workspace.get_trip_detail(user_id, trip_id)
            said = word("switch", lang, n=version)
            turn = handle_turn(self.service, ledger, said)
            closed = self.workspace.checks_closed(ledger, [one for one in versions.values() if int(one.get("number") or 0) > version], said)
            handle_propose(self.service, ledger, ctx_id=turn["ctx_id"], restore_version=version,
                           **({"changes": {"resolve_pending": closed}} if closed else {}))
        return self.workspace.get_trip_detail(user_id, trip_id)

    async def draft(self, user_id: str, trip_id: str, sentence: str, *, lang: str = "zh") -> dict[str, Any]:
        sentence = " ".join((sentence or "").split())
        if not sentence or len(sentence) > SENTENCE_LIMIT:
            raise WorkspaceError(f"Write one sentence of at most {SENTENCE_LIMIT} characters", code="invalid_sentence", status_code=400)
        acceptable([sentence])
        if change_model.is_private(sentence):  # fine in the trip, but this would leave for the model
            raise WorkspaceError("A password, a door code or a booking number is not sent to the model", code="kept_from_model", status_code=422)
        if self.allowance is not None:  # said before the model is paid for a change that could not be accepted
            await run_in_threadpool(self.allowance.check, user_id, CHANGE)
        ledger, plan, requests, seen = await run_in_threadpool(self._read, user_id, trip_id)
        asked = self._open(ledger)
        earlier = {"sentence": asked.sentence, "question": asked.say} if asked and asked.view["outcome"] == "question" else None
        message = change_model.first_message(sentence, change_model.trip_for_model(plan, requests), earlier)
        try:
            with self.router.ledger.one_ask(user_id):
                async with asyncio.timeout(PATIENCE_S):
                    draft = await self._ask(user_id, ledger, plan, requests, seen, sentence, message, lang)
        except BudgetExceededError as error:
            code = {"user_daily_asks": "ask_limit", "user_rate": "too_fast", "account_daily_cost": "your_day_spent"}.get(error.kind, "budget_spent")
            raise WorkspaceError(f"No model use left: {error.kind}", code=code, status_code=429) from error
        except HaikuInputLimitError as error:
            raise WorkspaceError("The trip is too long for the model of this site", code="too_long", status_code=422) from error
        except Erased as error:
            raise WorkspaceError("Trip not found", code="trip_not_found", status_code=404) from error
        except (ProviderError, UnusableAnswer, TimeoutError) as error:
            log.warning("no answer for a sentence: %s %s", type(error).__name__, getattr(error, "status_code", None) or "")  # the message may quote the trip
            raise WorkspaceError("The model gave no usable answer; the trip is unchanged", code="model_unavailable", status_code=503) from error
        with self._guard:
            self.workspace.require_trip(user_id, trip_id)  # it may have been deleted while the model was answering
            self._drafts[ledger] = draft
        return draft.view

    def expire(self) -> None:
        with self._guard:
            self._drafts = {key: kept for key, kept in self._drafts.items() if time.monotonic() - kept.made_at < KEPT_FOR_S}

    def drop(self, ledger: str) -> None:
        """The trip was deleted."""
        with self._guard:
            self._drafts.pop(ledger, None)

    def adopt(self, user_id: str, trip_id: str, draft_id: str) -> dict[str, Any]:
        ledger = self.workspace.require_trip(user_id, trip_id).ledger_key
        try:
            with self.workspace.writing, all_or_nothing(self.store):
                made = f"{KEY}:{draft_id}:"  # pressing the button twice saves once
                if not any(str(version.get("idempotency_key") or "").startswith(made) for version in self.store.all("versions", ledger)):
                    draft = self._named(ledger, draft_id)
                    if draft.view["outcome"] != "change":
                        raise WorkspaceError("There is nothing to accept in this answer", code="nothing_to_adopt", status_code=409)
                    self._save(draft)
                    if self.allowance is not None:
                        self.allowance.take(user_id, CHANGE, draft_id)
        finally:
            self._forget(ledger, draft_id)  # saved, or no longer possible: the sentence has to be said on the trip as it is
        self.workspace.index.set_active(user_id, trip_id)
        return self.workspace.get_trip_detail(user_id, trip_id)

    def discard(self, user_id: str, trip_id: str, draft_id: str) -> dict[str, Any]:
        self._forget(self.workspace.require_trip(user_id, trip_id).ledger_key, draft_id)
        return self.workspace.get_trip_detail(user_id, trip_id)

    def undo(self, user_id: str, trip_id: str, version: int, *, lang: str = "zh") -> dict[str, Any]:
        """Take back the accepted change that made ``version``; refused once something was saved after it."""
        ledger = self.workspace.require_trip(user_id, trip_id).ledger_key
        with self.workspace.writing, all_or_nothing(self.store):
            current = self.service.versions.current(ledger)
            base = self._made_from(current)
            if base is None or current["number"] != version:
                raise WorkspaceError("The trip was changed after that; nothing was taken back", code="trip_moved", status_code=409)
            said = word("undo", lang, n=base)
            turn = handle_turn(self.service, ledger, said)
            # The engine takes the requests and facts of these versions back itself, but not what they left to check.
            closed = self.workspace.checks_closed(ledger, [one for one in self.store.all("versions", ledger) if one["number"] > base], said)
            handle_propose(self.service, ledger, ctx_id=turn["ctx_id"], restore_version=base, **({"changes": {"resolve_pending": closed}} if closed else {}))
        return self.workspace.get_trip_detail(user_id, trip_id)

    # --- asking ------------------------------------------------------------------------------------------------------

    def _read(self, user_id: str, trip_id: str) -> tuple[str, dict[str, Any], list[dict[str, Any]], dict[str, Any]]:
        ledger = self.workspace.require_trip(user_id, trip_id).ledger_key
        with self.store.transaction():
            plan = self.service.versions.current(ledger).get("plan")
            if not plan or not plan.get("days"):
                raise WorkspaceError("Trip has no committed plan yet", code="empty_plan", status_code=400)
            replies = adopted_requests(self.service, ledger)
            requests = [{**item, "suggested": (item.get("source") or {}).get("event") in replies}
                        for item in self.workspace.requests_in_force(ledger)]
            return ledger, plan, requests, snapshot.take(self.store, ledger)

    async def _ask(self, user_id: str, ledger: str, plan: dict[str, Any], requests: list[dict[str, Any]], seen: dict[str, Any],
                   sentence: str, message: dict[str, Any], lang: str) -> Draft:
        deadline = time.monotonic() + PATIENCE_S - 2  # the request ends first, so what it may cost stays counted
        tier, effort = ASKED[self.vendor]
        messages, looked_up, unusable, lost, refused = [message], 0, 0, False, None
        for _ in range(ROUNDS):
            try:
                response = await self.router.complete(
                    tier, messages, system_prefix=change_model.SYSTEM, tools=change_model.TOOLS,
                    output_schema=change_model.ANSWER_SCHEMA, effort=effort, max_output_tokens=MAX_OUTPUT_TOKENS, user_id=user_id,
                    timeout_s=max(1.0, min(ANSWER_S, deadline - time.monotonic())))
            except AnswerLost:
                if lost:
                    raise
                lost = True
                continue
            if response.stop_reason == "tool_use":
                results = []
                for call in (block for block in response.content if block.get("type") == "tool_use"):
                    looked_up += 1
                    found = await self._look_up(ledger, plan, call) if looked_up <= LOOKUPS else {"error": "No lookups left; answer now"}
                    results.append({"type": "tool_result", "tool_use_id": call["id"], "content": change_model.message(found)[:4000]})
                messages = [*messages, {"role": "assistant", "content": response.content}, {"role": "user", "content": results}]
                continue
            try:
                if response.stop_reason not in ("end_turn", None):
                    raise UnusableAnswer(f"The model stopped with {response.stop_reason}")
                answer = change_model.read_answer(response.text)
            except UnusableAnswer:
                unusable += 1
                if unusable > 1 or response.stop_reason == "refusal":
                    raise
                continue
            draft = Draft(id=secrets.token_urlsafe(9), ledger=ledger, sentence=sentence, base=seen["plan_version"], seen=seen,
                          view={}, say=answer.say, lang=lang)
            if answer.outcome != "change":
                draft.view = _view(draft, answer, plan, None, requests, {})
                return draft
            try:
                return await run_in_threadpool(self._judged, draft, answer, plan, requests)
            except Refused as error:
                refused = error
            messages = [*messages, {"role": "assistant", "content": response.content}, {"role": "user", "content": change_model.message({
                "refused_by_the_trip_service": refused.for_model,
                "do": "Send a complete new answer: a change without this problem, or no_change that names what stands in the way.",
            })}]
        if refused is None:
            raise UnusableAnswer("The model did not come to an answer")
        draft.view = {**_view(draft, Answer(outcome="no_change", say=answer.say), plan, None, requests, {}), "outcome": "refused",
                      "say": "", "refused": refused.reasons}
        return draft

    async def _look_up(self, ledger: str, plan: dict[str, Any], call: dict[str, Any]) -> dict[str, Any]:
        asked = call.get("input") or {}
        try:
            if call["name"] == "weather":
                return await self.service.query(ledger, "weather", {"place": asked["place"], "date": asked["date"]})
            leaves = datetime.fromisoformat(f"{asked['date']}T{asked['time']}").replace(tzinfo=ZoneInfo(plan["timezone"]))
            return await self.service.query(ledger, "transit", {
                "origin": asked["origin"], "destination": asked["destination"], "when": leaves.isoformat(), "limit": 3})
        except (ValueError, KeyError, TypeError, OSError) as error:
            return {"error": f"Not found: {error}"[:500]}

    # --- the engine --------------------------------------------------------------------------------------------------

    def _judged(self, draft: Draft, answer: Answer, plan: dict[str, Any], requests: list[dict[str, Any]]) -> Draft:
        """The draft as the engine would save it, or ``Refused``. Everything written on the way is rolled back."""
        try:
            days, names = change_model.edited_days(plan, answer, plan_name=word("plan", draft.lang))
        except RefusedEdit as error:
            raise Refused(str(error), [{"code": error.code, "about": error.about}]) from None
        try:
            acceptable([text for edit in answer.edits for text in (edit.text, edit.note) if text])
        except WorkspaceError as error:
            raise Refused(str(error), [{"code": "private", "about": ""}]) from None
        uses = _uses(answer, requests, draft.sentence)
        status = {"kept": "used", "given_up": "traded_off", "exception": "not_applicable"}
        draft.days = days or None
        draft.new_requests = [want for want in answer.new_requests if want.strip() and want in draft.sentence]
        draft.usages = [{"item_id": use.id, "status": status[use.status], "block_ids": [names.get(stop, stop) for stop in use.stops],
                         "reason": " ".join(filter(None, [use.reason or answer.say, f"“{use.quote}”" if use.status == "exception" and use.quote else ""]))}
                        for use in uses.values()] if days else []
        if not (draft.days or draft.new_requests):
            raise Refused("The answer changes nothing: new_requests must be copied from the sentence", [{"code": "other", "about": ""}])
        with self.workspace.writing, self.store.preview():
            proposal = self._propose(draft, plan, requests)
            usages = self.store.get("drafts", draft.ledger, proposal["draft_id"]).get("usages") or []
        checked = {usage["item_id"] for usage in usages if usage.get("verification") == "server_checked"}
        draft.view = _view(draft, answer, plan, days, requests, names, checked=checked)
        draft.view["unchecked"] += _unproved(proposal, _with_days(plan, days), draft.lang)
        return draft

    def _propose(self, draft: Draft, plan: dict[str, Any], requests: list[dict[str, Any]]) -> dict[str, Any]:
        turn, items = receive(self.service, draft.ledger, draft.sentence, as_items(draft.new_requests), f"{KEY}:{draft.id}")
        changes: dict[str, Any] = {"why": draft.say, **({"items": items} if items else {})}
        draft.also_recorded = [entry["quote"] for entry in (turn.get("recorded") or {}).get("standing") or []]
        try:
            proposal = handle_propose(self.service, draft.ledger, ctx_id=turn["ctx_id"], base_version=draft.base, days=draft.days,
                                      changes=changes, usages=draft.usages or None)
        except ValueError as error:
            raise Refused(str(error), [{"code": "other", "about": ""}]) from None
        if not proposal.get("draft_id") or proposal.get("refusals") or proposal.get("status") == "rejected":
            raise why_refused(proposal, plan, draft.days or [], requests)
        return proposal

    def _save(self, draft: Draft) -> None:
        if snapshot.changed(draft.seen, snapshot.take(self.store, draft.ledger)):
            raise WorkspaceError("The trip was changed after this draft was made; nothing was saved", code="trip_moved", status_code=409)
        plan = self.service.versions.current(draft.ledger)["plan"]
        try:
            proposal = self._propose(draft, plan, self.workspace.requests_in_force(draft.ledger))
            handle_commit(self.service, draft.ledger, proposal["draft_id"], f"{KEY}:{draft.id}:{draft.base}", accept_unverified=True)
        except Refused as error:
            raise WorkspaceError(f"This does not fit what is settled in the trip, so nothing was changed. {error}", code="refused",
                                 status_code=422) from error

    @staticmethod
    def _made_from(version: dict[str, Any]) -> int | None:
        made, _, rest = str(version.get("idempotency_key") or "").partition(":")
        return int(rest.rpartition(":")[2]) if made in (KEY, PLANNED) else None

    # --- drafts ------------------------------------------------------------------------------------------------------

    def _open(self, ledger: str) -> Draft | None:
        draft = self._drafts.get(ledger)
        return draft if draft and time.monotonic() - draft.made_at < KEPT_FOR_S else None

    def _named(self, ledger: str, draft_id: str) -> Draft:
        draft = self._open(ledger)
        if draft is None or draft.id != draft_id:
            raise WorkspaceError("This draft is no longer here; say it again", code="draft_gone", status_code=409)
        return draft

    def _forget(self, ledger: str, draft_id: str) -> None:
        with self._guard:
            if (draft := self._drafts.get(ledger)) and draft.id == draft_id:
                del self._drafts[ledger]


# --- what the traveler sees ------------------------------------------------------------------------------------------


def _with_days(plan: dict[str, Any], days: list[dict[str, Any]]) -> dict[str, Any]:
    new = {day["date"]: day for day in days}
    return {**plan, "days": [new.get(day["date"], day) for day in plan["days"]]}


def _uses(answer: Answer, requests: list[dict[str, Any]], sentence: str) -> dict[str, change_model.RequestUse]:
    """What the model says about each request. A must gives way only to words of this sentence, never to the model's reading."""
    hard = {item["id"]: item["text"] for item in requests if item.get("strength") in ("must", "forbid")}
    known = {item["id"] for item in requests}
    uses = {use.id: use for use in answer.requests if use.id in known}
    broken = [use.id for use in uses.values() if use.id in hard and use.status != "kept"
              and (use.status == "given_up" or not (use.quote or "").strip() or use.quote.strip() not in sentence)]
    if broken:
        raise Refused([f"Request {item_id} ({change_model.outgoing(hard[item_id])}) must hold. An exception needs `quote`: the words of the sentence that say it does not apply this "
                        "time, copied exactly. Without such words answer no_change." for item_id in broken],
                       [{"code": "must", "about": hard[item_id]} for item_id in broken])
    return uses


def _in_the_way(plan: dict[str, Any], day: dict[str, Any], stop: str) -> dict[str, Any] | None:
    """What the engine's refusal of two stops at one time is about, as for a line added by hand: the one that was there, and
    when the other would fit. ``stop`` is the later of the two."""
    stored = {block["id"]: block for old in plan["days"] for track in (old.get("plans") or [{}])[0].get("tracks") or [] for block in track["blocks"]}
    for track in day["plans"][0]["tracks"]:
        order = [block["id"] for block in track["blocks"]]
        if stop not in order or order[0] == stop:
            continue
        later, earlier = track["blocks"][order.index(stop)], track["blocks"][order.index(stop) - 1]
        moved, there = (earlier, later) if later == stored.get(stop) else (later, earlier)
        others = {**day, "plans": [{"tracks": [{**each, "blocks": [block for block in each["blocks"] if block["id"] != moved["id"]]}
                                               for each in day["plans"][0]["tracks"]]}]}
        taken = day_slots.lines(plan, others, track["subject"])
        free = day_slots.either_side(day_slots.free_starts(taken), day_slots.minutes_of(moved["start"]))
        what = _stops([{**day, "plans": [{"tracks": [{"blocks": [there]}]}]}], {place["id"]: place.get("name") or "" for place in plan.get("places") or []})
        return {"code": "time_taken", "about": what[there["id"]]["what"], "when": "–".join(filter(None, [there["start"], there.get("end")])),
                "free": [day_slots.clock(start) for start in free]}
    return None


def why_refused(proposal: dict[str, Any], plan: dict[str, Any], days: list[dict[str, Any]], requests: list[dict[str, Any]]) -> Refused:
    """The engine's refusal, for the model in the engine's words and for the traveler as reasons."""
    texts = {item["id"]: item["text"] for item in requests}
    fixed = {anchor["id"]: anchor["text"] for day in days for anchor in day.get("anchors") or []}
    by_date = {day["date"]: day for day in days}
    reasons, words = [], [str(line) for line in proposal.get("refusals") or []]
    for check in (proposal.get("checks") or {}).get("conflicts") or []:
        kind, _, rest = check["id"].partition(":")
        item = texts.get(rest.split(":")[0])
        code = {"chain": "time_taken", "anchor": "too_tight", "paid-booking": "booked", "preserved-anchor": "booked",
                "locked": "decided"}.get(kind, "must" if item else "other")
        parts = rest.split(":")  # chain:<day>:<plan>:<person>:<stop>, anchor:<day>:<plan>:<anchor>:<person>
        clash = _in_the_way(plan, by_date[parts[0]], parts[-1]) if kind == "chain" and parts[0] in by_date else None
        about = item or (fixed.get(parts[-2], "") if kind == "anchor" and len(parts) > 2 else "")
        reasons.append(clash or {"code": code, "about": about})
        if clash:
            words.append(f"{clash['when']} is taken by {change_model.outgoing(clash['about'])!r}; free starts nearby: {', '.join(clash['free']) or 'none that day'}")
        words.append(f"{check['id']}: must not be broken: {change_model.outgoing(item)}" if item else f"{check['id']}: {check['text']}")
    if proposal.get("notice"):
        words.append(str(proposal["notice"]))
        reasons = reasons or [{"code": "decided", "about": ""}]
    unique = list({(reason["code"], reason["about"]): reason for reason in reasons}.values())
    return Refused([word[:1000] for word in words[:20]] or "refused", unique or [{"code": "other", "about": ""}])


def _stops(days: list[dict[str, Any]], places: dict[str, str]) -> dict[str, dict[str, Any]]:
    found = {}
    for day in days:
        for track in (day.get("plans") or [{}])[0].get("tracks") or []:
            for block in track.get("blocks") or []:
                named = [places.get(block.get("place") or ""), block.get("text")]
                named += [] if block.get("text") else [places.get(option) for option in block.get("options") or []]
                found[block["id"]] = {"date": day["date"], "start": block.get("start"), "end": block.get("end"),
                                      "what": " · ".join(dict.fromkeys(part for part in named if part)), "note": block.get("note") or ""}
    return found


def _unseen(days: list[dict[str, Any]], places: dict[str, str]) -> dict[str, list[str]]:
    return {block["id"]: list(change_model.unseen(block, places).values()) for day in days
            for track in (day.get("plans") or [{}])[0].get("tracks") or [] for block in track.get("blocks") or []}


def _concerns(item: dict[str, Any], days: set[str]) -> bool:
    scope = item.get("scope") or {}
    return any((scope.get("start") or day) <= day <= (scope.get("end") or day) for day in days)


def _view(draft: Draft, answer: Answer, plan: dict[str, Any], days: list[dict[str, Any]] | None, requests: list[dict[str, Any]],
          names: dict[str, str], *, checked: set[str] = frozenset()) -> dict[str, Any]:
    """The answer as the page and the API show it: every change with before and after, taken from the plans, not from the
    model's account of them."""
    places = {place["id"]: place.get("name") or "" for place in plan.get("places") or []}
    touched = {day["date"] for day in days or []}
    before = _stops([day for day in plan["days"] if day["date"] in touched], places)
    after = _stops(days or [], places)
    why = {names.get(edit.stop or "", edit.stop or ""): edit.why for edit in answer.edits}
    hidden = _unseen([day for day in plan["days"] if day["date"] in touched], places)
    all_hidden, now = [text for texts in hidden.values() for text in texts], [f"{stop['what']}\n{stop['note']}" for stop in after.values()]
    lines = []
    for stop in [*before, *(stop for stop in after if stop not in before)]:
        old, new = before.get(stop), after.get(stop)
        if old == new:
            continue
        rewritten = new and (not old or (old["what"], old["note"]) != (new["what"], new["note"]))
        lines.append({
            "change": "added" if not old else "removed" if not new else "changed", "before": old, "after": new, "why": why.get(stop, ""),
            # What the model was not shown: carried along by a change of words, or gone with its stop.
            "kept_private": [text for text in dict.fromkeys(all_hidden) if rewritten and text in f"{new['what']}\n{new['note']}"],
            "lost_private": [text for text in hidden.get(stop, []) if not new and not any(text in words for words in now)],
        })
    lines.sort(key=lambda line: ((line["after"] or line["before"])["date"], (line["after"] or line["before"])["start"] or ""))
    old_titles = {day["date"]: day.get("title") for day in plan["days"]}
    said = {use.id: use for use in answer.requests}
    # Every must is there to be looked at, whether the model named it or not.
    listed = [item for item in requests if item["id"] in said
              or days and item.get("strength") in ("must", "forbid") and _concerns(item, touched)]
    return {
        "id": draft.id, "sentence": draft.sentence, "outcome": answer.outcome, "say": answer.say, "base_version": draft.base,
        "changes": lines,
        "titles": [{"date": day["date"], "before": old_titles.get(day["date"]), "after": day["title"],
                    "kept_private": [old_titles[day["date"]]] if change_model.outgoing(old_titles.get(day["date"])) == change_model.HIDDEN else []}
                   for day in days or [] if day.get("title") != old_titles.get(day["date"])],
        "requests": [{"id": item["id"], "text": item["text"], "strength": item.get("strength"), "checked": item["id"] in checked,
                      **({"status": use.status, "reason": use.reason, "quote": use.quote if use.status == "exception" else None}
                         if (use := said.get(item["id"])) else {"status": "not_mentioned", "reason": "", "quote": None})} for item in listed],
        "new_requests": [*draft.new_requests, *draft.also_recorded], "unchecked": list(answer.unchecked) if answer.outcome == "change" else [], "refused": [],
    }


# The outside facts the engine asks proof of, as (Chinese, English).
_FACTS = {
    "opening_hours": ("{stop}：营业时间", "{stop}: opening hours"), "weather": ("{stop}：天气", "{stop}: weather"),
    "timetable": ("{stop}：时刻", "{stop}: timetable"), "ticket_applicability": ("{stop}：票在这个时间能不能用", "{stop}: whether the ticket is valid then"),
}


def _unproved(proposal: dict[str, Any], plan: dict[str, Any], lang: str) -> list[str]:
    """What the engine has no proof of in this change, named by the stop that relies on it."""
    told = proposal.get("tell_user") or proposal.get("ask_user") or {}
    stops = _stops(plan["days"], {place["id"]: place.get("name") or "" for place in plan.get("places") or []})
    lines = []
    for check in told.get("unverified") or []:
        parts = check["id"].split(":")  # evidence:<day>:<stop>:<fact>
        if len(parts) == 4 and parts[2] in stops and parts[3] in _FACTS and verify_noise_reason(plan, check) is None:
            lines.append(_FACTS[parts[3]][0 if lang == "zh" else 1].format(stop=stops[parts[2]]["what"]))
    return lines
