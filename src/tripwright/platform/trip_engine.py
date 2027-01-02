"""The trip engine as the hosted site runs it: one service, many travelers, every trip under its own ledger key.

The engine already knows how to list trips, refuse a plan that belongs to another one, and carry lasting preferences into
a new one; a personal copy reads all that from its trip repository. Here it comes from the ownership index instead. The
key a call works under is chosen before the engine sees the call (trip_mcp.py), so nothing here switches trips.
"""
from __future__ import annotations

from typing import Any

from tripwright import recall, trips
from tripwright.events import GUIDE
from tripwright.platform.trip_index import FIRST_TRIP, TRIP_ID, CloudTripIndex, TripRecord
from tripwright.ports.storage import StoragePort
from tripwright.query import QueryRouter
from tripwright.repo import files as repo_files, memory
from tripwright.service import Tripwright, message_language

READS_A_PLAN = ("current", "plan", "day", "history")
NOTHING_SAVED = (
    "There is no saved trip yet, so there is nothing to read. Ask the user where and when they want to go, then save it: "
    "turn with their words, propose with base_version=0 and a plan shaped like state(view='blank'), then commit. "
    "It then also shows on the website."
)
NO_PLAN_HERE = (
    "This trip has no saved plan yet. Continue it with turn, propose (base_version=0, a plan shaped like "
    "state(view='blank') whose id is this trip's id) and commit, or go on with another one listed in state(view='trips') "
    "by calling turn(trip='<id>')."
)
SAY_THE_TRIP = {
    "zh": "同一个应用里可能同时开着几段对话。这段对话里每次调 turn 都带上 trip=\"{trip}\"，就不会记到别的行程里。",
    "en": "Several chats can be open in one app. Pass trip=\"{trip}\" in every turn of this chat, so nothing lands in another trip.",
}


ID_RULE = "1 to 48 ASCII letters, digits, '.', '_' or '-', starting with a letter or digit"


class TravelerTrips(Tripwright):
    def __init__(self, store: StoragePort, index: CloudTripIndex, *, query_router: QueryRouter | None = None) -> None:
        super().__init__(store, repository=None, query_router=query_router)
        self.index = index

    def plan_of(self, record: TripRecord) -> dict[str, Any]:
        return self.versions.current(record.ledger_key)["plan"] or {}

    def unnamed(self, record: TripRecord) -> bool:
        """Started by talking, and no plan has given it a name yet."""
        return record.trip_id == FIRST_TRIP and not self.plan_of(record)

    def listed(self, user_id: str) -> list[TripRecord]:
        return [record for record in self.index.list_for(user_id) if not self.unnamed(record)]

    def holding(self, user_id: str, tables: tuple[str, ...], record_id: str) -> TripRecord | None:
        """The traveler's trip that has this record."""
        return next((record for record in self.index.list_for(user_id)
                     if any(self._has(table, record.ledger_key, record_id) for table in tables)), None)

    def many_trips(self) -> bool:
        return True

    def current_trip(self, owner: str) -> str | None:
        record = self.index.by_ledger(owner)
        return record.trip_id if record is not None and not self.unnamed(record) else None

    def _trips(self, owner: str) -> list[dict]:
        here = self.index.by_ledger(owner)
        if here is None:
            return []
        return trips.in_order([trips.entry(record.trip_id, self.plan_of(record), current=record.ledger_key == owner)
                               for record in self.listed(here.user_id)])

    def earlier_trips(self, owner: str) -> dict | None:
        """The lasting entries and companions of the traveler's other trips, for a trip that receives its first message."""
        here = self.index.by_ledger(owner)
        if here is None or self.store.all("events", owner):
            return None
        files: dict[str, str] = {}
        for record in sorted(self.index.list_for(here.user_id), key=lambda record: record.created_at):
            if record.ledger_key != owner:
                tables = {name: self.store.all(name, record.ledger_key) for name in ("events", "items", "versions", "profiles")}
                files.update(repo_files.profile_files(tables, trip=record.trip_id, existing=files, raw={}))
        return dict(new=True, profile=memory.profile_entries(files))

    def rename_stored(self, record: TripRecord, trip_id: str, slugs: dict[str, str]) -> None:
        """Give what is stored about a trip its new ID: the plan's own, and the trip each page belongs to. ``slugs`` are the
        pages whose address holds the ID. Doing it again changes nothing."""
        old = record.trip_id

        def plan(row: dict) -> dict:
            return {**row, "plan": {**row["plan"], "id": trip_id}} if (row.get("plan") or {}).get("id") == old else row

        def page(row: dict) -> dict:
            if row.get("trip_id") != old or not str(row["id"]).startswith("cv"):
                return row
            slug = slugs.get(row.get("slug"), row.get("slug"))
            kind, *middle = str(row["id"]).split(":")[:-1]
            return {**row, "trip_id": trip_id, "slug": slug, "id": ":".join([kind, trip_id, *middle[1:], str(slug)])}

        ledger = record.ledger_key
        with self.store.transaction():
            self.store.replace(ledger, {
                "versions": [plan(row) for row in self.store.all("versions", ledger)],
                "drafts": [plan(row) for row in self.store.all("drafts", ledger)],
                "canvases": [page(row) for row in self.store.all("canvases", ledger)],
            })

    # --- pages of uploaded guides -------------------------------------------------------

    def keep_guide_page(self, owner: str, page: str, texts: dict[str, str], *, edited: bool = False) -> None:
        """Store what one page says where every message is stored, so ``query(kind="saved")`` finds it in any app. ``texts``
        maps the reference of each piece (``recall.guide_ref``) to its words. What was stored of this page before goes.

        Not through ``turn``: that also prepares an answer, which nobody reads here. It took a tenth of a second a page,
        with the store locked, and left a context behind that every later message had to read."""
        nature = "user_verbatim" if edited else "screenshot_extraction"
        with self.store.transaction():
            self.forget_guide_pages(owner, {page})
            for ref, text in texts.items():
                self.events.receive(owner, text, nature=nature, channel=GUIDE, native_ref=ref)

    def forget_guide_pages(self, owner: str, pages: set[str]) -> None:
        """Take the words of these pages out of the trip. A record an app took from one of them stays, as its own words; the
        message it names then stays too, without its text."""
        with self.store.transaction():
            cited = {(record.get("source") or {}).get("event") for table in ("items", "facts", "decisions", "pending_checks", "undecided")
                     for record in self.store.all(table, owner)}
            before, kept = self.store.all("events", owner), []
            for event in before:
                ref = recall.GUIDE_REF.match((event.get("received") or {}).get("native_ref") or "")
                if ref is None or ref[1] not in pages or (event.get("received") or {}).get("channel") != GUIDE:
                    kept.append(event)
                elif event["id"] in cited:
                    kept.append({**event, "received": {**event["received"], "text": ""}, "receipt": {**event["receipt"], "received_text": ""}})
            if kept != before:
                self.store.replace(owner, {"events": kept})
                recall.forget_texts()

    # --- tools --------------------------------------------------------------------------

    def turn(self, owner: str, text: str, *args, new_trip: str | None = None, trip: str | None = None, **kwargs) -> dict:
        record, asked = self.index.by_ledger(owner), trip or new_trip
        if trip and new_trip and trip != new_trip:
            raise ValueError("Pass either trip or new_trip, not two different trip IDs")
        if asked and not TRIP_ID.fullmatch(asked):
            raise ValueError(f"Trip ID {asked!r} cannot be used: {ID_RULE}, for example vienna-2031-05")
        if asked and (record is None or record.trip_id != asked):
            raise ValueError(f"This connection only opens trip {record and record.trip_id!r} (its address ends in ?trip=...); "
                             "connect without that ending to work on other trips")
        answer, here = super().turn(owner, text, *args, **kwargs), self.current_trip(owner)
        if len(answer.get("trips") or []) > 1 and here:
            language = "en" if message_language(text) == "en" else "zh"
            answer = {"next": answer.pop("next"), "this_trip": SAY_THE_TRIP[language].format(trip=here), **answer}
        return answer

    def _preflight_repo_destination(self, owner: str, arguments: dict, *, first_trip: str | None = None) -> None:
        plan, here = arguments.get("plan"), self.index.by_ledger(owner)
        wanted = plan.get("id") if isinstance(plan, dict) else None
        if here is not None and wanted is not None and self.unnamed(here) and not self._free(here, wanted):
            raise ValueError(f"plan.id {wanted!r} cannot be used: {ID_RULE}, and not the id of another trip in state(view='trips')")
        super()._preflight_repo_destination(owner, arguments, first_trip=first_trip)

    def _free(self, here: TripRecord, name: Any) -> bool:
        if not isinstance(name, str) or not TRIP_ID.fullmatch(name):
            return False
        return name == here.trip_id or self.index.get(here.user_id, name) is None

    def commit(self, owner: str, draft_id: str, *args, **kwargs) -> dict:
        """A trip started by talking takes the ID of its first plan when that plan is saved, not before."""
        here, name = self.index.by_ledger(owner), None
        if here is not None and self.unnamed(here) and self._has("drafts", owner, draft_id):
            name = (self.store.get("drafts", owner, draft_id).get("plan") or {}).get("id")
        named = self.index.rename(here, name) if name and name != here.trip_id else None
        try:
            saved = super().commit(owner, draft_id, *args, **kwargs)
        except BaseException:
            if named is not None:
                self.index.rename(named, here.trip_id)
            raise
        self.index.saved(owner, (saved.get("plan") or {}).get("title"))
        return saved

    def state(self, owner: str, view: str = "current", *args, **kwargs) -> dict:
        missing = not self.versions.current(owner)["plan"] if view in READS_A_PLAN else view == "trips" and not self._trips(owner)
        if not missing:
            return super().state(owner, view, *args, **kwargs)
        try:
            found = super().state(owner, view, *args, **kwargs)
        except ValueError:
            found = {}  # a day of a plan that does not exist
        return {"next_step": self._what_first(owner), **found}

    def explain(self, owner: str, record_id: str | None = None, version: int | None = None) -> dict:
        if record_id is None and not self.versions.current(owner)["plan"]:
            return {"next_step": self._what_first(owner)}
        return super().explain(owner, record_id, version)

    def _what_first(self, owner: str) -> str:
        return NO_PLAN_HERE if self._trips(owner) else NOTHING_SAVED
