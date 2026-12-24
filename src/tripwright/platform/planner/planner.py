"""Start and stop planning a trip, say how far it is, and save the plan.

A plan goes through the engine like any other change: a message, a proposal, a new version, which the page can take back. The
version and the use of the free plan are one transaction, named after the run, so a server that stops in between has done
both or neither, and does neither twice.
"""
from __future__ import annotations

import re
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from datetime import UTC, date, datetime
from typing import Any

from tripwright.genui.bridge import handle_commit, handle_propose
from tripwright.platform import change_model
from tripwright.platform.allowance import PLAN, Allowance, Origin
from tripwright.platform.guides.library import Guides, spellings
from tripwright.platform.guides.reading import bare
from tripwright.platform.pages.text import day_label
from tripwright.platform.planner import checks, days
from tripwright.platform.planner.asking import Needs, Plan, Stop, Ticket
from tripwright.platform.planner.checks import Problem
from tripwright.platform.planner.places import SAME_CITY_KM, PlaceBook, Spot, Where, minutes_between, query_allowed
from tripwright.platform.planner.store import Run, RunStore
from tripwright.platform.trip_changes import PLANNED, Refused, why_refused
from tripwright.platform.trip_workspace import CloudTripWorkspace, WorkspaceError, all_or_nothing, word
from tripwright.platform.typed_requests import receive
from tripwright.query import kilometres
from tripwright.service import message_language
from tripwright.site.privacy import OWN_TRIP_BLOCKS, Policy, scan_text

GUIDE_TEXT = 36_000  # characters of guides in one question: with more, five questions cost more than a plan may
WAYS = 600  # travel times in one question
CHECKS = 30  # lines under "still to check"
SOMEWHERE = {"住处", "住宿", "住宿地", "酒店", "旅馆", "宾馆", "民宿", "公寓", "hotel", "thehotel", "yourhotel", "hostel", "accommodation",
             "youraccommodation", "lodging", "apartment", "home"}
_FREE_DAY = re.compile(r"(?:留空|空着|不排|不用排|休息|自由活动|随便逛|leave\b.{0,30}\b(?:free|empty|open)\b|"
                       r"keep\b.{0,30}\b(?:free|empty|open)\b|free\s+day|day\s+off|empty\s+day|rest\s+day)", re.I)


class Stopped(Exception):
    """The run was stopped, or its trip deleted, while it was being worked on."""


@dataclass(frozen=True)
class Trip:
    """A trip as it is now, for one step of the work. ``plan`` is without what the site planned earlier. ``requests`` and
    ``finds`` are by the id the model knows."""

    user_id: str
    ledger: str
    lang: str
    version: int
    plan: dict[str, Any]
    requests: dict[str, dict[str, Any]]
    finds: dict[str, dict[str, str]]
    finds_left_out: bool

    @property
    def cities(self) -> list[str]:
        """What the traveler named as areas; without any, the trip repeats its title there."""
        return [area for area in self.plan["areas"] if area != self.plan["title"]]

    @property
    def dates(self) -> list[str]:
        return [day["date"] for day in self.plan["days"]]

    def city(self, city: str) -> str:
        return city or (self.cities[0] if len(self.cities) == 1 else "")


class TripPlanner:
    def __init__(self, workspace: CloudTripWorkspace, guides: Guides, allowance: Allowance, runs: RunStore, places: PlaceBook) -> None:
        self.workspace, self.guides, self.allowance, self.runs, self.places = workspace, guides, allowance, runs, places
        self.service, self.store = workspace.service, workspace.store

    # --- what the pages and the API call --------------------------------------------------------------------------------------

    def start(self, user_id: str, trip_id: str, origin: Origin, *, lang: str = "zh") -> dict[str, Any]:
        """Asked again while it is under way, it is the same run."""
        with self.workspace.writing:
            ledger = self.workspace.require_trip(user_id, trip_id).ledger_key
            run = self.runs.last(ledger)
            if run is None or not run.is_open:
                if not (self.service.versions.current(ledger).get("plan") or {}).get("days"):
                    raise WorkspaceError("Trip has no days yet", code="empty_plan", status_code=400)
                self.allowance.check(user_id, PLAN)
                under_way, mine = self.runs.open_runs(), {record.ledger_key for record in self.workspace.index.list_for(user_id)}
                left = self.allowance.left(user_id)["plans_left"]
                if left is not None and sum(one.ledger in mine for one in under_way) >= left:
                    raise WorkspaceError("Another trip is being planned", code="already_planning", status_code=409)
                self.allowance.check_origin(user_id, origin, [one.origin for one in under_way])
                self.runs.begin(ledger, lang, origin)
        return self.status(user_id, trip_id)

    def stop(self, user_id: str, trip_id: str) -> dict[str, Any]:
        with self.workspace.writing:  # a plan that is being saved is saved
            if run := self.runs.last(self.workspace.require_trip(user_id, trip_id).ledger_key):
                self.give_up(run, "stopped")
        return self.status(user_id, trip_id)

    def give_up(self, run: Run, state: str, error: str = "") -> None:
        """End a run without a plan; when its plan was saved and only the note of that is missing, it is done."""
        with self.workspace.writing:
            self.runs.end(run, *(("done", "") if self._is_saved(run) else (state, error)))

    def _is_saved(self, run: Run) -> bool:
        made = f"{PLANNED}:{run.id}:"
        return any(str(version.get("idempotency_key") or "").startswith(made) for version in self.store.all("versions", run.ledger))

    def status(self, user_id: str, trip_id: str) -> dict[str, Any]:
        run = self.runs.last(self.workspace.require_trip(user_id, trip_id).ledger_key)
        return {
            "state": run.state if run else "idle", "step": run.step if run and run.state == "working" else None,
            "started": datetime.fromtimestamp(run.asked_at, UTC).isoformat(timespec="seconds") if run else None,
            "error": run.error or None if run else None, "left": self.allowance.left(user_id)["plans_left"],
        }

    def look_up(self, ledger: str, finds: Sequence[dict[str, str]]) -> None:
        """A page of a guide was read: its places are looked up now, so that nobody has to wait for them later. A place
        whose name or city fails the filter does not leave, not even for its city to be found."""
        plan = self.service.versions.current(ledger).get("plan") or {}
        cities = [area for area in plan.get("areas") or [] if area != plan.get("title")]
        names = [(find["name"], find["city"] or (cities[0] if len(cities) == 1 else "")) for find in finds if _is_place(find)]
        self.places.want(name for name in names if query_allowed(*name))

    # --- what the steps need ----------------------------------------------------------------------------------------------------

    def read(self, run: Run, items: Sequence[str] = ()) -> Trip:
        """``items``: the requests in the order the model was told them, if it was."""
        record = self.workspace.index.by_ledger(run.ledger)
        if record is None:
            raise Stopped
        with self.store.transaction():
            current, requests = self.service.versions.current(run.ledger), self.workspace.requests_in_force(run.ledger)
        by_id = {item["id"]: item for item in requests}
        order = [*items, *(one for one in by_id if one not in items)]
        said = " ".join(str(item.get("text") or "") for item in requests)
        lang = message_language(said) if said.strip() else run.lang
        finds, size = {}, 0
        every = self.guides.lookup(record.user_id, record.trip_id, language=lang)
        for find in every:
            size += len(find["text"]) + len(find["name"])
            if size <= GUIDE_TEXT:
                finds[find["id"]] = find
        return Trip(user_id=record.user_id, ledger=run.ledger, lang=lang, version=int(current.get("number") or 0),
                    plan=days.without_site_made(current["plan"]), requests={f"r{n}": by_id[one] for n, one in enumerate(order, 1) if one in by_id},
                    finds=finds, finds_left_out=len(finds) < len(every))

    def names(self, trip: Trip, needs: Needs, plan: Plan | None = None) -> list[tuple[str, str]]:
        """Every place the step has to know the position of, with its city."""
        named = [("", city) for city in trip.cities] + [(ticket.place, trip.city(ticket.city)) for ticket in needs.tickets]
        if plan is None:
            return named + [(find["name"], trip.city(find["city"])) for find in trip.finds.values()
                            if _is_place(find) and query_allowed(find["name"], trip.city(find["city"]))]
        return named + [(stop.place, trip.city(stop.city)) for day in plan.days for stop in day.stops if stop.place]

    def material(self, trip: Trip, needs: Needs | None = None, *, minutes: bool = False) -> dict[str, Any]:
        """What the model sees of a trip. The privacy page describes this; change both together."""
        shown = change_model.trip_for_model(trip.plan, [])
        body = {
            "language": "Chinese" if trip.lang == "zh" else "English",
            "trip": {"title": trip.plan["title"], "cities": trip.cities, "people": shown.get("people", []),
                     "days": [{"date": day, "weekday": f"{date.fromisoformat(day):%A}"} for day in trip.dates]},
            "requests": [{"id": label, "text": item["text"], **({"day": scope["start"]} if (scope := item.get("scope") or {}).get("start")
                                                               and scope.get("start") == scope.get("end") else {})} for label, item in trip.requests.items()],
        }
        if kept := [{"date": day["date"], **stop} for day in shown["days"] for stop in day["stops"]]:
            body["kept"] = kept
        if needs is not None:
            body |= {"needs": needs.model_dump(), "uploads": [{key: find[key] for key in ("id", "name", "city", "kind", "text")} for find in trip.finds.values()]}
        if minutes:
            body["minutes"] = self._minutes(trip, needs or Needs())
        return body

    def _minutes(self, trip: Trip, needs: Needs) -> dict[str, dict[str, int]]:
        """From each place to the nearest others in its city; from where a ticket has to be used, to more of them."""
        at = {name or city: spot.at for name, city in self.names(trip, needs) if name and (spot := self.places.look(name, city)).at}
        booked, near = {ticket.place for ticket in needs.tickets}, {}
        fewest = min(10, max(3, WAYS // max(1, len(at))))
        for one, here in at.items():
            ways = sorted((minutes_between(here, there), other) for other, there in at.items()
                          if other != one and kilometres(here, there) <= SAME_CITY_KM)
            near[one] = {other: minutes for minutes, other in ways[:2 * fewest if one in booked else fewest]}
        return near

    # --- judging and saving -------------------------------------------------------------------------------------------------------

    def problems(self, run: Run, trip: Trip, needs: Needs, plan: Plan) -> list[Problem]:
        """What the program finds, and what the engine says to it: everything the engine writes on the way is rolled back."""
        kept = {day["date"]: days.kept_lines(trip.plan, day) for day in trip.plan["days"]}
        composed = self._composed(trip, needs, plan)
        missing = checks.missing_days(composed.days, trip.dates, kept, _free_days_for(trip))
        found = checks.problems(plan, trip.dates, kept, needs, trip.finds, self._spots(trip), self._ticket_at(trip), self._cites(trip),
                                missing=missing)
        try:
            with self.workspace.writing, self.store.preview():
                self._propose(run, trip, composed, [])
        except Refused as refused:
            found.append(Problem("refused", {"why": str(refused)}))
        return found

    def missing_days(self, trip: Trip, needs: Needs, plan: Plan) -> list[str]:
        """Days the traveler wanted filled that the plan still leaves empty, judged by the plan that will be saved."""
        kept = {day["date"]: days.kept_lines(trip.plan, day) for day in trip.plan["days"]}
        return checks.missing_days(self._composed(trip, needs, plan).days, trip.dates, kept, _free_days_for(trip))

    def save(self, run: Run, items: Sequence[str], needs: Needs, plan: Plan, found: Sequence[Problem], *, counted: bool = True) -> None:
        """The plan as a new version, once. ``found``: what is still wrong with it. ``Refused`` when the trip was changed
        meanwhile and the engine does not take the plan any more. ``counted``: False when a day the traveler wanted was
        still not planned, so this use is kept."""
        with self.workspace.writing:
            if (now := self.runs.last(run.ledger)) is None or now.id != run.id or not now.is_open:
                raise Stopped
            record = self.workspace.index.by_ledger(run.ledger)
            if record is None:
                raise Stopped
            if self.allowance.auth.get_user(record.user_id) is None:
                self.runs.end(run, "done")  # the account is gone: save nothing and count nothing
                return
            if not self._is_saved(run):
                trip = self.read(run, items)
                composed = self._composed(trip, needs, plan)
                with all_or_nothing(self.store):
                    proposal = self._propose(run, trip, composed, self._to_check(trip, needs, plan, composed, found))
                    handle_commit(self.service, run.ledger, proposal["draft_id"], f"{PLANNED}:{run.id}:{trip.version}", accept_unverified=True)
                    if counted:
                        self.allowance.take(trip.user_id, PLAN, run.id, run.origin)
            self.runs.end(run, "done")

    def _propose(self, run: Run, trip: Trip, composed: days.Composed, to_check: list[str]) -> dict[str, Any]:
        turn, _ = receive(self.service, trip.ledger, word("planned", trip.lang), [], f"{PLANNED}:{run.id}")
        why = word("planned.why", trip.lang)
        earlier = [version for version in self.store.all("versions", trip.ledger) if str(version.get("idempotency_key") or "").startswith(f"{PLANNED}:")]
        closed = self.workspace.checks_closed(trip.ledger, earlier, why)
        changes = {"why": why, **({"pending_checks": to_check} if to_check else {}), **({"resolve_pending": closed} if closed else {})}
        try:
            proposal = handle_propose(self.service, trip.ledger, ctx_id=turn["ctx_id"], base_version=trip.version, days=composed.days,
                                      places=composed.places or None, changes=changes, usages=composed.usages or None)
        except ValueError as error:
            raise Refused(str(error), [{"code": "other", "about": ""}]) from None
        if not proposal.get("draft_id") or proposal.get("refusals") or proposal.get("status") == "rejected":
            raise why_refused(proposal, trip.plan, composed.days, list(trip.requests.values()))
        return proposal

    def _composed(self, trip: Trip, needs: Needs, plan: Plan) -> days.Composed:
        spots = self._spots(trip)
        return days.composed(trip.plan, plan, tickets=needs.tickets, items=trip.requests, finds=trip.finds, where=lambda stop: spots(stop).at, cites=self._cites(trip),
                             city_at=lambda city: self.places.look("", city).at, plan_name=word("plan", trip.lang))

    def _to_check(self, trip: Trip, needs: Needs, plan: Plan, composed: days.Composed, found: Sequence[Problem]) -> list[str]:
        """What nobody has made sure of, for the traveler to look at before they go."""
        lines = [line for problem in found if (line := problem.for_traveler(trip.lang))]
        lines += [word("planned.no_room", trip.lang, day=day_label(day, trip.lang), names=name) for day, name in composed.left_out]
        lines += [word("planned.no_arrival", trip.lang, day=day_label(ticket.date, trip.lang), start=ticket.time, what=ticket.what or ticket.place)
                  for ticket in needs.tickets if ticket.mode in days.RIDES and ticket.ready_minutes > 0 and not ticket.until and ticket.date in trip.dates]
        lines += [word("planned.not_sent", trip.lang, what=item["text"]) for item in trip.requests.values() if change_model.is_private(item["text"])]
        lines += [word("planned.not_looked_up", trip.lang, what=" / ".join(part for part in (find["name"], trip.city(find["city"])) if part))
                  for find in trip.finds.values() if _is_place(find) and not query_allowed(find["name"], trip.city(find["city"]))]
        if composed.not_on_map:
            lines.append(word("planned.off_map", trip.lang, names=("、" if trip.lang == "zh" else ", ").join(composed.not_on_map)))
        if trip.finds_left_out:
            lines.append(word("planned.many_guides", trip.lang, n=len(trip.finds)))
        if unread := self.guides.unread(trip.ledger):
            lines.append(word("planned.unread", trip.lang, n=unread))
        return list(dict.fromkeys(line[:300] for line in [*lines, *plan.unchecked] if line))[:CHECKS]

    def _spots(self, trip: Trip) -> Callable[[Stop], Spot]:
        def spot(stop: Stop) -> Spot:
            if not stop.place:
                return Spot("unknown")
            found = self.places.look(stop.place, trip.city(stop.city))
            for source in stop.sources if found.at is None else ():
                find = trip.finds.get(source)
                if find and any(name in bare(stop.place) for name in spellings(find)):
                    if (known := self.places.look(find["name"], trip.city(find["city"]))).at:
                        return known
            return found
        return spot

    def _cites(self, trip: Trip) -> Callable[[Stop, str], bool]:
        spots = self._spots(trip)

        def cites(stop: Stop, source: str) -> bool:
            find = trip.finds[source]
            return checks.is_about(find, stop, self.places.look(find["name"], trip.city(find["city"])).at, spots(stop).at)
        return cites

    def _ticket_at(self, trip: Trip) -> Callable[[Ticket], Where | None]:
        return lambda ticket: self.places.look(ticket.place, trip.city(ticket.city)).at if ticket.place else None

    # --- time and deletion ----------------------------------------------------------------------------------------------------------

    def expire(self) -> None:
        self.runs.expire()
        self.places.expire()

    def erase(self, ledger: str) -> None:
        self.runs.erase(ledger)


def _is_place(find: dict[str, str]) -> bool:
    """Whether this find is a place to look up at all; the map services may still be refused after the query filter."""
    return find["kind"] != "tip"


def _free_days_for(trip: Trip) -> list[str]:
    free: set[str] = set()
    for item in trip.requests.values():
        text = str(item.get("text") or "")
        if not _FREE_DAY.search(text):
            continue
        scope = item.get("scope") or {}
        start, end = scope.get("start"), scope.get("end")
        if start and end and start in trip.dates and end in trip.dates:
            free.update(date for date in trip.dates if start <= date <= end)
        else:
            free.update(date for date in trip.dates if date in text)
    return sorted(free)


def _free_days(trip: Trip) -> list[str]:
    return _free_days_for(trip)


def storable(plan: Plan, cities: Sequence[str] = ()) -> Plan:
    """The plan without the lines a trip does not take: what looks like a password or a card number, copied from somewhere.
    "The hotel" is no place as long as nobody has said which one; the map would find some other."""
    def place(name: str) -> str:
        word = bare(name)
        for city in map(bare, cities):
            word = word.replace(city, "")
        return "" if word in SOMEWHERE else name

    def kept(text: str) -> str:
        text = "".join(character for character in text if character == "\n" or ord(character) >= 32 and not 0xD800 <= ord(character) < 0xE000)
        return "" if scan_text(text, Policy(blocks=OWN_TRIP_BLOCKS)) else text

    return plan.model_copy(update={
        "days": [day.model_copy(update={"title": kept(day.title), "stops": [
            stop.model_copy(update={"place": place(kept(stop.place)), **{name: kept(getattr(stop, name)) for name in ("city", "text", "why")}})
            for stop in day.stops]}) for day in plan.days],
        "unchecked": [line for line in map(kept, plan.unchecked) if line]})
