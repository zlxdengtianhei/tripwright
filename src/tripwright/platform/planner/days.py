"""The model's answer as days of the trip the engine can judge, around everything the traveler has there already.

A stop the site made carries an id of its own kind (``SITE_MADE``), so planning again replaces those and nothing else. Where an
answer still puts two stops at one time, the traveler's own stop stays, then the one with a ticket; the other is shortened, or
left out and named.
"""
from __future__ import annotations

import copy
import hashlib
import re
import secrets
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from typing import Any

from tripwright import checks as engine
from tripwright.platform import day_slots
from tripwright.platform.guides.reading import bare
from tripwright.platform.planner.asking import Plan, Stop, Ticket
from tripwright.platform.planner.checks import Line, clock, is_timed, name_of, shown
from tripwright.platform.planner.places import SAME_CITY_KM, Where, clean_place_name
from tripwright.query import kilometres

SITE_MADE = re.compile(r"w[0-9a-f]{8}")
SHORTEST = 15  # minutes: what is left of a stop that gave way
SAME_TICKET = 30  # minutes between the time on a ticket and the stop that stands for it
RIDES = ("flight", "train", "bus", "boat")


@dataclass(frozen=True)
class Composed:
    days: list[dict[str, Any]]
    places: list[dict[str, Any]]
    usages: list[dict[str, Any]]
    left_out: list[tuple[str, str]]  # date and name of the stops there was no room for
    not_on_map: list[str]


def without_site_made(plan: dict[str, Any]) -> dict[str, Any]:
    """The trip as it is without the stops an earlier planning put there."""
    plan = copy.deepcopy(plan)
    for day in plan.get("days") or []:
        for track in _tracks(day):
            track["blocks"] = [block for block in track.get("blocks") or [] if not SITE_MADE.fullmatch(block["id"]) or block.get("booking")]
    return plan


def kept_lines(plan: dict[str, Any], day: dict[str, Any]) -> list[Line]:
    places = {place["id"]: place for place in plan.get("places") or []}

    def line(entry: dict[str, Any], start: str, end: str | None, kind: str) -> Line:
        place = places.get(entry.get("place") or "") or {}
        at = tuple(place["coords"]) if place.get("coords") else None
        begins = day_slots.minutes_of(start)
        return Line(begins, day_slots.minutes_of(end) if end else begins, kind, str(place.get("name") or entry.get("text") or ""), at, kept=True)

    lines = [line(anchor, anchor["time"], None, "booked") for anchor in day.get("anchors") or []]
    return lines + [line(block, block["start"], block.get("end"), "rest" if block["kind"] in ("flex", "reserve") else block["kind"])
                    for track in _tracks(day) for block in track.get("blocks") or []]


def composed(plan: dict[str, Any], answer: Plan, *, tickets: list[Ticket], items: Mapping[str, dict[str, Any]],
             finds: Mapping[str, dict[str, str]], where: Callable[[Stop], Where | None], city_at: Callable[[str], Where | None],
             cites: Callable[[Stop, str], bool], plan_name: str) -> Composed:
    """``plan`` is the trip without what the site made before. ``items`` are the traveler's requests by the id the model knows.
    ``cites``: whether a stop may name the find with this id as its source."""
    known = {(bare(name), place["area"]): place["id"] for place in plan.get("places") or [] for name in (place.get("name"), place.get("name_local")) if name}
    planned: dict[str, list[Stop]] = {}
    titles = {}
    for part in answer.days:
        planned.setdefault(part.date, []).extend(stop for stop in part.stops if is_timed(stop) and name_of(stop))
        titles[part.date] = part.title
    kinds = _activities(items, [stop for stops in planned.values() for stop in stops])
    people = [person["id"] for person in plan["people"]]
    places: dict[str, dict[str, Any]] = {}
    used: dict[str, list[tuple[str, str]]] = {}
    left_out, not_on_map, days = [], [], []

    def place_of(stop: Stop, area: str) -> str:
        name = clean_place_name(stop.place)
        if not name:
            return ""
        key = bare(name), area
        if key not in known:
            known[key] = "w" + hashlib.sha256("|".join(key).encode()).hexdigest()[:8]
            at = where(stop)
            places[known[key]] = {"id": known[key], "name": name, "name_local": name, "area": area,
                                  **({"coords": list(at)} if at else {})}
        if known[key] in places and id(stop) in kinds:
            places[known[key]]["kind"] = kinds[id(stop)]
        return known[key]

    for day in copy.deepcopy(plan["days"]):
        stops = planned.get(day["date"]) or []
        if not stops:
            continue
        if not day.get("plans"):
            day["plans"] = [{"id": "P1", "name": plan_name, "note": None, "tracks": []}]
        if not day["plans"][0].get("tracks"):
            day["plans"][0]["tracks"] = [{"subject": people, "blocks": []}]
        track = max(day["plans"][0]["tracks"], key=lambda track: len(track["subject"]))
        areas = [_area(stop.city, plan["areas"], city_at) or day["area"] for stop in stops]
        times, too_many = _room(stops, [(line.start, line.end) for line in day_slots.lines(plan, day, track["subject"])])
        left_out += [(day["date"], name_of(stop)) for stop in too_many]
        for stop, area in zip(stops, areas, strict=True):
            if id(stop) not in times:
                continue
            start, end = times[id(stop)]
            ticket = _ticket(day["date"], stop, tickets)
            block = {"id": f"w{secrets.token_hex(4)}", "start": shown(start), "end": shown(end), "kind": _kind(stop, ticket),
                     "text": stop.text or None, "note": stop.why or None, "certainty": "fixed" if ticket else "estimated"}
            cleaned_place = clean_place_name(stop.place)
            if cleaned_place:
                place_id = place_of(stop, area)
                if place_id:
                    block["destination" if stop.kind == "travel" else "place"] = place_id
                block["text"] = block["text"] or cleaned_place
                if stop.kind in ("visit", "meal") and where(stop) is None:
                    not_on_map.append(cleaned_place)
            if cited := [finds[one] for one in dict.fromkeys(stop.sources) if one in finds and cites(stop, one)]:
                block |= {"evidence_ids": [find["id"] for find in cited], "source": "；".join(dict.fromkeys(find["source"] for find in cited))}
            for label in dict.fromkeys(stop.requests):
                if label in items:
                    used.setdefault(items[label]["id"], []).append((block["id"], stop.why))
            track["blocks"] = [*(track.get("blocks") or []), block]
        track["blocks"].sort(key=lambda block: str(block.get("start") or ""))
        if day.get("title") in (None, "", day["date"]) and titles[day["date"]]:
            day["title"] = titles[day["date"]][:90]
        if day["area"] == plan["areas"][0]:  # nobody has said where this day is yet
            day["area"] = max(dict.fromkeys(areas), key=areas.count)
        days.append(day)
    usages = [{"item_id": item, "status": "used", "block_ids": [block for block, _ in uses], "reason": next((why for _, why in uses if why), "")}
              for item, uses in used.items()]
    return Composed(days, list(places.values()), usages, left_out, list(dict.fromkeys(not_on_map)))


def _tracks(day: dict[str, Any]) -> list[dict[str, Any]]:
    return (day.get("plans") or [{}])[0].get("tracks") or []


def _kind(stop: Stop, ticket: Ticket | None) -> str:
    if stop.kind == "booked":
        return "travel" if ticket and ticket.mode in RIDES else "meal" if ticket and ticket.mode == "table" else "visit"
    return "flex" if stop.kind == "rest" else stop.kind


def _ticket(date: str, stop: Stop, tickets: list[Ticket]) -> Ticket | None:
    """The ticket a booked stop is about: of that day, the nearest in time."""
    if stop.kind != "booked":
        return None
    start, end = clock(stop.start) or 0, clock(stop.end) or 0
    near = [(max(start - time, time - end, 0), number, ticket) for number, ticket in enumerate(tickets)
            if ticket.date == date and (time := clock(ticket.time)) is not None]
    return min(near)[2] if near and min(near)[0] <= SAME_TICKET else None


def _room(stops: list[Stop], taken: list[tuple[int, int]]) -> tuple[dict[int, tuple[int, int]], list[Stop]]:
    """When each stop is, so that none overlap, and those that find no room."""
    times, too_many, taken = {}, [], list(taken)
    for stop in sorted(stops, key=lambda stop: (stop.kind != "booked", clock(stop.start))):
        start, end = clock(stop.start) or 0, clock(stop.end) or 0
        for begins, ends in sorted(taken):
            if begins < end and start < ends:
                if start < begins:
                    end = begins
                else:
                    start = ends
        if end - start >= min(SHORTEST, (clock(stop.end) or 0) - (clock(stop.start) or 0)):
            times[id(stop)] = (start, end)
            taken.append((start, end))
        else:
            too_many.append(stop)
    return times, too_many


def _area(city: str, areas: list[str], city_at: Callable[[str], Where | None]) -> str | None:
    """Which of the trip's areas a city is, also when it is written in another language."""
    name = bare(city)
    if not name:
        return None
    for area in areas:
        if name in bare(area) or bare(area) in name:
            return area
    if (here := city_at(city)) is None:
        return None
    near = [(kilometres(here, there), number) for number, area in enumerate(areas) if (there := city_at(area))]
    return areas[min(near)[1]] if near and min(near)[0] <= SAME_CITY_KM else None


def _activities(items: Mapping[str, dict[str, Any]], stops: list[Stop]) -> dict[int, str]:
    """For a stop that answers a request like "go bouldering once", what it is. The engine looks for such a place in the plan,
    and goes by its kind. Only a stop that names the activity counts: that the model says so is not enough."""
    kinds: dict[int, str] = {}
    for label, item in items.items():
        activity = engine.place_kind(item) if item.get("strength") != "forbid" else None
        if activity is None:
            continue
        named = [stop for stop in stops if stop.place and stop.kind in ("visit", "booked")
                 and engine.mentions(f"{stop.place} {stop.text} {stop.why}", activity)]
        kinds |= {id(stop): activity for stop in [stop for stop in named if label in stop.requests] or named}
    return kinds
