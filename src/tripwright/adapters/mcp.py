from __future__ import annotations

import asyncio
import logging
import os
import threading
import inspect
from contextlib import asynccontextmanager
from contextvars import ContextVar
from importlib.metadata import version
from functools import wraps
from typing import TYPE_CHECKING, Annotated, Any, Callable, Literal

import pydantic_core
from mcp.server.mcpserver import MCPServer
from mcp.server.mcpserver.exceptions import ToolError
from mcp.types import CallToolResult, TextContent, ToolAnnotations
from pydantic import ValidationError, WithJsonSchema

from tripwright import fit
from tripwright.agents import server_instructions
from tripwright.events import SourceNature
from tripwright.genui.bridge import handle_commit, handle_propose, handle_state, handle_turn
from tripwright.trip import input_problems

if TYPE_CHECKING:
    from tripwright.service import Tripwright

ITEM_SCHEMA = {
    "type": "object", "additionalProperties": True,
    "required": ["kind", "key", "quote", "text", "subject", "strength", "source"],
    "properties": {
        "kind": {"type": "string", "enum": ["goal", "constraint", "preference", "rule", "authorization", "stop", "setting"]},
        "key": {"type": "string"}, "text": {"type": "string"},
        "quote": {"type": "string", "description": "Copied character for character from the message text"},
        "subject": {"type": "array", "items": {"type": "string"},
                    "description": "The trip's people it applies to (IDs or names, ['*'] for all); never a place"},
        "strength": {"type": "string", "enum": ["must", "forbid", "prefer", "optional"]},
        "source": {"type": "object", "additionalProperties": True, "required": ["event"], "properties": {
            "event": {"type": "string"},
            "basis": {"type": "string", "enum": ["user_explicit", "direction_set", "recommended_default", "agent_inference"]},
        }},
    },
}
CHANGES_SCHEMA = {"type": "object", "additionalProperties": True, "properties": {
    "items": {"type": "array", "items": ITEM_SCHEMA},
    "pending_checks": {"type": "array"},
}}
# JSON Schema guides the host; the service validates values so SDK/pydantic dumps never leak to the user.
RecordArguments = Annotated[Any, WithJsonSchema(CHANGES_SCHEMA)]
PlanArguments = Annotated[Any, WithJsonSchema({
    "type": "object",
    "description": (
        "Complete Trip object (state(view='blank') returns a full example with shapes): "
        "{id, title, start, end, timezone, areas, people:[{id,name}], "
        "places?:[{id,name,name_local,area,price?:{...},notes?}], "
        "bookings?:[{id,date,kind,what,subject,status,why_now?,where?:[str],fares?}], "
        "days:[{date, title, area, notes?, plans:[{name, note?, tracks:[{subject, blocks:[{id, start, end?, kind, "
        "text|place|options, note?}]}]}], anchors?}]}. Block place/origin/destination take plan.places[].id; "
        "block fare takes bookings[].fares[].id (not a price string). Unbooked fares fit in days[].notes (plans may be [])."
    ),
})]
DaysArgument = Annotated[Any, WithJsonSchema({
    "type": "array", "items": {"type": "object"},
    "description": (
        "Whole Day objects patched by date (from state(view='day').json or .template): "
        "{date, title, area, notes?, plans:[{name, note?, tracks:[{subject, blocks:[...]}]}], anchors?}. "
        "Unbooked fares or day notes fit in notes; timed blocks live under plans[].tracks[].blocks[]."
    ),
})]
PlacesArgument = Annotated[Any, WithJsonSchema({
    "type": "array", "items": {"type": "object"},
    "description": (
        "Place objects patched by id: {id, name, name_local, area (in plan.areas), kind?, reason?, "
        "price?: {amount?, currency?, note?, source?, ...} (object, not string), notes? (not 'note'), "
        "aliases?, asks?, links?, opening_hours?, hours_source?: {url, evidence_id}}."
    ),
})]
BookingsArgument = Annotated[Any, WithJsonSchema({
    "type": "array", "items": {"type": "object"},
    "description": (
        "Booking objects patched by id: {id, date (YYYY-MM-DD), kind, what, subject: [person_id], "
        "status: to_buy|to_book|to_contact|bought|booked|contacted|on_site|cancelled, "
        "why_now (required if to_buy|to_book|to_contact), where?: [str], contact?: {name}, "
        "fares?: [{id, segment, ticket, subject, amount_per_person?, currency?, date?, estimated?}]}."
    ),
})]
ObjectList = Annotated[Any, WithJsonSchema({"type": "array", "items": {"type": "object"}})]
TripArgument = Annotated[str | None, WithJsonSchema({
    "anyOf": [{"type": "string"}, {"type": "null"}],
    "description": (
        "Folder-name trip ID (ASCII letters/digits/._-) to switch to an existing trip listed in "
        "turn's trips or state(view='trips'), or open a new trip. The server never switches trips from message text: "
        "check trips when more than one exists and call turn(trip='<id>') when the user means another trip."
    ),
})]
NewTripArgument = Annotated[str | None, WithJsonSchema({
    "anyOf": [{"type": "string"}, {"type": "null"}],
    "description": (
        "Folder-name trip ID (ASCII letters/digits/._-; not a display title) to open a new trip "
        "or switch to an existing trip in the repository."
    ),
})]
QueryArguments = Annotated[dict[str, Any], WithJsonSchema({
    "type": "object",
    "additionalProperties": True,
    # links legs in the parameter table, with `arrive`: hosts fill what the table lists (2026-12-14: a sentence in the
    # description was used 0/12, a schema field 12/12)
    "properties": {"legs": {"type": "array", "description": "links: the legs to search", "items": {
        "type": "object", "required": ["from", "to", "date"], "properties": {
            "from": {"type": "string"}, "to": {"type": "string"},
            "date": {"type": "string", "description": "YYYY-MM-DD departure date"},
            "by": {"type": "string", "description": "air (default), bus or train"},
            "arrive": {"type": "string", "description": (
                "YYYY-MM-DD arrival date, when a later day than date (a night bus or train): that night is planned "
                "on board")}}}}},
    "description": (
        "Arguments for the chosen kind. For web_evidence with type='fare' (web/connector prices with a url; "
        "read_from is 'page', 'search_snippet' or 'connector' — put URL-less user-stated prices in propose, "
        "not web_evidence), also pass date (YYYY-MM-DD: departure date for a flight/train/bus, check-in date "
        "for a stay), plus from and to for a flight/train/bus leg (city/airport name or 3-letter IATA code, "
        "e.g. 'BER'/'Berlin' to 'HEL'/'Helsinki'), or place for a stay (city name or IATA city code, e.g. "
        "'Munich' or 'MUC'), so the service checks trip dates and overnight stays directly. "
        "For web_evidence with type='opening_hours', pass the receipt's target={block_id,date,fact:'opening_hours',place_id?,draft_id?} "
        "to bind official-page hours to that block; propose/commit/recheck recognize it automatically."
    ),
})]
# view="role" (G1, 2026-11-13): a role's steps for a host without the skill files; the tool description has no room for it
RoleArgument = Annotated[str | None, WithJsonSchema({"anyOf": [{"type": "string"}, {"type": "null"}], "description": (
    "view='role' only: tripwright-main, tripwright-researcher or tripwright-verifier, "
    "<role>/<file> for a reference it lists, or single. Returns that role's steps, to do a role flow.dispatch names yourself "
    "when you cannot dispatch it; single returns the order in which one agent does the roles.")})]
# the verifier's verdict handed back to the service (analysis 5.14, 2026-11-13)
ReportArgument = Annotated[dict | None, WithJsonSchema({"description": (
    "The verifier only, after checking the draft: {verdict, unchecked, "
    "conflicts}, one sentence per item. Recorded on the draft; commit then refuses a conflict and treats unchecked lines like "
    "unverified facts. Recorded only for a completed result."),
    "anyOf": [{"type": "object", "properties": {
                   "verdict": {"type": "string", "enum": ["passed", "conflict", "incomplete"]},
                   "unchecked": {"type": "array", "items": {"type": "string"}},
                   "conflicts": {"type": "array", "items": {"type": "string"}}}}, {"type": "null"}]})]
# one block changed without the whole day (analysis 5.21, 2026-11-13)
BlocksArgument = Annotated[Any, WithJsonSchema({"description": (
    "Change or delete single blocks of the current plan by ID, instead of sending the whole day: each item is {id, the "
    "fields to set (start, end, place, text, kind, note, ...; null removes one)} or {id, delete: true}; add date and plan "
    "(the option's name) only when an ID is in more than one place. Block IDs come from state(view='day'). Not with plan; "
    "applied after days."),
    "anyOf": [{"type": "array", "items": {"type": "object", "properties": {"id": {"type": "string"}, "delete": {"type": "boolean"}}}},
              {"type": "null"}]})]
CanvasesArgument = Annotated[Any, WithJsonSchema({"description": (
    "Create, update or delete PageDoc v1 pages by slug (module, topic or graph): "
    "{slug, kind, title, pin_nav?, controls?, formulas?, blocks?} or {slug, delete: true}."),
    "anyOf": [{"type": "array", "items": {"type": "object", "properties": {"slug": {"type": "string"}, "delete": {"type": "boolean"}}}},
              {"type": "null"}]})]
# "undo" (analysis 5.13, 2026-11-13); the propose description has no room left for it
RestoreArgument = Annotated[int | None, WithJsonSchema({"anyOf": [{"type": "integer"}, {"type": "null"}], "description": (
    "Go back to this version (you decide which one the user means, from turn's `versions` and the conversation; "
    "the service does not read their words): with ctx_id it saves in this one call, no commit, and returns undo.say. "
    "The version's whole plan becomes the plan, and everything the turns after it recorded is taken back; entries only an "
    "earlier undo took back, which that version had, come back. Send no plan or patches with it.")})]
UsageArguments = Annotated[Any, WithJsonSchema({
    "type": "array", "items": {
        "type": "object", "additionalProperties": False, "required": ["item_id", "status"],
        "properties": {
            "item_id": {"type": "string"},
            "status": {"type": "string", "enum": ["used", "host_reported", "traded_off", "not_applicable"]},
            "block_ids": {"type": "array", "items": {"type": "string"}},
            "reason": {"type": "string"},
        },
    },
})]


TURN_DESCRIPTION = (
    "Receives one user message about a trip and returns what the service holds for it. Only what arrives here is "
    "stored; propose takes the ctx_id and base_version it returns. Returns the "
    "applicable requirements and decisions (pack, consider), time, next, and second_part: its result() gives "
    "later steps. A "
    "quick question (scenario='quick', with its points) also returns first_part, drafted from the plan with "
    "unchecked times marked; with no draft, opening_material: the "
    "nearest stored facts, archived and unchecked. record stores what the message states with the user's exact "
    "words. Continuing an unfinished second part needs no new turn. A screenshot's transcription "
    "is its own turn: nature='screenshot_extraction' and native_ref='screenshot:<YYYY-MM-DD>#<n>'. Records may "
    "carry names and asks: local or Chinese names, ways the user may ask later. A message not from the user (a "
    "check's report, a system note) goes with from_user=false: it asks nothing, answers no open question.\n"
    "Args: points={kind:at|go|eat|do|ticket|other,said,place?}[]; record={items,facts,relate,carry,pending_checks}, "
    "source.event='this'; request_id optional.")

request_user: ContextVar[str | None] = ContextVar("tripwright_user", default=None)
# Set by an app in front of this server when a call cannot be carried out as sent: what the model should do instead.
call_refused: ContextVar[str | None] = ContextVar("tripwright_refused", default=None)
log = logging.getLogger("tripwright.tools")


def unexpected(name: str, error: BaseException) -> ToolError:
    """An error the tool did not expect: one log line for the operator (with the traceback at debug level), and a
    refusal that tells the host what kind of failure it was and what to do, instead of the SDK's bare "Error executing
    tool"."""
    log.error("tool %s failed: %s: %s", name, type(error).__name__, error)
    log.debug("tool %s traceback", name, exc_info=error)
    return ToolError(f"Unexpected server error in {name} ({type(error).__name__}); retry once, and if it fails again "
                     "tell the user the server operator must check its log")


def compact(result, tool: str = ""):
    """A dict result as compact JSON text beside the same structured content. The library indents the text by two
    spaces, about 29% of a `turn` result's bytes (2026-11-12); the text is what a model reads. A result longer than
    hosts read whole is shortened first (fit.py); one that fits is left as it is."""
    if not isinstance(result, dict):
        return result
    text = pydantic_core.to_json(fit.fit(tool, result), fallback=str).decode()
    return CallToolResult(content=[TextContent(type="text", text=text)], structured_content=pydantic_core.from_json(text))


def expose_errors(function):
    def reason(error):
        if isinstance(error, ValidationError):
            root = "changes" if function.__name__ == "propose" else "arguments"
            return f"Invalid {root}: " + "; ".join(input_problems(error, root))
        if type(error) is KeyError:
            return f"Missing required argument: {error.args[0]}"
        return str(error.args[0]) if isinstance(error, LookupError) and error.args else str(error)

    if inspect.iscoroutinefunction(function):
        @wraps(function)
        async def asynchronous(*args, **kwargs):
            try:
                return compact(await function(*args, **kwargs), function.__name__)
            except (ValueError, KeyError, TypeError) as error:
                raise ToolError(reason(error)) from None
            except ToolError:
                raise
            except Exception as error:
                raise unexpected(function.__name__, error) from None
        return asynchronous

    @wraps(function)
    def synchronous(*args, **kwargs):
        try:
            return compact(function(*args, **kwargs), function.__name__)
        except (ValueError, KeyError, TypeError) as error:
            raise ToolError(reason(error)) from None
        except ToolError:
            raise
        except Exception as error:
            raise unexpected(function.__name__, error) from None
    return synchronous


class Opening:
    """The service behind a stdio server, opened after the server starts (A2). A new clone has no index, so opening it
    reads the whole repository; a host that waits for the handshake must not wait for that, and a repository that
    cannot be opened must not keep the host from connecting. Each tool call waits until the service is open; if opening
    failed, every call is refused with the reason, so the host knows the tools are there and why they cannot answer."""

    def __init__(self, open_service: Callable[[], "Tripwright"] | None = None, *, service: "Tripwright | None" = None,
                 wait: float = 120.0):
        self.open_service = open_service
        self.service = service
        self.error: str | None = None
        self.wait = wait
        self.done = threading.Event()
        self.thread: threading.Thread | None = None
        self.background = False
        self.stopped = False
        if service is not None:
            self.done.set()

    def start(self, *, background: bool):
        """Open (in a thread when not open yet) and then start the service's background workers when asked."""
        self.background = background
        if background:
            from tripwright.recall import warm

            threading.Thread(target=warm, name="tripwright-words", daemon=True).start()
        if self.done.is_set():
            self._started()
            return

        def work():
            try:
                self.service = self.open_service()
                self._started()
            except Exception as error:  # every failure becomes the tools' refusal reason
                self.error = f"{type(error).__name__}: {error}"
            finally:
                self.done.set()

        self.thread = threading.Thread(target=work, name="tripwright-open", daemon=True)
        self.thread.start()

    def _started(self):
        if self.background and self.service is not None:
            self.service.jobs.start()
            if self.service.committer is not None:
                self.service.committer.start()

    def get(self) -> "Tripwright":
        if not self.done.wait(self.wait):
            raise ValueError(f"TripWright is still opening the trip repository after {self.wait:.0f} s; try again")
        if self.service is None:
            raise ValueError(f"TripWright could not open the trip repository, so its tools cannot answer in this session: {self.error}")
        return self.service

    async def get_async(self) -> "Tripwright":
        return self.get() if self.done.is_set() else await asyncio.to_thread(self.get)

    def stop(self):
        """Stop the background workers once; an opening still running at shutdown gets a few seconds to finish."""
        if self.thread is not None:
            self.thread.join(timeout=10)
        if self.background and self.service is not None and not self.stopped:
            self.stopped = True
            self.service.jobs.stop()
            if self.service.committer is not None:
                self.service.committer.stop()


def create_server(service: "Tripwright | Opening", *, local_user: str | None = "local", manage_jobs: bool = True) -> MCPServer:
    """`service` is an open service, or an `Opening` that opens it once the server runs (the stdio command)."""
    opening = service if isinstance(service, Opening) else Opening(service=service)
    ready = opening.get

    @asynccontextmanager
    async def lifespan(server):
        opening.start(background=manage_jobs)
        try:
            yield {}
        finally:
            opening.stop()

    # Tool descriptions say what a tool does and returns; they give the model no orders. ChatGPT's web app marked
    # the earlier ones "suspicious instructions: the tool description tries to set risk labels, approval and output
    # format and asks to run its flow first" (2026-11-12): turn's description then repeated the six chat rules, and
    # commit's told the model when it may set accept_unverified. What a host does for a message is said in each
    # result (next, flow), and what must hold is checked by the service (commit's refusals).
    server = MCPServer("tripwright", title="TripWright", version=version("tripwright"), instructions=server_instructions(), lifespan=lifespan)

    def identity() -> str:
        if (reason := call_refused.get()) is not None:
            raise ToolError(reason)
        owner = request_user.get() or local_user
        if not owner:
            raise ValueError("Authenticated identity required")
        return owner

    # As each tool behaves (s4b): ChatGPT counts a tool without readOnlyHint as a write, and Pro offers only reads.
    # Only state and explain change nothing. query records each lookup as evidence (committed and pushed with a
    # repository), and every call adds a new record; commit replaces the current plan (earlier versions stay in the
    # history); result keeps acknowledged messages and the job's delivered state, and cancel stops a job.
    read = ToolAnnotations(readOnlyHint=True, destructiveHint=False, openWorldHint=False)
    write = ToolAnnotations(readOnlyHint=False, destructiveHint=False, idempotentHint=True, openWorldHint=False)
    lookup = ToolAnnotations(readOnlyHint=False, destructiveHint=False, idempotentHint=False, openWorldHint=True)
    replace = ToolAnnotations(readOnlyHint=False, destructiveHint=True, idempotentHint=True, openWorldHint=False)

    @server.tool(title="Receive each user message and compile relevant constraints", annotations=write, structured_output=True,
                 description=TURN_DESCRIPTION)
    @expose_errors
    def turn(text: str, request_id: str | None = None, nature: SourceNature = "host_restatement", native_ref: str | None = None,
             channel: str = "conversation", subject: list[str] | None = None, scope: dict[str, Any] | None = None,
             scenario: Literal["quick", "status", "replan", "plan", "compare", "requirements", "system"] = "plan",
             focus_keys: list[str] | None = None, exclude_keys: list[str] | None = None, speaker: str | None = None,
             record: RecordArguments | None = None, new_trip: NewTripArgument = None, trip: TripArgument = None,
             points: ObjectList | None = None, from_user: bool = True) -> dict[str, Any]:
        return handle_turn(ready(), identity(), text, request_id, nature=nature, native_ref=native_ref, channel=channel,
                            subject=subject, scope=scope, scenario=scenario, focus_keys=focus_keys,
                            exclude_keys=exclude_keys, speaker=speaker, record=record or None, new_trip=new_trip,
                            trip=trip, points=points, from_user=from_user)

    @server.tool(title="Look up travel data with provenance", annotations=lookup, structured_output=True)
    @expose_errors
    async def query(kind: Literal["transit", "latest_departure", "web_evidence", "open_places", "nearby", "weather", "opening",
                                  "saved", "geocode", "conflict", "links"],
                    arguments: QueryArguments) -> dict[str, Any]:
        """Looks up travel facts; changes no plan. Returns quotable sentences, window searched, where data stops. transit: {origin,destination,when,arrive_by?,until?,offset?}; latest_departure: {origin,destination} for tonight's latest, anchor_id?/by?/board_at? for a deadline; open_places: {near,at?,km?,text?}; web_evidence: {url,quote,claim,type,read_from,date?,place?,from?,to?,names?,asks?}, each price (fare); links: {legs:[{from,to,date,by?}]}|{place,checkin,checkout}: fare search links; weather (if asked): {place,date}; origin/destination/near/place also accept {name,lat,lon}; nearby: {lat,lon,km?}; saved: {text} ranks what the repository holds (hit: source, path, line, commit, snippet, cited_as); {ids:[…]} (≤16) fetches catalog entries whole (+n rows with members), +unknown; {list,offset?} pages a catalog.omitted group; give the user's words and local spelling; geocode: {text}; opening: {place,date?}; conflict (contradicts plan): {against:{date,block_id|anchor_id|booking_id|decision_id},found,options,recommended,why} stores one question, returns say; one at a time (more queue). Places: IDs, stored or city names. Facts keep fetch time, validity and source; unchecked ones are unverified."""
        return await (await opening.get_async()).query(identity(), kind, arguments, from_host=True)

    @server.tool(title="Propose plan or ledger changes against a context", annotations=write, structured_output=True)
    @expose_errors
    def propose(ctx_id: str, base_version: int | None = None, idempotency_key: str | None = None, plan: PlanArguments | None = None,
                days: DaysArgument | None = None, places: PlacesArgument | None = None,
                bookings: BookingsArgument | None = None, changes: RecordArguments | None = None,
                usages: UsageArguments | None = None, restore_version: RestoreArgument = None,
                blocks: BlocksArgument = None, canvases: CanvasesArgument = None) -> dict[str, Any]:
        """Creates a draft from ctx_id; saved only on commit. plan is a complete trip (shape state(view='plan').plan). days (whole days by date, as state(view='day').json returns one), places and bookings (by id) patch the plan; not with plan. Without them the draft changes only the ledger. A place may carry aliases and asks, a record names and asks (other names; ways the user may ask), stored and searched. The service validates changes/usages; records keep their IDs and cite this turn's event. With usages or revisions omitted, the service records which applicable conditions/decisions were touched (filled_by=service) and sets no precedence between preferences; so is a condition left out. Names in speaker/subject resolve to trip person IDs. A choice the user did not state goes in changes.items with source.basis='agent_inference'. Only a user decision with must=true locks. Refused: a changed user decision without changes.revisions; a changed must, booked item or hard node this message's words do not carry; competing preferences before the user chose. Returns draft_id, checks, refusals and the unverified facts it brings in (ask_user while they wait for an answer, else tell_user)."""
        return handle_propose(ready(), identity(), canvases=canvases, ctx_id=ctx_id, base_version=base_version, idempotency_key=idempotency_key,
                               plan=plan, days=days, places=places, bookings=bookings, changes=changes, usages=usages,
                               **({"restore_version": restore_version} if restore_version is not None else {}),
                               **({"blocks": blocks} if blocks is not None else {}))

    @server.tool(title="Commit a checked current draft", annotations=replace, structured_output=True)
    @expose_errors
    def commit(draft_id: str, idempotency_key: str | None = None, accept_unverified: bool = False) -> dict[str, Any]:
        """Saves a proposed draft as the next plan version. Refused: a stale draft, a changed user-locked field, a hard conflict, or new unverified outside facts (opening hours, timetable, weather, ticket, hard node) without accept_unverified. Set it in the proactive mode after recording tell_user.verify, in the cautious mode once the user agreed via turn. Returns the version and write state."""
        service = ready()
        return handle_commit(service, identity(), draft_id, idempotency_key, accept_unverified=accept_unverified,
                              ask_first=service.asks_first(identity()))

    @server.tool(title="Retrieve or cancel the persistent second-response result", annotations=replace, structured_output=True)
    @expose_errors
    def result(job_id: str, cancel: bool = False, ack_events: list[str] | None = None, report: ReportArgument = None) -> dict[str, Any]:
        """Returns a persistent job's result, or for second_part.job_id the lookups and checked sentences of part 2. cancel=true stops the job. ack_events names later messages that change nothing for it. A completed deep check returns its draft and verdict; commit does not accept a stale result. The verifier hands its own verdict back with report."""
        return ready().result(identity(), job_id, cancel=cancel, ack_events=ack_events, report=report)

    @server.tool(title="Read committed trip, day, decisions or profile", annotations=read, structured_output=True)
    @expose_errors
    def state(view: Literal["current", "plan", "day", "blank", "trips", "ledger", "decisions", "graph", "history", "profile", "memory", "pack", "sync", "export", "role", "canvases"] = "current",
              date: str | None = None, draft_id: str | None = None, role: RoleArgument = None) -> dict[str, Any]:
        """Reads committed state. current/plan return the trip; trips lists all trips; day needs date=YYYY-MM-DD (returns text and json for propose(days=[json])); blank: minimal new-trip plan with example day and shapes. Other views: ledger, decisions, graph, history, profile, memory, pack (draft_id), sync (Git and public page), export, role. Read only."""
        return handle_state(ready(), identity(), view, date, draft_id, role)

    @server.tool(title="Explain decisions, sources and preference use", annotations=read, structured_output=True)
    @expose_errors
    def explain(record_id: str | None = None, version: int | None = None) -> dict[str, Any]:
        """Explains a ledger record by record_id, or a plan version by version. Returns its source, current status, relations, usages and changelog. Read only."""
        return ready().explain(identity(), record_id, version)

    return server


def refreshing(app, service: "Tripwright", *, wait: float = 15.0):
    """Before an authenticated request is answered: note the activity, and when the server was idle (it stopped
    polling the remote), fetch once so the answer sees changes made elsewhere meanwhile. A slow remote delays the
    answer at most `wait` seconds; the fetch then finishes in the background."""
    async def middleware(scope, receive, send):
        committer = service.committer
        if scope["type"] == "http" and committer is not None and committer.activity() and committer.repo.remote():
            try:
                await asyncio.wait_for(asyncio.shield(asyncio.to_thread(committer.sync)), wait)
            except Exception as error:  # the answer goes ahead from the index as it is
                log.warning("fetch before answering failed: %s: %s", type(error).__name__, error)
        return await app(scope, receive, send)
    return middleware


def http_app(service: "Tripwright", *, host: str = "127.0.0.1", transport_security=None):
    """The MCP transport mounted by remote.app after that one entry has checked the URL key."""
    from starlette.applications import Starlette
    from starlette.routing import Mount

    server = create_server(service, local_user=None, manage_jobs=False)
    transport = server.streamable_http_app(stateless_http=True, json_response=True, max_request_body_size=1024 * 1024,
                                           host=host, transport_security=transport_security)
    committer = service.committer
    if committer is not None:
        committer.active_window = float(os.environ.get("TRIPWRIGHT_ACTIVE_WINDOW") or 600)
    answered = refreshing(transport, service)
    routes = [Mount("/", app=answered)]

    @asynccontextmanager
    async def lifespan(app):
        async with transport.router.lifespan_context(transport):
            service.jobs.start()
            if service.committer is not None:
                service.committer.start()
            try:
                yield
            finally:
                service.jobs.stop()
                if service.committer is not None:
                    service.committer.stop()

    return Starlette(routes=routes, lifespan=lifespan)
