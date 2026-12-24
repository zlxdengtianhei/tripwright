"""What is wrong with a planned trip, found without a model: times, ways, tickets, and what a stop names as its source.

Nothing here knows opening hours. A problem has words for the model, which gets it back to fix, and for the traveler, who
reads those that are still there when the plan is saved.
"""
from __future__ import annotations

from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass, field
from typing import Any

from tripwright.platform.guides.library import spellings
from tripwright.platform.guides.reading import bare
from tripwright.platform.pages.text import day_label
from tripwright.platform.planner.asking import Needs, Plan, Stop, Ticket
from tripwright.platform.planner.places import SAME_CITY_KM, Spot, Where, minutes_between
from tripwright.query import kilometres

SAME_PLACE_KM = 0.15
GRACE = 5  # minutes a way may be too short: the times are rough
SLACK = 10  # minutes between the time on a ticket and the stop it is in
FASTEST_KMH = 250
# How long the way takes when the map does not know one of its ends.
UNSEEN = {"flight": 60, "train": 20, "bus": 20, "boat": 20}
# For the model, and for the traveler in Chinese and English. Nothing for the traveler: it is mended or left out when the plan is saved.
_WORDS = {
    "day_missing": ("{date}: this day is missing", "{day}还没排", "{day} is not planned yet"),
    "time": ("{date} {what}: needs a start and a later end, as HH:MM", None, None),
    "overlap": ("{date} {what}: starts before {before} ends", None, None),
    "too_tight": ("{date} {before} -> {what}: about {need} min on the way, the plan leaves {left}",
                  "{day}：从“{before}”到“{what}”路上大约要 {need} 分钟，只留了 {left} 分钟",
                  "{day}: about {need} minutes from “{before}” to “{what}”, and only {left} are left for it"),
    "ticket_missing": ("{date} {time} {what}: this ticket is not in the plan", "{day} {time} 的票没排进去：{what}", "{day} {time}: a ticket is not in the plan: {what}"),
    "ticket_late": ("{date} {what}: to be at {place} by {by}, {before} has to end by {leave}; it ends at {end}",
                    "{day}：{by} 前要到“{place}”，路上大约 {need} 分钟，前一站“{before}”到 {end} 才结束",
                    "{day}: you have to be at “{place}” by {by}, about {need} minutes away, and “{before}” ends at {end}"),
    "no_source": ("{date} {what}: source {source} does not exist", None, None),
    "wrong_source": ("{date} {what}: source {source} is about {name}, not about this stop", None, None),
    "twice": ("{date} {what}: the same place to eat as on {other}; choose another", "“{what}”排了两次：{other_day}和{day}", "“{what}” is planned twice: {other_day} and {day}"),
    "no_place": ("{date} {start} meal: name the restaurant in `place`", "{day} {start} 这顿还没定哪一家", "{day} {start}: no restaurant is chosen yet"),
    "unknown": ("{date} {what}: the map does not know this place; use the name on its own sign, or leave place empty", None, None),
    "refused": ("The trip service does not take this plan: {why}. The stop that answers a request names it in `text`, in the traveler's words", None, None),
}


@dataclass(frozen=True)
class Problem:
    code: str
    facts: Mapping[str, Any] = field(default_factory=dict)

    def for_model(self) -> str:
        return _WORDS[self.code][0].format(**self.facts)

    def for_traveler(self, lang: str) -> str | None:
        days = {name: day_label(self.facts[of], lang) for name, of in (("day", "date"), ("other_day", "other")) if of in self.facts}
        words = _WORDS[self.code][1 if lang == "zh" else 2]
        return words.format(**self.facts, **days) if words else None


@dataclass(frozen=True)
class Line:
    """One stop on the clock, in minutes: of the answer, or (``kept``) of the trip as it is."""

    start: int
    end: int
    kind: str
    what: str
    at: Where | None = None
    kept: bool = False

    @property
    def there_by(self) -> int:
        """A ride is where it ends when it ends; everything else where it is from its start."""
        return self.end if self.kind == "travel" else self.start


def clock(text: str) -> int | None:
    hours, _, minutes = text.partition(":")
    if not (hours.isdecimal() and minutes.isdecimal() and len(minutes) == 2 and int(hours) < 24 and int(minutes) < 60):
        return None
    return int(hours) * 60 + int(minutes)


def shown(minutes: int) -> str:
    return f"{minutes // 60:02}:{minutes % 60:02}"


def name_of(stop: Stop) -> str:
    return stop.place or stop.text[:60]


def is_timed(stop: Stop) -> bool:
    start, end = clock(stop.start), clock(stop.end)
    return start is not None and end is not None and end > start


def is_about(find: dict[str, str], stop: Stop, there: Where | None, here: Where | None) -> bool:
    """Whether a stop may name this find as its source: it says the name, or both are at one point of the map. A guide often
    has the name in another language than the plan."""
    words = bare(f"{stop.place} {stop.text}")
    return (find["kind"] == "tip" or any(name in words for name in spellings(find))
            or (there is not None and here is not None and kilometres(there, here) < SAME_PLACE_KM))


def missing_days(plan: Plan | Iterable[dict[str, Any]], dates: Iterable[str], kept: Mapping[str, list[Line]],
                 free: Iterable[str] = ()) -> list[str]:
    """Days the traveler asked to have filled and that have nothing planned or kept; days they asked to leave free do not
    count. ``plan`` is either the model's answer or the days that will really be saved."""
    if hasattr(plan, "days"):
        planned = {day.date: bool(day.stops) for day in plan.days}
    else:
        planned = {day["date"]: bool(day.get("anchors")) or any(track.get("blocks") for option in day.get("plans") or []
                                                                 for track in option.get("tracks") or []) for day in plan}
    left_free = set(free)
    return [date for date in dates if date not in left_free and not planned.get(date) and not kept.get(date)]


def problems(plan: Plan, dates: list[str], kept: Mapping[str, list[Line]], needs: Needs, finds: Mapping[str, dict[str, str]],
             where: Callable[[Stop], Spot], ticket_at: Callable[[Ticket], Where | None], cites: Callable[[Stop, str], bool],
             free: Iterable[str] = (), missing: Iterable[str] | None = None) -> list[Problem]:
    """``cites``: whether a stop may name the find with this id as its source. ``free``: days the traveler left free.
    ``missing``: the days already found missing in what will really be saved."""
    found: list[Problem] = []
    planned = {day.date: day.stops for day in plan.days}
    eaten: dict[str, str] = {bare(line.what): date for date, lines in kept.items() for line in lines if line.kind == "meal"}
    left_free, absent = set(free), set(missing) if missing is not None else None
    for date in dates:
        if (date in absent if absent is not None else date not in left_free and not planned.get(date) and not kept.get(date)):
            found.append(Problem("day_missing", {"date": date}))
        lines = list(kept.get(date, []))
        for stop in planned.get(date) or []:
            what = name_of(stop)
            if not is_timed(stop):
                found.append(Problem("time", {"date": date, "what": what}))
                continue
            spot = where(stop)
            lines.append(Line(clock(stop.start) or 0, clock(stop.end) or 0, stop.kind, what, spot.at))
            for source in stop.sources:
                if source not in finds:
                    found.append(Problem("no_source", {"date": date, "what": what, "source": source}))
                elif not cites(stop, source):
                    found.append(Problem("wrong_source", {"date": date, "what": what, "source": source, "name": finds[source]["name"]}))
            if stop.place and spot.state == "unknown" and stop.kind != "rest" and not any(source in finds for source in stop.sources):
                found.append(Problem("unknown", {"date": date, "what": what}))
            if stop.kind == "meal":
                if not stop.place:
                    found.append(Problem("no_place", {"date": date, "start": stop.start}))
                elif other := eaten.get(bare(stop.place)):
                    found.append(Problem("twice", {"date": date, "what": stop.place, "other": other}))
                else:
                    eaten[bare(stop.place)] = date
        lines.sort(key=lambda line: (line.start, line.end))
        late, reported = _tickets(date, lines, [ticket for ticket in needs.tickets if ticket.date == date], ticket_at)
        found += _ways(date, lines, reported) + late
    return found


def _ways(date: str, lines: list[Line], reported: set[int]) -> list[Problem]:
    """Stops at the same time, and too little time between two places. ``reported``: lines a ticket already complains about."""
    found: list[Problem] = []
    last = place = None
    for line in lines:
        if last and line.start < last.end:
            if not (last.kept and line.kept):
                found.append(Problem("overlap", {"date": date, "what": line.what, "before": last.what}))
        elif line.at and place and place.at and id(line) not in reported and not (place.kept and line.kept):
            need, left = _way(place.at, line.at), line.there_by - place.end
            if need > left + GRACE:
                found.append(Problem("too_tight", {"date": date, "before": place.what, "what": line.what, "need": need, "left": left}))
        last = line if last is None or line.end > last.end else last
        place = line if line.at else place
    return found


def _way(one: Where, other: Where) -> int:
    km = kilometres(one, other)
    return minutes_between(one, other) if km <= SAME_CITY_KM else round(km * 1.3 / FASTEST_KMH * 60)


def _tickets(date: str, lines: list[Line], tickets: list[Ticket], ticket_at: Callable[[Ticket], Where | None]) -> tuple[list[Problem], set[int]]:
    """Each ticket is in the plan, and what comes before it ends early enough to be there in time."""
    found, reported = [], set()
    for ticket in tickets:
        if (time := clock(ticket.time)) is None:
            continue
        what = ticket.what or ticket.place
        meant = [line for line in lines if line.kind != "rest" and line.start - SLACK <= time <= line.end + SLACK]
        if not meant:
            found.append(Problem("ticket_missing", {"date": date, "time": ticket.time, "what": what}))
            continue
        own = next((line for line in meant if line.kind == "booked"), meant[-1])
        at, by = ticket_at(ticket) or own.at, time - max(0, ticket.ready_minutes)
        before = next((line for line in reversed(lines) if line.start < min(own.start, by) and line is not own and (line.at or line.kind in ("visit", "meal"))
                       and line.kind != "travel" and not (at and line.at and kilometres(at, line.at) < 0.3)), None)
        if ticket.ready_minutes <= 0 or before is None or before.kept:
            continue
        need = _way(before.at, at) if at and before.at else UNSEEN.get(ticket.mode, 0)
        if before.end + need > by + GRACE:
            reported.add(id(own))
            found.append(Problem("ticket_late", {"date": date, "what": what, "place": ticket.place or what, "by": shown(by), "need": need,
                                                 "before": before.what, "leave": shown(max(0, by - need)), "end": shown(before.end)}))
    return found, reported
