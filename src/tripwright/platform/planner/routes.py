"""The addresses for planning a trip: start, stop, how far it is, and what is left of the free use."""
from __future__ import annotations

import re
import secrets
from collections.abc import Awaitable, Callable, Sequence
from functools import partial, wraps
from typing import Any

from starlette.concurrency import run_in_threadpool
from starlette.requests import Request
from starlette.responses import JSONResponse, Response
from starlette.routing import Route

from tripwright.platform import pages
from tripwright.platform.allowance import DAY_S
from tripwright.platform.locale import negotiate
from tripwright.platform.oauth_login import private_headers
from tripwright.platform.planner.planner import TripPlanner
from tripwright.platform.quota import caller_address
from tripwright.platform.trip_workspace import WorkspaceError

BROWSER_COOKIE_NAME = "tw_browser"  # a random number, only to count the plans asked for from one browser; /privacy names it
_COOKIE_S = 30 * DAY_S

Answer = Callable[[Request], Awaitable[Response]]


class PlanRequests:
    """Starts plans for a request: here, and where a trip is made and planned in one go."""

    def __init__(self, planner: TripPlanner, may_connect: Callable[[Request], bool], *, secure: bool) -> None:
        """``may_connect``: whether who asks may connect an AI app; only then is that offered as a way to go on."""
        self.planner, self.may_connect, self.secure = planner, may_connect, secure

    async def start(self, request: Request, user_id: str, trip_id: str, *, require_guides: bool = False,
                    guide_files: Sequence[str] = ()) -> tuple[dict[str, Any], Callable[[Response], None]]:
        """How far it is, and what has to be done to the response. Raises WorkspaceError when it may not start."""
        browser, new = request.cookies.get(BROWSER_COOKIE_NAME, ""), secrets.token_urlsafe(24)
        known = re.fullmatch(r"[\w-]{32}", browser) is not None
        origin = self.planner.allowance.origin(browser if known else new, caller_address(request))
        status = await run_in_threadpool(partial(
            self.planner.start, user_id, trip_id, origin, lang=negotiate(request),
            require_guides=require_guides, guide_files=guide_files))
        return self.shown(request, status), lambda response: response.set_cookie(
            BROWSER_COOKIE_NAME, browser if known else new, max_age=_COOKIE_S, path="/", httponly=True, secure=self.secure, samesite="lax")

    async def start_new(self, request: Request, user_id: str, trip_id: str, *, require_guides: bool = False,
                        guide_files: Sequence[str] = ()) -> tuple[dict[str, Any], Callable[[Response], None]]:
        """For a trip that was just made: it is there, whether or not it can be planned."""
        try:
            return await self.start(request, user_id, trip_id, require_guides=require_guides, guide_files=guide_files)
        except WorkspaceError as refused:
            status = await run_in_threadpool(self.planner.status, user_id, trip_id)
            shown = self.shown(request, {**status, "error": refused.code}, refused.facts)
            return {**shown, "error_facts": dict(refused.facts or {})}, lambda _response: None

    def shown(self, request: Request, status: dict[str, Any], facts: dict[str, Any] | None = None) -> dict[str, Any]:
        return {**status, "detail": self.say(request, status["error"], facts or {}) if status["error"] else None}

    def say(self, request: Request, code: str, facts: dict[str, Any]) -> str:
        return pages.plan_error(negotiate(request), code, facts, apps=self.may_connect(request))


def build_plan_routes(plans: PlanRequests, *, limited: Callable[..., Answer], require_user: Callable[..., Any]) -> list[Route]:
    planner = plans.planner

    def for_owner(scope: str):
        """Find who asks, hand over, and say a refusal in the reader's language."""

        def wrap(action: Callable[[Request, str], Awaitable[Response]]) -> Answer:
            @wraps(action)
            async def handler(request: Request) -> Response:
                claims, refusal = require_user(request, required_scopes=(scope,))
                if refusal is not None:
                    return refusal
                try:
                    answer = await action(request, claims.user_id)
                except WorkspaceError as error:
                    answer = JSONResponse({"error": error.code, "detail": plans.say(request, error.code, error.facts) or str(error)}, error.status_code)
                for name, value in private_headers().items():
                    answer.headers.setdefault(name, value)
                return answer
            return handler
        return wrap

    @for_owner("trip:write")
    async def plan_start(request: Request, user_id: str) -> Response:
        status, remember = await plans.start(request, user_id, request.path_params["trip_id"])
        response = JSONResponse(status, 202)
        remember(response)
        return response

    @for_owner("trip:write")
    async def plan_stop(request: Request, user_id: str) -> Response:
        return JSONResponse(plans.shown(request, await run_in_threadpool(planner.stop, user_id, request.path_params["trip_id"])))

    @for_owner("trip:read")
    async def plan_status(request: Request, user_id: str) -> Response:
        return JSONResponse(plans.shown(request, await run_in_threadpool(planner.status, user_id, request.path_params["trip_id"])))

    @for_owner("trip:read")
    async def allowance(_request: Request, user_id: str) -> Response:
        return JSONResponse(await run_in_threadpool(planner.allowance.left, user_id))

    address = "/api/v1/trips/{trip_id:str}/plan"
    return [
        Route(address, limited(plan_status, 120), methods=["GET"]),
        Route(address, limited(plan_start, 30), methods=["POST"]),
        Route(address + "/stop", limited(plan_stop, 30), methods=["POST"]),
        Route("/api/v1/account/allowance", limited(allowance, 120), methods=["GET"]),
    ]
