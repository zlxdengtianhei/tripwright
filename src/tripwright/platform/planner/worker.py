"""The work of planning, step by step, also after a restart.

``requests`` puts the traveler's wishes in order. ``places`` waits until the map knows where things are. ``draft`` makes the
plan. ``check`` has the program, the engine and a reader who did not make it look for what is wrong. ``fix`` sends that back,
twice at most, and ``save`` stores the plan. What each step brought is stored before the next one begins, so stopping the
server loses at most the question that was out.

A plan has a limit in questions, minutes and dollars. At the limit it is given up, and then it does not count as the free one.
"""
from __future__ import annotations

import asyncio
import logging
import secrets
import time
from collections.abc import Awaitable, Callable
from typing import Any, TypeVar

from pydantic import BaseModel
from starlette.concurrency import run_in_threadpool

from tripwright.platform import change_model
from tripwright.platform.model_router import AnswerLost, BudgetExceededError, ModelRouter, ProviderError, estimate_input_tokens
from tripwright.platform.planner import asking
from tripwright.platform.planner.asking import Needs, Plan, Problems, Unusable
from tripwright.platform.planner.places import PlaceFinder
from tripwright.platform.planner.planner import Stopped, TripPlanner, storable
from tripwright.platform.planner.store import Run
from tripwright.platform.trip_changes import Refused
from tripwright.platform.trip_workspace import WorkspaceError
from tripwright.storage import Erased

log = logging.getLogger("tripwright.planner")
AT_ONCE = 2  # trips
QUESTIONS, WORK_S, DOLLARS = 12, 300.0, 0.40
FIXES = 2
ANSWER_S = 60.0  # the slowest of the test plans took 45, and now and then Gemini never answers
MAX_OUTPUT_TOKENS, FEWEST_OUTPUT_TOKENS = 24_000, 6_000
LOST_OUTPUT_TOKENS = 8_000  # what an answer that never came is taken to have cost
GUIDES_S = 600.0  # a plan begins without the guides that are not read by then
PLACES_S, NEW_PLACES_S = 60.0, 30.0
LOOK_EVERY_S = 1.0
PAUSE_S = 10.0

Shape = TypeVar("Shape", bound=BaseModel)


class _GivenUp(Exception):
    def __init__(self, code: str) -> None:
        super().__init__(code)
        self.code = code


class PlanWorker:
    def __init__(self, planner: TripPlanner, models: ModelRouter, finder: PlaceFinder) -> None:
        self.planner, self.models, self.finder = planner, models, finder

    async def run(self, stopping: asyncio.Event) -> None:
        finding = asyncio.create_task(self.finder.run(stopping))
        tasks: dict[str, asyncio.Task[None]] = {}
        try:
            while not stopping.is_set():
                try:
                    under_way = await run_in_threadpool(self.planner.runs.open_runs)
                    for run_id in tasks.keys() - {run.id for run in under_way}:  # stopped by its traveler, or its trip was deleted
                        tasks[run_id].cancel()
                    tasks = {run_id: task for run_id, task in tasks.items() if not task.done()}
                    for run in under_way:
                        if len(tasks) < AT_ONCE and run.id not in tasks and await run_in_threadpool(self._is_ready, run):
                            tasks[run.id] = asyncio.create_task(self._guarded(run))
                except Exception as error:
                    log.error("planner: cannot see what is to be done: %s", type(error).__name__)
                try:
                    await asyncio.wait_for(stopping.wait(), LOOK_EVERY_S)
                except TimeoutError:
                    continue
        finally:
            for task in (finding, *tasks.values()):
                task.cancel()
            await asyncio.gather(finding, *tasks.values(), return_exceptions=True)

    def _is_ready(self, run: Run) -> bool:
        """The guides somebody has just uploaded are read first."""
        return run.state == "working" or time.time() - run.asked_at > GUIDES_S or not self.planner.guides.unread(run.ledger)

    def _reconcile(self, run: Run) -> Run:
        """A question that was out when the server stopped has no recorded answer: it counts at its highest price in this
        run and in the day's totals, and the time since it went out counts as work."""
        if not run.pending_work:
            return run
        record = self.planner.workspace.index.by_ledger(run.ledger)
        if record is None:
            raise Stopped
        elapsed = max(0.0, time.monotonic() - run.pending_at) if run.pending_at else 0.0
        self.models.ledger.reconcile(record.user_id, run.pending_work, run.pending_usd)
        updated = self.planner.runs.change(run, usd=run.usd + run.pending_usd, worked_s=run.worked_s + elapsed,
                                           pending_usd=0.0, pending_at=0.0, pending_work="")
        if updated is None:
            raise Stopped
        return updated

    async def _guarded(self, run: Run) -> None:
        try:
            run = await run_in_threadpool(self._reconcile, run)
        except Stopped:
            return
        work = _Work(self.planner, self.models, run)
        try:
            async with asyncio.timeout(max(0.0, WORK_S - run.worked_s)):
                await work.go()
            return
        except (Stopped, Erased):
            return
        except _GivenUp as given_up:
            code = given_up.code
        except TimeoutError:
            code = "took_too_long"
        except WorkspaceError as error:
            code = error.code
        except Exception as error:
            log.error("planner: %s", type(error).__name__, exc_info=True)
            code = "other"
        log.warning("planner: a plan was given up at %s after %d questions: %s", work.run.step, work.run.calls, code)
        await run_in_threadpool(self.planner.give_up, work.run, "failed", code)


class _Work:
    """One plan, from the step it had reached."""

    def __init__(self, planner: TripPlanner, models: ModelRouter, run: Run) -> None:
        self.planner, self.models, self.run, self._since = planner, models, run, time.monotonic()

    async def go(self) -> None:
        steps: dict[str, Callable[[], Awaitable[tuple[str, dict[str, Any]]]]] = {
            "requests": self._requests, "places": self._places, "draft": self._draft, "check": self._check, "fix": self._fix, "save": self._save}
        await self._note(state="working")
        while self.run.is_open:
            following, brought = await steps[self.run.step]()
            if following:
                await self._note(step=following, brought={**self.run.brought, **brought})
            else:
                return

    # --- the steps ----------------------------------------------------------------------------------------------------------------

    async def _requests(self) -> tuple[str, dict[str, Any]]:
        trip = await self._read()
        needs = Needs()
        if trip.requests:
            needs = await self._ask(trip.user_id, asking.ORGANISE, await run_in_threadpool(self.planner.material, trip), asking.NEEDS_SHAPE, Needs)
        return "places", {"needs": needs.model_dump(), "items": [item["id"] for item in trip.requests.values()]}

    async def _places(self) -> tuple[str, dict[str, Any]]:
        trip = await self._read()
        await self._look_up(await run_in_threadpool(self.planner.names, trip, self._needs), PLACES_S)
        return "draft", {}

    async def _draft(self) -> tuple[str, dict[str, Any]]:
        return "check", {"plan": await self._planned({})}

    async def _check(self) -> tuple[str, dict[str, Any]]:
        """The reader reads the first plan. After a fix the program looks again; what it still finds goes back once more."""
        trip, plan, fixes = await self._read(), self._plan, self.run.brought.get("fixes", 0)
        await self._look_up(await run_in_threadpool(self.planner.names, trip, self._needs, plan), NEW_PLACES_S)
        found = await run_in_threadpool(self.planner.problems, self.run, trip, self._needs, plan)
        wrong = [problem.for_model() for problem in found]
        if not fixes and "read" not in self.run.brought:
            material = await run_in_threadpool(self.planner.material, trip, self._needs)
            read = (await self._ask(trip.user_id, asking.CHECK, {**material, "plan": plan.model_dump()}, asking.PROBLEMS_SHAPE, Problems)).problems
            await self._note(brought={**self.run.brought, "read": read})
        wrong += self.run.brought["read"] if not fixes else []
        refused = any(problem.code == "refused" for problem in found)
        if refused and fixes >= FIXES + 2:
            raise _GivenUp("refused")
        return "fix" if wrong and (fixes < FIXES or refused) else "save", {"wrong": wrong}

    async def _fix(self) -> tuple[str, dict[str, Any]]:
        plan = await self._planned({"plan": self._plan.model_dump(), "problems": self.run.brought["wrong"], "do": asking.FIX})
        return "check", {"plan": plan, "fixes": self.run.brought.get("fixes", 0) + 1}

    async def _save(self) -> tuple[str, dict[str, Any]]:
        trip = await self._read()
        missing = await run_in_threadpool(self.planner.missing_days, trip, self._plan)
        if missing and not self.run.brought.get("missing_asked"):
            wrong = [f"{date}: this day is missing" for date in missing]
            plan = await self._planned({"plan": self._plan.model_dump(), "problems": wrong, "do": asking.FIX})
            await self._note(brought={**self.run.brought, "plan": plan, "missing_asked": True})
            trip = await self._read()
            missing = await run_in_threadpool(self.planner.missing_days, trip, self._plan)
            if not missing:
                return "check", {}
        found = await run_in_threadpool(self.planner.problems, self.run, trip, self._needs, self._plan)
        try:
            await run_in_threadpool(self.planner.save, self.run, self.run.brought["items"], self._needs, self._plan, found,
                                    counted=not missing)
        except Refused as refused:  # the trip was changed after the check
            return "fix", {"wrong": [f"The trip service does not take this plan: {refused}"]}
        return "", {}

    # --- what the steps share --------------------------------------------------------------------------------------------------------

    @property
    def _needs(self) -> Needs:
        return Needs.model_validate(self.run.brought["needs"])

    @property
    def _plan(self) -> Plan:
        return Plan.model_validate(self.run.brought["plan"])

    async def _read(self) -> Any:
        return await run_in_threadpool(self.planner.read, self.run, self.run.brought.get("items", ()))

    async def _planned(self, more: dict[str, Any]) -> dict[str, Any]:
        trip = await self._read()
        material = await run_in_threadpool(lambda: self.planner.material(trip, self._needs, minutes=True))
        plan = await self._ask(trip.user_id, asking.PLAN, {**material, **more}, asking.PLAN_SHAPE, Plan)
        return (await run_in_threadpool(storable, plan, trip.cities)).model_dump()

    async def _look_up(self, names: list[tuple[str, str]], patience: float) -> None:
        """Wait until the map has answered for these, but not for ever: a plan is also good without some of them."""
        await run_in_threadpool(lambda: self.planner.places.want(names, urgent=True))
        until = time.monotonic() + patience
        while time.monotonic() < until and await run_in_threadpool(self.planner.places.waiting, names):
            await asyncio.sleep(min(0.5, LOOK_EVERY_S))

    async def _ask(self, user_id: str, system: str, body: dict[str, Any], shape: dict[str, Any], reader: type[Shape]) -> Shape:
        """One answer in the agreed shape. A question counts before it is sent, so that a server that keeps breaking off
        does not keep asking."""
        message = {"role": "user", "content": await run_in_threadpool(change_model.message, body)}
        tokens = estimate_input_tokens([[message], None, shape], system)
        unusable = pauses = 0
        while True:
            room = self._room(tokens)
            if self.run.calls >= QUESTIONS or room < FEWEST_OUTPUT_TOKENS:
                raise _GivenUp("too_large")
            work = secrets.token_hex(8)
            maximum = self.models.highest_cost("reasoning", [message], system_prefix=system, output_schema=shape, max_output_tokens=room)
            await self._note(calls=self.run.calls + 1, pending_usd=maximum, pending_work=work)
            try:
                response = await self.models.complete(
                    "reasoning", [message], system_prefix=system, output_schema=shape, effort="low", max_output_tokens=room, user_id=user_id,
                    timeout_s=ANSWER_S, own_pace=True, work=work)
            except AnswerLost:
                await self._note(usd=self.run.usd + self.run.pending_usd, pending_usd=0.0, pending_at=0.0, pending_work="")
                continue
            except BudgetExceededError as error:
                await self._note(calls=self.run.calls - 1, pending_usd=0.0, pending_at=0.0, pending_work="")  # it was not sent
                raise _GivenUp("budget_spent" if error.kind == "site_daily_cost" else "your_day_spent") from None
            except ProviderError as error:
                if not (error.retryable or error.status_code in (429, 503)):
                    await self._note(pending_usd=0.0, pending_at=0.0, pending_work="")
                    raise _GivenUp("model_unavailable") from None
                await self._note(calls=self.run.calls - 1, pending_usd=0.0, pending_at=0.0, pending_work="")  # it was turned away
                await asyncio.sleep(PAUSE_S * 2 ** min(pauses, 3))
                pauses += 1
                continue
            await self._note(usd=self.run.usd + response.cost_usd, pending_usd=0.0, pending_at=0.0, pending_work="")
            try:
                if response.stop_reason not in ("end_turn", None):
                    raise Unusable(response.stop_reason)
                return asking.read(reader, response.text)
            except Unusable:
                unusable += 1
                if unusable > 1:
                    raise _GivenUp("model_unavailable") from None

    def _room(self, tokens: int) -> int:
        """How long the answer may be so that the plan stays below its limit in dollars, whatever comes."""
        left = DOLLARS - self.run.usd - self.models.price("reasoning", tokens, 0)
        return min(MAX_OUTPUT_TOKENS, int(left / self.models.price("reasoning", 0, 1_000_000) * 1_000_000))

    async def _note(self, **values: Any) -> None:
        now = time.monotonic()
        if values.get("pending_work"):
            values.setdefault("pending_at", now)
        run = await run_in_threadpool(lambda: self.planner.runs.change(self.run, worked_s=self.run.worked_s + now - self._since, **values))
        if run is None:
            raise Stopped
        self.run, self._since = run, now
