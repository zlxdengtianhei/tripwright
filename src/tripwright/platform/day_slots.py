"""Where one more line fits into a day of a plan.

The engine refuses lines of one person that overlap. The website asks here first, so it can name the line in the way
and offer times that work. How long a new line takes is this site's guess, so the guess gives way before the traveler does.
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Any

USUAL, SHORTEST = 90, 30  # minutes
FIRST_OFFER, LAST_OFFER, STEP = 8 * 60, 21 * 60, 30
AFTERNOON = 14 * 60
LAST_MINUTE = 23 * 60 + 59


def clock(minutes: int) -> str:
    return f"{minutes // 60:02}:{minutes % 60:02}"


def minutes_of(value: Any) -> int:
    hours, minutes = str(value).split(":")[:2]
    return int(hours) * 60 + int(minutes)


@dataclass(frozen=True)
class Line:
    """A planned line, and the minutes it keeps others out of: a hard time also needs the way there and its margin."""

    start: int
    end: int
    when: str
    what: str


class Taken(Exception):
    def __init__(self, line: Line) -> None:
        super().__init__(line.what)
        self.line = line


def lines(plan: dict[str, Any], day: dict[str, Any], people: list[str]) -> list[Line]:
    """What these people already do on that day, in the version the traveler follows."""
    names = {place.get("id"): place.get("name") or place.get("name_local") for place in plan.get("places") or []}

    def what(entry: dict[str, Any]) -> str:
        return str(entry.get("text") or names.get(entry.get("place")) or entry.get("kind") or "")

    found = []
    for track in (day.get("plans") or [{}])[0].get("tracks") or []:
        for block in track.get("blocks") or [] if set(track.get("subject") or []) & set(people) else []:
            start = minutes_of(block["start"])
            end = minutes_of(block["end"]) if block.get("end") else start
            when = f"{clock(start)}–{block['end']}" if block.get("end") else clock(start)
            found.append(Line(start - int(block.get("transfer_minutes") or 0), end if end >= start else 24 * 60, when, what(block)))
    for anchor in day.get("anchors") or []:
        if set(anchor.get("subject") or []) & set(people):
            time = minutes_of(anchor["time"])
            margin = int(anchor.get("buffer_minutes") or 0) + int(anchor.get("travel_minutes") or 0)
            found.append(Line(time - margin, time, clock(time), what(anchor)))
    return sorted(found, key=lambda line: line.start)


def end_of(taken: list[Line], start: int) -> int:
    """When a line that starts then would end. Raises Taken with the line that leaves no room for it."""
    for line in taken:
        if line.start <= start < line.end or start < line.start < start + SHORTEST:
            raise Taken(line)
    return min([start + USUAL, LAST_MINUTE, *(line.start for line in taken if line.start > start)])


def free_starts(taken: list[Line]) -> list[int]:
    """The half hours of the day that work: those with room for a usual visit, or else for a short one."""
    room = {}
    for start in range(FIRST_OFFER, LAST_OFFER + 1, STEP):
        try:
            room[start] = end_of(taken, start) - start
        except Taken:
            continue
    return [start for start in room if room[start] == USUAL] or list(room)


def nearest(free: list[int], wanted: int) -> int:
    return min(free, key=lambda start: (abs(start - wanted), -start))


def either_side(free: list[int], wanted: int) -> list[int]:
    """The last free time before ``wanted`` and the first one after it."""
    return [*[start for start in free if start < wanted][-1:], *[start for start in free if start > wanted][:1]]
