"""The 7-tool MCP server on the hosted site: who is calling, and which of their trips this call is about.

MCP keeps no conversation for a server, so the trip is taken from what the call itself carries, strongest first:

1. an ID this server handed out (``ctx_id``, ``draft_id``, ``job_id``): the trip it was made for;
2. ``turn(trip=...)`` or ``turn(new_trip=...)``: that trip, opened if it is new;
3. the trip this conversation settled on: ChatGPT names the conversation in ``_meta``, and older protocol versions send
   back the session ID they got at ``initialize``;
4. the trip the same AI app was last on, then the one last worked on anywhere.

What a browser has open is never one of them.
"""
from __future__ import annotations

import json
import secrets
from typing import Any
from urllib.parse import parse_qs

from mcp.server.transport_security import TransportSecuritySettings
from starlette.concurrency import run_in_threadpool
from starlette.requests import Request
from starlette.responses import JSONResponse, Response
from starlette.types import ASGIApp

from tripwright.adapters.mcp import create_server, request_user
from tripwright.platform.auth import TokenClaims
from tripwright.platform.oauth_login import OAuthLoginService, private_headers
from tripwright.platform.quota import APP_CALLS, TOKEN_CALLS, Quota, caller_address
from tripwright.platform.trip_engine import TravelerTrips
from tripwright.platform.trip_index import FIRST_TRIP, TRIP_ID, NameTaken, TripRecord
from tripwright.platform.usage import AI_APP, UsageLog

READ_ONLY_TOOLS = ("state", "explain")
MAX_BODY = 1024 * 1024
SESSION_HEADER = "mcp-session-id"
# Which stored records an argument's ID may name.
HANDED_OUT = {"ctx_id": ("contexts",), "draft_id": ("drafts",), "job_id": ("jobs", "contexts")}


def _read(body: bytes) -> tuple[str, dict[str, Any]]:
    """(method, params) of a request; the transport answers one that has neither."""
    try:
        rpc = json.loads(body)
    except ValueError:
        return "", {}
    if not isinstance(rpc, dict):
        return "", {}
    return str(rpc.get("method")), _object(rpc.get("params"))


async def _body(request: Request) -> bytes | None:
    """The request's body, or None once it is larger than the transport takes: this app reads it first."""
    body = bytearray()
    async for part in request.stream():
        body += part
        if len(body) > MAX_BODY:
            return None
    return bytes(body)


def _object(value: Any) -> dict[str, Any]:
    return value if isinstance(value, dict) else {}


def conversations(claims: TokenClaims, request: Request, meta: dict[str, Any]) -> list[str]:
    """What this call can be recognized by later: its conversation when the app names one, then the app itself."""
    app = claims.client_id or "own"
    named = meta.get("openai/session") or request.headers.get(SESSION_HEADER)
    return [f"{app} {named}", app] if named else [app]


class TripOfCall:
    """Chooses the trip of one tool call, and opens it when the call starts a new one."""

    def __init__(self, service: TravelerTrips) -> None:
        self.service, self.index = service, service.index

    def __call__(self, user_id: str, tool: str, arguments: dict[str, Any], known_by: list[str],
                 pinned: TripRecord | None) -> tuple[str, TripRecord | None]:
        """The ledger key to work under, and the trip if this call opened it."""
        handles = ((tables, arguments[name]) for name, tables in HANDED_OUT.items() if isinstance(arguments.get(name), str))
        named = next((record for tables, handle in handles if (record := self.service.holding(user_id, tables, handle))), pinned)
        if named is None and tool == "turn" and (asked := arguments.get("trip") or arguments.get("new_trip")):
            if isinstance(asked, str) and TRIP_ID.fullmatch(asked):  # the engine answers a name that cannot be used
                record = self.index.get(user_id, asked)
                opened = None if record else self._open(user_id, asked)
                record = record or opened or self.index.get(user_id, asked)
                return self._settle(user_id, known_by, record), opened
        if named is not None:
            return self._named(user_id, tool, arguments, named).ledger_key, None
        for conversation in known_by:
            if (record := self.index.on_trip(user_id, conversation)) is not None:
                break
        else:
            record = self.index.active_for(user_id)
        if record is not None:
            return self._settle(user_id, known_by, self._named(user_id, tool, arguments, record)), None
        return self.index.first_ledger(user_id), self._open(user_id, FIRST_TRIP) if tool == "turn" else None

    def _open(self, user_id: str, trip_id: str) -> TripRecord | None:
        try:
            return self.index.open(user_id, trip_id)
        except NameTaken:
            return None  # another call of this traveler opened it a moment ago

    def _settle(self, user_id: str, known_by: list[str], record: TripRecord) -> str:
        for conversation in known_by:
            self.index.settle(user_id, conversation, record)
        return record.ledger_key

    def _named(self, user_id: str, tool: str, arguments: dict[str, Any], record: TripRecord) -> TripRecord:
        """A trip started by talking takes the ID of its first plan."""
        plan = arguments.get("plan") if tool == "propose" else None
        wanted = plan.get("id") if isinstance(plan, dict) else None
        if isinstance(wanted, str) and wanted != record.trip_id and TRIP_ID.fullmatch(wanted) and self.service.unnamed(record):
            try:
                return self.index.rename(record, wanted)
            except NameTaken:
                pass  # the engine refuses it and says why
        return record


def create_trip_mcp_app(service: TravelerTrips, oauth_login: OAuthLoginService, *, quota: Quota, usage: UsageLog | None = None) -> ASGIApp:
    transport = create_server(service, local_user=None, manage_jobs=False).streamable_http_app(
        stateless_http=True,
        json_response=True,
        max_request_body_size=MAX_BODY,
        transport_security=TransportSecuritySettings(enable_dns_rebinding_protection=False),
    )
    trip_of_call = TripOfCall(service)

    class TripMCP:
        router = transport.router

        async def __call__(self, scope, receive, send):
            if scope["type"] != "http":
                return await transport(scope, receive, send)
            request = Request(scope, receive)
            claims, err = oauth_login.authenticate_bearer(request, required_scopes=("trip:read",))
            if claims is None:
                err = await quota("mcp-refused", caller_address(request), TOKEN_CALLS) or err
            else:
                err = await quota("mcp", claims.user_id, APP_CALLS)
            if err is not None:
                return await err(scope, receive, send)
            if scope["method"] != "POST":  # no stream to listen to and no session to end; the protocol lets a server say so
                return await Response(status_code=405, headers={"Allow": "POST", **private_headers()})(scope, receive, send)

            pinned, name = None, (parse_qs(scope.get("query_string", b"").decode("utf-8", "replace")).get("trip") or [""])[0].strip()
            name = name or request.headers.get("x-tripwright-trip-id", "").strip()
            if name and (pinned := service.index.get(claims.user_id, name)) is None:
                refused = JSONResponse({"error": "trip_not_found", "detail": "Requested trip is not owned by this account"},
                                       status_code=404, headers=private_headers())
                return await refused(scope, receive, send)

            body, sent = await _body(request), False
            if body is None:
                return await JSONResponse({"error": "request_too_large"}, 413, headers=private_headers())(scope, receive, send)
            method, params = _read(body)

            async def replay_receive():
                nonlocal sent
                message = {"type": "http.request", "body": b"" if sent else body, "more_body": False}
                sent = True
                return message

            async def send_with_session(message):
                if message["type"] == "http.response.start" and message["status"] == 200 and method == "initialize":
                    message = {**message, "headers": [*message["headers"], (SESSION_HEADER.encode(), secrets.token_hex(16).encode())]}
                await send(message)

            if method != "tools/call":
                return await transport(scope, replay_receive, send_with_session)
            tool, arguments, meta = str(params.get("name")), _object(params.get("arguments")), _object(params.get("_meta"))
            if tool not in READ_ONLY_TOOLS and "trip:write" not in claims.scopes:
                _, err = oauth_login.authenticate_bearer(request, required_scopes=("trip:read", "trip:write"))
                return await err(scope, receive, send)
            if usage is not None:
                usage.note(AI_APP, claims.user_id)
            ledger, opened = await run_in_threadpool(
                trip_of_call, claims.user_id, tool, arguments, conversations(claims, request, meta), pinned)
            token = request_user.set(ledger)
            try:
                await transport(scope, replay_receive, send)
            finally:
                request_user.reset(token)
                if opened is not None and not service.store.all("events", ledger):
                    service.index.forget(opened)  # the message was refused, so nothing was started

    return TripMCP()
