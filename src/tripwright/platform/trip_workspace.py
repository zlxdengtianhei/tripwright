"""A signed-in traveler's trips as the website and its API use them: make one, read it, change it, show its pages.

Every trip belongs to one account (``require_trip`` is the only way in) and lives in the same engine an AI app reaches
through ``trip_mcp``, so both see the same versions and the same history. ``trip_index`` knows who owns which trip,
``trip_engine`` runs the engine for many travelers.
"""
from __future__ import annotations

import copy
import logging
import re
import secrets
import threading
import traceback
from collections.abc import Iterable, Iterator
from datetime import date, timedelta
from contextlib import contextmanager
from pathlib import Path
from typing import Any

from tripwright.genui.bridge import handle_commit, handle_propose, handle_turn
from tripwright.genui.compiler import CompiledPage, compile_pagedoc
from tripwright.genui.guard import GuardResult, PriceLedger
from tripwright.platform import day_slots
from tripwright.platform.adopted_replies import adopt_reply
from tripwright.platform.copy_bridge import CopyBridge
from tripwright.platform.copy_bridge_store import PendingImportRecord
from tripwright.platform.pages.text import day_label
from tripwright.platform.place_time import time_zone_of
from tripwright.platform.planner.places import clean_place_name
from tripwright.platform.trip_engine import TravelerTrips
from tripwright.platform.trip_index import TRIP_ID, CloudTripIndex, NameTaken, TripRecord
from tripwright.platform.typed_requests import as_items, receive
from tripwright.ports.storage import StoragePort
from tripwright.query import QueryRouter
from tripwright.site.islands import render_canvas_pages
from tripwright.site.privacy import OWN_TRIP_BLOCKS, PUBLIC_BLOCKS, Policy, scan_text
from tripwright.storage import Erased

log = logging.getLogger("tripwright.trip_workspace")
LINE, LINES = 1000, 20  # characters in one line of text, requests with a new trip
_SLUG_RE = re.compile(r"^[a-z0-9][a-z0-9-]{0,39}$")


def _safe_slug(text: str, fallback: str = "trip") -> str:
    cleaned = re.sub(r"[^a-z0-9]+", "-", (text or "").lower()).strip("-")
    cleaned = re.sub(r"-{2,}", "-", cleaned)[:28].strip("-")
    suffix = secrets.token_hex(3)
    return f"{cleaned or fallback}-{suffix}"


# What the service itself writes into a trip, as (Chinese, English). The traveler's own words are never translated.
_WORDS = {
    "traveler": ("我", "Me"),
    "plan": ("主方案", "Main plan"),
    "created": ("新建行程：{title}（{start} 至 {end}）", "New trip: {title} ({start} to {end})"),
    "keep": ("这一趟也照用：{what}", "This holds on this trip too: {what}"),
    "leave": ("这一趟先不用：{what}", "Not on this trip: {what}"),
    "removed": ("去掉这条安排：{what}", "Remove this from the plan: {what}"),
    "undo": ("在网站上切回第 {n} 版。", "Switched on the website back to version {n}."),
    "switch": ("在网站上切换到第 {n} 版。", "Switched on the website to version {n}."),
    "planned": ("在网站上点了“排行程”。", "Asked the website to plan this trip."),
    "planned.why": ("网站照要求和攻略排好了整趟行程", "The website planned the whole trip from the requests and the guides"),
    "planned.off_map": ("没在地图上查到这些地方，去之前核一下位置：{names}", "Not found on the map; check where they are before you go: {names}"),
    "planned.no_room": ("{day}：时间排不下，没放进去：{names}", "{day}: left out, because there was no room: {names}"),
    "planned.no_arrival": ("{day} {start} 的“{what}”没有说几点到，行程里写的到达时间是估的。",
                           "{day} {start}, “{what}”: you did not say when it arrives, so the time in the plan is a guess."),
    "planned.not_sent": ("这条要求像是带着密码、卡号或订单号，没有发给模型，也没照它排：{what}",
                         "This request looks like it holds a password, a card or a booking number. It was not sent to the model, and the plan does not follow it: {what}"),
    "planned.not_looked_up": ("攻略里的这条像是带着门禁码、电话、邮箱、网址或订单号，太长或像一句话，没有发给地图查：{what}",
                              "This guide entry looks like it holds a door code, phone, email, web address or booking number, is too long or reads like a sentence. It was not looked up on the map: {what}"),
    "planned.many_guides": ("攻略太多，这次只看了前 {n} 条", "There are too many guides; only the first {n} entries were read this time"),
    "planned.unread": ("排的时候还有 {n} 页攻略没读完，没用上", "{n} pages of the guides had not been read yet and were not used"),
    "schedule": ("每日行程", "Day by day"),
    "schedule.summary": ("和当前这一版行程一致。", "Matches the current version of the trip."),
    "column.area": ("地区", "Area"),
    "column.theme": ("主题", "Theme"),
    "column.detail": ("安排", "Plan"),
    "open": ("还没有安排", "Nothing planned yet"),
    "evidence": ("要求与出处", "Requests and sources"),
    "evidence.summary": ("每条要求用在哪里，每个事实从哪里来。", "Where each request is met, and where each fact comes from."),
    "evidence.block": ("逐条对照", "Line by line"),
}


def word(key: str, lang: str, **values: Any) -> str:
    return _WORDS[key][0 if lang == "zh" else 1].format(**values)


def _both(key: str) -> dict[str, str]:
    return dict(zip(("zh", "en"), _WORDS[key], strict=True))


def _page_slug(trip_id: str, page: str) -> str:
    """Address of one of the trip's own pages: at most 32 characters, keeping the unique end of the trip id."""
    return f"{re.sub('[^a-z0-9]+', '-', trip_id)[-(31 - len(page)):].strip('-')}-{page}"


class WorkspaceError(ValueError):
    """``facts`` fill in the sentence the page shows for ``code`` (pages/text.py)."""

    def __init__(self, message: str, *, code: str, status_code: int, facts: dict[str, Any] | None = None) -> None:
        super().__init__(message)
        self.code = code
        self.status_code = status_code
        self.facts = facts or {}


@contextmanager
def all_or_nothing(store: StoragePort) -> Iterator[None]:
    """One change: saved as a whole, or refused with a reason and nothing of it kept, not even the message. Only the change
    belongs inside: what fails after it is saved must not be reported as "not saved"."""
    try:
        with store.transaction():
            yield
    except WorkspaceError:
        raise
    except Erased as error:
        raise WorkspaceError("Trip not found", code="trip_not_found", status_code=404) from error
    except ValueError as error:
        if "chain:" in str(error):  # the engine's name for lines of one day that do not fit after each other
            raise WorkspaceError("Something is already planned at that time. Nothing was changed.", code="time_taken",
                                 status_code=422) from error
        raise WorkspaceError(f"This does not fit what is already settled in the trip, so nothing was changed. {error}",
                             code="refused", status_code=422) from error


def acceptable(texts: list[str]) -> None:
    """Refuse what a trip does not take. ``texts`` are the lines as typed."""
    if any(len(text) > LINE for text in texts):
        raise WorkspaceError(f"A line has at most {LINE} characters", code="too_long", status_code=422)
    if any(ord(character) < 32 and character not in "\n\t" or 0xD800 <= ord(character) < 0xE000 for text in texts for character in text):
        raise WorkspaceError("The text holds characters that cannot be stored", code="unreadable", status_code=422)
    if scan_text("\n".join(texts), Policy(blocks=OWN_TRIP_BLOCKS)):
        raise WorkspaceError("Input blocked by privacy policy", code="privacy_blocked", status_code=422)


def _where(error: Exception) -> str:
    """Kind and place of a failure, without its message: that may quote the traveler."""
    codes = sorted({refusal.code for refusal in getattr(error, "refusals", [])})
    last = traceback.extract_tb(error.__traceback__)[-1]
    return f"{type(error).__name__}{codes or ''} at {Path(last.filename).name}:{last.lineno}"


def _date_range(start_str: str, end_str: str) -> list[str]:
    try:
        s = date.fromisoformat(start_str)
        e = date.fromisoformat(end_str)
    except ValueError:
        raise WorkspaceError("start and end must be YYYY-MM-DD", code="invalid_dates", status_code=400) from None
    if e < s:
        raise WorkspaceError("end date cannot be earlier than start date", code="invalid_dates", status_code=400)
    if (e - s).days > 30:
        raise WorkspaceError("trip span cannot exceed 31 days in local workspace mode", code="invalid_dates", status_code=400)
    return [(s + timedelta(days=i)).isoformat() for i in range((e - s).days + 1)]


def _build_initial_plan(
    *,
    trip_id: str,
    title: str,
    start: str,
    end: str,
    areas: list[str],
    traveler_name: str,
    initial_note: str,
    lang: str,
    timezone: str,
) -> dict[str, Any]:
    """An empty plan. A day must have a title and an area: until the traveler gives one, they repeat the date and the
    trip's name, which read the same in every language."""
    clean_areas = [a.strip() for a in areas if isinstance(a, str) and a.strip()] or [title]
    note = initial_note.strip()
    first = [{"id": "d1b1", "start": "09:30", "end": "12:00", "kind": "visit", "text": note}] if note else []
    days = [
        {
            "date": day,
            "title": day,
            "area": clean_areas[0],
            "notes": None,
            "plans": [{"id": f"P{number}", "name": word("plan", lang), "note": None,
                       "tracks": [{"subject": ["p1"], "blocks": first if number == 1 else []}]}],
            "anchors": [],
        }
        for number, day in enumerate(_date_range(start, end), 1)
    ]
    return {
        "id": trip_id,
        "title": title,
        "start": start,
        "end": end,
        "timezone": timezone,
        "areas": clean_areas,
        "people": [{"id": "p1", "name": traveler_name.strip() or word("traveler", lang)}],
        "default_pace": "relaxed",
        "budgets": {},
        "places": [],
        "bookings": [],
        "days": days,
    }


def _schedule_canvas_doc(trip_id: str, plan: dict[str, Any]) -> dict[str, Any]:
    def given(value: Any, placeholder: Any) -> str:
        return "—" if not value or value == placeholder else " ".join(str(value).split())

    rows = []
    for i, day in enumerate(plan.get("days") or []):
        blocks = []
        for p in (day.get("plans") or [])[:1]:
            for tr in p.get("tracks") or []:
                for blk in tr.get("blocks") or []:
                    st = blk.get("start") or ""
                    txt = " ".join(str(blk.get("text") or "").split())
                    if txt:
                        blocks.append(f"{st} {txt}".strip())
        rows.append(
            {
                "id": f"row{i}",
                "label": {lang: day_label(day.get("date"), lang) or f"Day {i + 1}" for lang in ("zh", "en")},
                "cells": {
                    "area": given(day.get("area"), plan.get("title")),
                    "theme": given(day.get("title"), day.get("date")),
                    "detail": " → ".join(blocks) or {"text": _both("open")},
                },
            }
        )
    columns = [key for key in ("area", "theme", "detail") if any(row["cells"][key] != "—" for row in rows)]
    for row in rows:
        row["cells"] = {key: row["cells"][key] for key in columns}
    return {
        "slug": _page_slug(trip_id, "schedule"),
        "kind": "topic",
        "title": _both("schedule"),
        "summary": _both("schedule.summary"),
        "pin_nav": True,
        "blocks": [
            {
                "type": "comparison_table",
                "title": str(plan.get("title") or "—"),
                "columns": [{"key": key, "label": _both(f"column.{key}")} for key in columns],
                "rows": rows,
            }
        ],
    }


def _minutes(clock: str) -> int:
    match = re.fullmatch(r"([01]?\d|2[0-3]):([0-5]\d)", clock)
    if match is None:
        raise WorkspaceError("block_start must be HH:MM", code="invalid_time", status_code=400)
    return int(match[1]) * 60 + int(match[2])


def _target_day(plan: dict[str, Any], day_date: str | None) -> dict[str, Any]:
    days = plan.get("days") or []
    if not days:
        raise WorkspaceError("Trip has no days to edit", code="empty_plan", status_code=400)
    if day_date:
        for day in days:
            if day.get("date") == day_date:
                return day
        raise WorkspaceError(f"Unknown day_date: {day_date}", code="invalid_day", status_code=400)
    return days[0]


def _room_for(plan: dict[str, Any], day: dict[str, Any], people: list[str], start: str | None) -> tuple[int, int]:
    """From when to when a new line goes. Without a time it takes the free one nearest to the early afternoon."""
    taken = day_slots.lines(plan, day, people)
    if not start:
        if not (free := day_slots.free_starts(taken)):
            raise WorkspaceError("The day has no room for another line. Nothing was changed.", code="day_full", status_code=422)
        begins = day_slots.nearest(free, day_slots.AFTERNOON)
        return begins, day_slots.end_of(taken, begins)
    begins = _minutes(start)
    if begins >= day_slots.LAST_MINUTE:
        raise WorkspaceError("block_start is too late in the day", code="invalid_time", status_code=400)
    try:
        return begins, day_slots.end_of(taken, begins)
    except day_slots.Taken as clash:
        free = [day_slots.clock(minutes) for minutes in day_slots.either_side(day_slots.free_starts(taken), begins)]
        raise WorkspaceError(f"{clash.line.when} is taken. Nothing was changed.", code="time_taken", status_code=422,
                             facts={"when": clash.line.when, "what": clash.line.what, "free": free}) from None


def _with_block(plan: dict[str, Any], day: dict[str, Any], *, text: str, start: str | None, lang: str, place: str = "") -> dict[str, Any]:
    """The day with the traveler's sentence added as written, in time order. No model reads it."""
    day = copy.deepcopy(day)
    if not day.get("plans"):
        day["plans"] = [{"id": "P1", "name": word("plan", lang), "note": None, "tracks": []}]
    tracks = day["plans"][0].get("tracks") or [{"subject": ["p1"], "blocks": []}]
    day["plans"][0]["tracks"] = tracks
    begins, ends = _room_for(plan, day, tracks[0].get("subject") or [], start)
    tracks[0]["blocks"] = sorted(
        [*(tracks[0].get("blocks") or []), {
            "id": f"add{secrets.token_hex(3)}", "start": day_slots.clock(begins), "end": day_slots.clock(ends),
            "kind": "visit", "text": text, **({"place": place} if place else {}),
        }],
        key=lambda block: str(block.get("start") or ""),
    )
    return day


def _without_block(plan: dict[str, Any], block_id: str) -> tuple[dict[str, Any], str]:
    """The day that held the block, without it, and what the block said."""
    for day in copy.deepcopy(plan.get("days") or []):
        holders = [(day, "anchors"), *((track, "blocks") for option in (day.get("plans") or [])[:1] for track in option.get("tracks") or [])]
        for holder, name in holders:
            for entry in holder.get(name) or []:
                if entry.get("id") == block_id:
                    holder[name].remove(entry)
                    return day, str(entry.get("text") or entry.get("place") or block_id)
    raise WorkspaceError("Unknown block", code="invalid_block", status_code=400)


class CloudTripWorkspace:
    """Owner-isolated cloud workspace backed directly by the core 7-tool Tripwright engine."""

    def __init__(self, store: StoragePort, index: CloudTripIndex, *, query_router: QueryRouter | None = None) -> None:
        self.store = store
        self.index = index
        self.service = TravelerTrips(store, index, query_router=query_router)
        # Two changes of one trip must wait for each other. One lock per trip was measured and saves no time: the store
        # has one connection, and a change holds its transaction from the message to the saved version.
        self.writing = threading.RLock()

    def _tenant_key(self, user_id: str, trip_id: str) -> str:
        """The ledger key of a trip this account owns."""
        return self.require_trip(user_id, trip_id).ledger_key

    def require_trip(self, user_id: str, trip_id: str) -> TripRecord:
        if not TRIP_ID.fullmatch(trip_id or ""):
            raise WorkspaceError("Invalid trip_id", code="invalid_trip_id", status_code=400)
        rec = self.index.get(user_id, trip_id)
        if rec is None:
            raise WorkspaceError("Trip not found", code="trip_not_found", status_code=404)
        return rec

    def _resolve_active_trip(self, user_id: str, trip_id: str | None = None) -> TripRecord | None:
        if trip_id:
            return self.require_trip(user_id, trip_id)
        return next(iter(self.service.listed(user_id)), None)

    def list_trips(self, user_id: str) -> list[dict[str, Any]]:
        out = []
        for rec in self.service.listed(user_id):
            owner = rec.ledger_key
            cur = self.service.versions.current(owner)
            plan = cur.get("plan") or {}
            out.append(
                {
                    **rec.to_dict(),
                    "title": plan.get("title") or rec.title,
                    "start": plan.get("start"),
                    "end": plan.get("end"),
                    "areas": plan.get("areas") or [],
                    "version": cur.get("number", 0),
                    "days_count": len(plan.get("days") or []),
                }
            )
        return out

    def list_deleted_trips(self, user_id: str) -> list[dict[str, Any]]:
        """Trips this account soft-deleted: still fully stored, shown under Recently deleted on the home page."""
        out = []
        for rec in self.index.list_deleted_for(user_id):
            cur = self.service.versions.current(rec.ledger_key)
            plan = cur.get("plan") or {}
            out.append({
                **rec.to_dict(),
                "title": plan.get("title") or rec.title,
                "start": plan.get("start"),
                "end": plan.get("end"),
                "version": cur.get("number", 0),
                "days_count": len(plan.get("days") or []),
                "deleted_at": rec.deleted_at,
            })
        return out

    def soft_delete_trip(self, user_id: str, trip_id: str) -> TripRecord:
        rec = self.require_trip(user_id, trip_id)
        self.index.soft_delete(rec)
        return rec

    def restore_trip(self, user_id: str, trip_id: str) -> dict[str, Any]:
        rec = self.index.get(user_id, trip_id, include_deleted=True)
        if rec is None:
            raise WorkspaceError("Trip not found", code="trip_not_found", status_code=404)
        if rec.deleted_at is None:
            raise WorkspaceError("Trip is not deleted", code="not_deleted", status_code=409)
        self.index.restore(rec)
        return self.get_trip_detail(user_id, trip_id)

    def create_trip(
        self,
        user_id: str,
        *,
        title: str,
        trip_id: str | None = None,
        start: str = "2027-02-08",
        end: str = "2027-02-10",
        areas: list[str] | None = None,
        traveler_name: str = "",
        initial_note: str = "",
        requirements: list[str] | None = None,
        lang: str = "zh",
    ) -> dict[str, Any]:
        clean_title = (title or "").strip()[:90]
        if not clean_title:
            raise WorkspaceError("title is required", code="invalid_title", status_code=400)
        wants = [text.strip() for text in requirements or [] if text.strip()]
        if len(wants) > LINES:
            raise WorkspaceError(f"A new trip takes at most {LINES} requests", code="too_long", status_code=422)
        acceptable([clean_title, traveler_name, initial_note or "", *wants, *(areas or [])])
        explicit_id = bool(trip_id)
        tid = trip_id.strip().lower() if trip_id else _safe_slug(clean_title, fallback="trip")
        if not TRIP_ID.fullmatch(tid):
            raise WorkspaceError("trip_id must match [a-z0-9._-]{1,48}", code="invalid_trip_id", status_code=400)
        _date_range(start, end)
        if explicit_id:
            existing = self.index.get(user_id, tid, include_deleted=True)
            if existing is not None:
                if existing.deleted_at is not None:
                    raise WorkspaceError("Trip ID is in Recently deleted; restore or delete it forever first",
                                         code="trip_in_trash", status_code=409)
                raise WorkspaceError("Trip ID already exists for this user", code="trip_exists", status_code=409)
        else:
            while self.index.get(user_id, tid, include_deleted=True) is not None:
                tid = _safe_slug(clean_title, fallback="trip")
        plan = _build_initial_plan(
            trip_id=tid,
            title=clean_title,
            start=start,
            end=end,
            areas=areas or [],
            traveler_name=traveler_name,
            initial_note=initial_note or "",
            lang=lang,
            timezone=time_zone_of(self.service, [area for area in areas or [] if area.strip()]),
        )
        try:
            record = self.index.open(user_id, tid, clean_title)
        except NameTaken:
            existing = self.index.get(user_id, tid, include_deleted=True)
            if existing is not None and existing.deleted_at is not None:
                raise WorkspaceError("Trip ID is in Recently deleted; restore or delete it forever first",
                                     code="trip_in_trash", status_code=409) from None
            raise WorkspaceError("Trip ID already exists for this user", code="trip_exists", status_code=409) from None
        owner = record.ledger_key
        try:
            with self.writing, all_or_nothing(self.store):
                # First the days, then the requests: a trip that is still empty cannot meet "we must go climbing".
                for said, asked in ((word("created", lang, title=clean_title, start=start, end=end), []), ("\n".join(wants), as_items(wants))):
                    if not said:
                        continue
                    t, items = receive(self.service, owner, said, asked)
                    p = handle_propose(self.service, owner, ctx_id=t["ctx_id"], base_version=t.get("base_version", 0),
                                       **({"changes": {"items": items}} if asked else {"plan": plan}))
                    if not p.get("draft_id") or p.get("refusals"):
                        raise WorkspaceError(f"Trip creation refused: {p.get('refusals')}", code="proposal_refused", status_code=422)
                    handle_commit(self.service, owner, p["draft_id"], accept_unverified=True)
        except BaseException:
            self.index.forget(record)
            raise
        return self.get_trip_detail(user_id, tid)

    def ai_edit_trip(
        self,
        user_id: str,
        trip_id: str,
        *,
        day_date: str | None = None,
        add_block_text: str | None = None,
        add_block_place: str | None = None,
        block_start: str | None = None,
        add_requirement: str | None = None,
        remove_block: str | None = None,
        lang: str = "zh",
    ) -> dict[str, Any]:
        """The forms: add one line to a day, record a request, or remove a line, and commit that as a new version. No model
        reads it; a sentence for the model goes to ``trip_changes``."""
        rec = self.require_trip(user_id, trip_id)
        want = (add_requirement or "").strip()
        sentence = (add_block_text or "").strip()
        raw_place = (add_block_place or "").strip()
        place = clean_place_name(raw_place)
        if not (sentence or want or remove_block):
            raise WorkspaceError("Say what to change", code="invalid_instruction", status_code=400)
        acceptable([text for text in (sentence, want, raw_place, place) if text])

        owner = self._tenant_key(user_id, rec.trip_id)
        with self.writing, all_or_nothing(self.store):
            before = self.service.versions.current(owner)
            plan = before.get("plan")
            if not plan:
                raise WorkspaceError("Trip has no committed plan yet", code="empty_plan", status_code=400)
            prev_ver = int(before.get("number") or 0)
            day = None
            place_patch = None
            said = "\n".join(filter(None, [sentence, want if want not in sentence else ""]))
            if remove_block:
                day, removed = _without_block(plan, remove_block)
                said = word("removed", lang, what=removed)
            elif sentence:
                target = _target_day(plan, day_date)
                place_id = ""
                if place:
                    existing = {str(entry.get("id")): entry for entry in plan.get("places") or []}
                    place_id = next((pid for pid, entry in existing.items() if entry.get("name_local") == place or entry.get("name") == place), place)
                    if place_id not in existing:
                        area = str(target.get("area") or next((entry for entry in plan.get("areas") or [] if entry), "") or plan.get("title") or "")
                        place_patch = {"id": place_id, "name": place, "name_local": place, "area": area}
                day = _with_block(plan, target, text=sentence, start=block_start, lang=lang, place=place_id)
            t, items = receive(self.service, owner, said, as_items([want] if want else []))
            p = handle_propose(
                self.service,
                owner,
                ctx_id=t["ctx_id"],
                base_version=t.get("base_version", prev_ver),
                days=[day] if day is not None else None,
                **(({"places": [place_patch]}) if place_patch else {}),
                changes={"items": items} if items else None,
            )
            if not p.get("draft_id") or p.get("refusals"):
                raise WorkspaceError(f"Edit refused: {p.get('refusals')}", code="proposal_refused", status_code=422)
            c = handle_commit(self.service, owner, p["draft_id"], accept_unverified=True)
            if c.get("refusals"):
                raise WorkspaceError(f"Commit refused: {c.get('refusals')}", code="commit_refused", status_code=422)
            self.index.set_active(user_id, rec.trip_id)
        detail = self.get_trip_detail(user_id, rec.trip_id)
        detail["previous_version"] = prev_ver
        detail["commit_receipt"] = {
            "version": detail["version"],
            "version_id": c.get("id") or c.get("version_id"),
            "draft_id": p["draft_id"],
        }
        return detail

    def join_accounts(self, from_user_id: str, to_user_id: str, bridge: CopyBridge) -> int:
        """Move everything one account has to the other. A trip whose ID the other account already uses gets the next free
        one; nothing is overwritten. The trips move last, so an interrupted join is finished by joining again."""
        for old, new in self.index.names_in(from_user_id, to_user_id).items():
            pages = {_page_slug(old, page): _page_slug(new, page) for page in ("schedule", "evidence")}
            record = self.index.get(from_user_id, old, include_deleted=True)
            if record is None:
                continue
            self.service.rename_stored(record, new, pages)
            bridge.rename_trip(from_user_id, old, new)
            self.index.rename(record, new)
        replies = bridge.reassign_owner(from_user_id, to_user_id)
        return replies + self.index.move(from_user_id, to_user_id)

    def adopt_reply(self, user_id: str, reply: PendingImportRecord, *, lang: str = "zh") -> dict[str, Any]:
        """Save an approved reply from another AI into the trip it was asked about."""
        owner = self._tenant_key(user_id, reply.trip_id)
        with self.writing, all_or_nothing(self.store):
            return adopt_reply(self.service, owner, reply, lang=lang)

    def answer_carried(self, user_id: str, trip_id: str, item_id: str, *, keep: bool, lang: str = "zh") -> None:
        """Whether a request brought from an earlier trip holds on this one too."""
        owner = self._tenant_key(user_id, trip_id)
        item = next((item for item in self.requests_in_force(owner) if item["id"] == item_id and "carried" in item), None)
        if item is None:
            raise WorkspaceError("Unknown request", code="invalid_request", status_code=400)
        answer = {"id": item_id, "status": "confirmed" if keep else "not_used", "source": {"event": "this", "basis": "user_explicit"}}
        said = word("keep" if keep else "leave", lang, what=item["text"])
        with self.writing, all_or_nothing(self.store):
            handle_turn(self.service, owner, said, scenario="requirements", record={"carry": [answer]})

    def requests_in_force(self, owner: str) -> list[dict[str, Any]]:
        """The trip's requests. One brought from an earlier trip carries the traveler's answer to "does it still hold":
        ``pending`` until there is one; what they said not to use here is left out."""
        answers = {entry["id"]: entry["status"] for entry in self.store.all("carry", owner)}
        return [{**item, **({"carried": answers[item["id"]]} if item["id"] in answers else {})}
                for item in self.store.all("items", owner)
                if item.get("status") == "active" and answers.get(item["id"]) != "not_used"]

    def checks_closed(self, owner: str, versions: Iterable[dict[str, Any]], result: str) -> list[dict[str, str]]:
        """What closes the open checks that came with these versions, as ``resolve_pending`` of a change that replaces them."""
        messages = {version.get("source_event") for version in versions} - {None}
        return [{"id": check["id"], "status": "revised", "result": result} for check in self.store.all("pending_checks", owner)
                if check.get("status") == "open" and (check.get("source") or {}).get("event") in messages]

    def _active_canvas_records(self, user_id: str, trip_id: str) -> list[dict[str, Any]]:
        owner = self._tenant_key(user_id, trip_id)
        rows = self.store.all("canvases", owner)
        live = []
        for rec in rows:
            if rec.get("record_kind") == "live" and rec.get("status") == "active" and isinstance(rec.get("spec"), dict):
                live.append(rec)
        return live

    def _drawn(self, page: str, doc: dict[str, Any], snapshot: dict[str, Any], version: dict[str, Any]) -> list[dict[str, Any]]:
        """A page made from the trip's records, or nothing when it cannot be made: the trip opens without it."""
        try:
            compiled = compile_pagedoc(doc, PriceLedger.from_trip_snapshot(snapshot), trip_snapshot=snapshot,
                                       trip_id=snapshot["trip_id"], from_records=True)
        except Exception as error:
            log.warning("page left out: %s of version %s: %s", page, version.get("id"), _where(error))
            return []
        return [{
            "slug": compiled.slug,
            "kind": compiled.kind,
            "title": compiled.title,
            "pin_nav": compiled.pin_nav,
            "contains_assumption": compiled.contains_assumption,
            "spec_hash": compiled.spec_hash,
            "spec": compiled.render_ir,
            "version_id": version.get("number", 0),
        }]

    def _pages_of(self, user_id: str, trip_id: str) -> list[dict[str, Any]]:
        """The pages an AI app saved, and the two the site draws from the current version: day by day, and what was asked."""
        owner = self._tenant_key(user_id, trip_id)
        version = self.service.versions.current(owner)
        plan = version.get("plan")
        drawn = []
        if plan:
            drawn = self._drawn("schedule", _schedule_canvas_doc(trip_id, plan), {"trip_id": trip_id, "plan": plan}, version)
            names = ("items", "decisions", "evidence", "pending_checks")
            asked = {
                "slug": _page_slug(trip_id, "evidence"),
                "kind": "graph",
                "title": _both("evidence"),
                "summary": _both("evidence.summary"),
                "pin_nav": True,
                "blocks": [{"type": "evidence_graph", "title": _both("evidence.block")}],  # drawn from the snapshot
            }
            snapshot = {"trip_id": trip_id, "plan": plan, "usages": version.get("usages") or [],
                        **{name: self.store.all(name, owner) for name in names}}
            drawn += self._drawn("evidence", asked, snapshot, version)
        slugs = {page["slug"] for page in drawn}
        return [*(page for page in self._active_canvas_records(user_id, trip_id) if page["slug"] not in slugs), *drawn]

    def get_trip_detail(self, user_id: str, trip_id: str) -> dict[str, Any]:
        rec = self.require_trip(user_id, trip_id)
        owner = self._tenant_key(user_id, rec.trip_id)
        cur = self.service.versions.current(owner)
        plan = cur.get("plan") or {}
        items = self.requests_in_force(owner)
        canvases = self._pages_of(user_id, rec.trip_id)
        return {
            "trip_id": rec.trip_id,
            "owner_user_id": user_id,
            "title": plan.get("title") or rec.title,
            "version": int(cur.get("number") or 0),
            "version_id": cur.get("id"),
            "plan": plan,
            "items": items,
            "usages": cur.get("usages") or [],
            "pending_checks": [c for c in self.store.all("pending_checks", owner) if c.get("status") == "open"],
            "canvases": [
                {
                    "slug": c["slug"],
                    "kind": c.get("kind", "topic"),
                    "title": c.get("title"),
                    "hosted_path": f"/t/{c['slug']}?trip={rec.trip_id}",
                    "version_id": c.get("version_id"),
                }
                for c in canvases
            ],
            "updated_at": rec.updated_at,
        }

    def list_canvases_api(self, user_id: str, trip_id: str | None = None) -> dict[str, Any]:
        rec = self._resolve_active_trip(user_id, trip_id)
        if rec is None:
            return {"canvases": [], "trip_meta": None}
        owner = self._tenant_key(user_id, rec.trip_id)
        cur = self.service.versions.current(owner)
        plan = cur.get("plan") or {}
        canvases = self._pages_of(user_id, rec.trip_id)
        title = str(plan.get("title") or rec.title)
        start = str(plan.get("start") or "")
        end = str(plan.get("end") or "")
        return {
            "canvases": [
                {
                    "slug": c["slug"],
                    "title": c.get("title") or {"zh": c["slug"], "en": c["slug"]},
                    "kind": c.get("kind", "topic"),
                    "summary": (c.get("spec") or {}).get("summary"),
                    "pin_nav": bool(c.get("pin_nav", True)),
                    "hosted_path": f"/t/{c['slug']}?trip={rec.trip_id}",
                    "contains_assumption": bool(c.get("contains_assumption", False)),
                }
                for c in canvases
            ],
            "trip_meta": {
                "trip_id": rec.trip_id,
                "title": {"zh": title, "en": title},
                "start": start,
                "end": end,
                "dates": f"{start} – {end}" if start and end else "",
                "version": int(cur.get("number") or 0),
                "version_label": f"V{int(cur.get('number') or 0)}",
            },
        }

    def _find_user_canvas(self, user_id: str, slug: str, trip_id: str | None = None) -> tuple[TripRecord, dict[str, Any]] | None:
        if not _SLUG_RE.fullmatch(slug or ""):
            return None
        candidates = [self.require_trip(user_id, trip_id)] if trip_id else self.index.list_for(user_id)
        for rec in candidates:
            for cv in self._pages_of(user_id, rec.trip_id):
                if cv["slug"] == slug:
                    return rec, cv
        return None

    def get_canvas_api(self, user_id: str, slug: str, trip_id: str | None = None) -> dict[str, Any] | None:
        found = self._find_user_canvas(user_id, slug, trip_id=trip_id)
        if found is None:
            return None
        rec, cv = found
        ir = cv["spec"]
        blocks = [ir["elements"][key] for key in ir["elements"]["root"]["children"]]
        return {
            "slug": cv["slug"],
            "trip_id": rec.trip_id,
            "title": cv.get("title") or {"zh": cv["slug"], "en": cv["slug"]},
            "kind": cv.get("kind", "topic"),
            "summary": ir.get("summary"),
            "pin_nav": bool(cv.get("pin_nav", True)),
            "hosted_path": f"/t/{cv['slug']}?trip={rec.trip_id}",
            "contains_assumption": bool(cv.get("contains_assumption", False)),
            "render_ir": dict(ir, **ir["state"], blocks=blocks),
        }

    def render_canvas_html(self, user_id: str, slug: str, trip_id: str | None = None) -> str | None:
        found = self._find_user_canvas(user_id, slug, trip_id=trip_id)
        if found is None:
            return None
        rec, cv = found
        owner = self._tenant_key(user_id, rec.trip_id)
        plan = (self.service.versions.current(owner).get("plan") or {})
        title = str(plan.get("title") or rec.title)
        all_cvs = self._pages_of(user_id, rec.trip_id)
        pages = [
            CompiledPage(
                slug=c["slug"],
                kind=c.get("kind", "topic"),
                title=c.get("title") or {"zh": c["slug"], "en": c["slug"]},
                pin_nav=bool(c.get("pin_nav", True)),
                placement="nav",
                day=None,
                public_share=True,
                degraded=False,
                contains_assumption=bool(c.get("contains_assumption", False)),
                stale_evidence_ids=[],
                spec_hash=str(c.get("spec_hash") or "v1"),
                render_ir=c["spec"],
                mcp_app_payload={},
                miniapp_payload={},
                fallback_markdown="",
                guard=GuardResult(ok=True),
            )
            for c in all_cvs
        ]
        meta = {"title": {"zh": title, "en": title}, "start": plan.get("start", ""), "end": plan.get("end", "")}

        def render(some: list[CompiledPage]) -> dict[str, str]:
            return render_canvas_pages(some, trip_meta=meta, rules=Policy(blocks=()))  # the traveler's own trip, for them alone

        try:
            rendered = render(pages)
        except Exception:  # one page cannot be shown: the others are, without it
            sound = []
            for page in pages:
                try:
                    render([page])
                    sound.append(page)
                except Exception as error:
                    log.warning("page left out: %s page: %s", page.kind, _where(error))
            rendered = render(sound) if any(page.slug == cv["slug"] for page in sound) else {}
        body = rendered.get(cv["slug"] + ".html")
        if body is None:
            return None
        body = body.replace('href="index.html"', f'href="/trips/{rec.trip_id}"')
        for other in all_cvs:
            body = body.replace(f'href="{other["slug"]}.html"', f'href="/t/{other["slug"]}?trip={rec.trip_id}"')
        return body

    def trip_summary_for(self, user_id: str, trip_id: str) -> dict[str, Any] | None:
        rec = self.index.get(user_id, trip_id)
        if rec is None:
            return None
        owner = self._tenant_key(user_id, rec.trip_id)
        cur = self.service.versions.current(owner)
        plan = cur.get("plan") or {}
        # This is copied to other AI apps, so what may not leave the trip is left out of it.
        items = [i["text"] for i in self.requests_in_force(owner) if i.get("text") and not scan_text(i["text"], Policy(blocks=PUBLIC_BLOCKS))]
        return {
            "trip_id": rec.trip_id,
            "title": plan.get("title") or rec.title,
            "dates": f"{plan.get('start', '')} – {plan.get('end', '')}",
            "constraints": items[:15],
        }
