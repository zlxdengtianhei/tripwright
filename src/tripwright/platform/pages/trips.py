"""Pages about trips: the list, one trip, the fictional example, and the read-only overview behind a passcode."""
from __future__ import annotations

import re
from dataclasses import dataclass
from html import escape
from typing import Any

from tripwright.platform.change_model import HIDDEN, outgoing
from tripwright.platform.pages.changes import WAIT_SCRIPT, Asked, ask_section
from tripwright.platform.pages.email import either
from tripwright.platform.pages.example import SHOWN_DAY, example_trip
from tripwright.platform.pages.layout import Frame, document
from tripwright.platform.pages.planning import render_planning
from tripwright.platform.pages.text import Say, date_span, day_label, refusal
from tripwright.render.links import google_search


@dataclass(frozen=True)
class Stop:
    """One line of a day. ``number`` runs through the whole trip, so a request can point at the stops that meet it."""

    number: int
    id: str
    start: str
    fixed: bool
    what: str
    note: str
    hard: bool = False  # a time the plan is built around; it is changed by talking, not removed here
    maps: tuple[tuple[str, str], ...] = ()  # (name, address) of its places; without a name: the stop's own words, to search for
    source: str = ""  # which guide page the stop cites, as the planner wrote it

    @property
    def pin(self) -> str:
        return f'<span class="pin{"" if self.fixed else " visit"}">{self.number}</span>'


def _in_maps(plan: dict[str, Any], day: dict[str, Any], line: dict[str, Any]) -> tuple[tuple[str, str], ...]:
    """Where a stop is on the map: its saved places, or for a visit or meal somebody typed, a search for its first words."""
    places = {place.get("id"): place for place in plan.get("places") or []}
    known = [places[one] for one in dict.fromkeys([line.get("place"), *(line.get("options") or [])]) if one in places]
    if known:
        return tuple((str(place.get("name") or place.get("name_local") or ""), google_search(
            ",".join(map(str, place["coords"])) if place.get("coords") else str(place.get("name_local") or place.get("name")))) for place in known[:3])
    words = re.split(r"[,，;；:：。(（\n]", str(line.get("text") or ""))[0].strip()[:120]
    if line.get("kind") not in ("visit", "meal") or not words or outgoing(str(line.get("text"))) == HIDDEN:
        return ()  # a rest, a ride, or words that must not go to a map service
    title = plan.get("title")
    near = next((str(area) for area in [day.get("area"), *(plan.get("areas") or [])] if area and area != title), "")
    return (("", google_search(f"{words} {near}".strip())),)


def _numbered(plan: dict[str, Any]) -> list[tuple[dict[str, Any], list[Stop]]]:
    places = {place.get("id"): place.get("name") or place.get("name_local") for place in plan.get("places") or []}
    names = {person.get("id"): person.get("name") for person in plan.get("people") or []}
    days, number = [], 0
    for day in plan.get("days") or []:
        # The first plan is the current one; the others are alternatives the traveler has not chosen.
        tracks = (day.get("plans") or [{}])[0].get("tracks") or []
        lines = [(anchor.get("time"), True, anchor, []) for anchor in day.get("anchors") or []]
        for track in tracks:
            who = [names[p] for p in track.get("subject") or [] if names.get(p)] if len(tracks) > 1 else []
            for block in track.get("blocks") or []:
                fixed = block.get("certainty") == "fixed" or block.get("kind") == "anchor" or bool(block.get("booking"))
                lines.append((block.get("start"), fixed, block, who))
        stops = []
        for start, fixed, line, who in sorted(lines, key=lambda entry: str(entry[0] or "")):
            number += 1
            options = [places[p] for p in line.get("options") or [] if places.get(p)]
            named = [places.get(line.get("place")), line.get("text"), None if line.get("text") else " / ".join(options)]
            stops.append(Stop(number, str(line.get("id") or ""), str(start or ""), fixed,
                              " · ".join(dict.fromkeys(str(part) for part in named if part)),
                              " · ".join(filter(None, [", ".join(who), line.get("note")])), hard=line in (day.get("anchors") or []),
                              maps=_in_maps(plan, day, line), source=str(line.get("source") or "")))
        days.append((day, stops))
    return days


def _map_links(say: Say, stop: Stop) -> str:
    def words(name: str) -> str:
        return say("trip.map.search") if not name else say("trip.map.open") if len(stop.maps) == 1 else escape(name)

    links = " · ".join(f'<a href="{escape(address)}" target="_blank" rel="noopener noreferrer">{words(name)}</a>' for name, address in stop.maps)
    lead = say("trip.map.several") if len(stop.maps) > 1 else ""
    return f'<span class="map-links">{lead}{links}</span>' if links else ""


def stop_list(say: Say, stops: list[Stop], *, guides_href: str = "", checks_by_stop: dict[str, list[str]] | None = None,
              extra_by_stop: dict[str, list[str]] | None = None) -> str:
    def source(stop: Stop) -> str:
        if not stop.source:
            return ""
        link = f' <a href="{escape(guides_href)}">{say("trip.source.guides")}</a>' if guides_href else ""
        return f'<small class="source">{say("trip.source", source=stop.source)}{link}</small>'

    checks_by_stop, extra_by_stop = checks_by_stop or {}, extra_by_stop or {}
    rows = []
    for stop in stops:
        anchor = f' id="stop-{escape(stop.id)}"' if stop.id else ""
        pending = "".join(f'<small class="pending-check">{say("trip.checks.inline", question=question)}</small>'
                          for question in checks_by_stop.get(stop.id, []))
        extra = "".join(extra_by_stop.get(stop.id, []))
        rows.append(
            f'<li{anchor}>{stop.pin}<span class="t">{escape(stop.start)}</span><span class="what">{escape(stop.what)}'
            f'{f"<small>{escape(stop.note)}</small>" if stop.note else ""}{source(stop)}{_map_links(say, stop)}{pending}{extra}</span></li>'
        )
    return '<ol class="stops">' + "".join(rows) + "</ol>"


def want_list(say: Say, detail: dict[str, Any], stops: list[Stop]) -> str:
    """Each request with the stops that meet it, as recorded when the current version was saved."""
    by_id = {stop.id: stop for stop in stops if stop.id}
    usages = {usage.get("item_id"): usage for usage in detail.get("usages") or []}
    rows = []
    for item in detail.get("items") or []:
        usage = usages.get(item.get("id")) or {}
        targets = [by_id[block] for block in usage.get("block_ids") or [] if block in by_id]
        text = str(item.get("text") or "")
        if usage.get("status") == "traded_off" and usage.get("reason"):
            extra = f'<small>{say("trip.want.traded", reason=usage["reason"])}</small>'
        elif item.get("carried") == "pending":
            extra = _still_holds(say, detail["trip_id"], str(item["id"]))
        elif len(targets) == 1:
            target = targets[0]
            rows.append(f'<li><a class="want-link" href="#stop-{escape(target.id)}">'
                        f'{say("trip.want.link", text=text, n=target.number)}</a></li>')
            continue
        elif targets:
            links = " ".join(f'<a href="#stop-{escape(target.id)}">{say("trip.want.stop", n=target.number)}</a>' for target in targets)
            extra = f'<span class="where">{say("trip.want.met")} {links}</span>'
        else:
            extra = ""
        rows.append(f'<li><span>{escape(text)}</span>{extra}</li>')
    return f'<ul class="wants">{"".join(rows)}</ul>'


def _still_holds(say: Say, trip_id: str, item_id: str) -> str:
    """The question about a request brought from an earlier trip. It applies until the traveler says otherwise."""
    return (
        f'<form class="ask" method="post" action="/trips/{escape(trip_id)}/carried"><small>{say("trip.carried")}</small>'
        f'<input type="hidden" name="item" value="{escape(item_id)}"><span class="views">'
        f'<button class="btn" name="keep" value="yes">{say("trip.carried.keep")}</button>'
        f'<button class="btn" name="keep" value="no">{say("trip.carried.leave")}</button></span></form>')


def example_excerpt(frame: Frame) -> str:
    """The product itself on the visitor home: one day of the example trip, with its request next to the stop it changed."""
    say, detail = frame.say, example_trip(frame.lang)
    day, stops = _numbered(detail["plan"])[SHOWN_DAY]
    extra = {"b2": [f'<small class="want-mark">{say("home.sample.want")}</small>']}
    return (
        f'<section class="excerpt" aria-label="{say("home.day")}"><h2 class="excerpt-title">{escape(day["title"])}</h2>'
        f'<p class="muted small">{say("home.sample")} · {escape(detail["title"])} · '
        f'<span class="nowrap">{escape(day_label(day["date"], frame.lang))}</span></p>'
        f'{stop_list(say, stops, extra_by_stop=extra)}</section>'
    )


def _count(say: Say, days: int) -> str:
    return say("trip.day") if days == 1 else say("trip.days", n=days)


def form_error(frame: Frame, code: str, facts: dict[str, Any] | None = None) -> str:
    return f'<p class="alert" role="alert">{escape(refusal(code, facts or {}, frame.lang))}</p>' if code else ""


def _day_heading(day: dict[str, Any], lang: str) -> str:
    """The date, then the day's own title. A day nobody has named yet repeats its date as the title."""
    date, title = day_label(day.get("date"), lang), str(day.get("title") or "")
    named = title and title != day.get("date")
    return f"<h3><span>{escape(date)}</span>{escape(title)}</h3>" if named else f"<h3>{escape(date)}</h3>"


def _pending_checks(detail: dict[str, Any], stops: list[Stop]) -> tuple[dict[str, list[str]], str]:
    """Each pending check kept with the stop it is about, and the right-hand list linking to those stops."""
    by_id = {stop.id: stop for stop in stops if stop.id}
    checks_by_stop: dict[str, list[str]] = {}
    rows = []
    for check in detail.get("pending_checks") or []:
        text = str(check.get("question") or check.get("text") or "")
        if not text:
            continue
        raw = str(check.get("block_id") or "")
        block_id = raw[5:] if raw.startswith("stop-") else raw
        target = by_id.get(block_id) if block_id else None
        if target is None:
            for stop in stops:
                what = stop.what.strip()
                if what and what in text:
                    target = stop
                    break
        if target is not None and target.id:
            checks_by_stop.setdefault(target.id, []).append(text)
            rows.append(f'<li><a href="#stop-{escape(target.id)}">{escape(text)}</a></li>')
        else:
            rows.append(f'<li>{escape(text)}</li>')
    return checks_by_stop, "".join(rows)


def _trip_view(frame: Frame, detail: dict[str, Any], *, before: str, badge: str = "", sub_note: str = "", left_before: str = "",
               aside_before: str = "", aside_after: str = "", guides_href: str = "") -> str:
    say, plan = frame.say, detail.get("plan") or {}
    days = _numbered(plan)
    stops = [stop for _, day_stops in days for stop in day_stops]
    span = date_span(str(plan.get("start") or ""), str(plan.get("end") or ""), frame.lang)
    version = int(detail.get("version") or 0)
    meta = " · ".join(filter(None, [span, _count(say, len(days)), say("trip.version", n=version)])) if days else say("trip.unsaved")
    if days and plan.get("timezone") == "UTC":
        meta += f'<br>{say("trip.zone.unknown")}'
    empty = f'<p class="muted">{say("trip.empty_day")}</p>'
    checks_by_stop, check_rows = _pending_checks(detail, stops)
    blocks = "".join(
        f'<article class="day-block" id="{escape(str(day.get("date") or ""))}">{_day_heading(day, frame.lang)}'
        f'{stop_list(say, day_stops, guides_href=guides_href, checks_by_stop=checks_by_stop) if day_stops else empty}</article>'
        for day, day_stops in days
    )
    day_nav = ""
    if days:
        links = "".join(f'<a href="#{escape(str(day.get("date") or ""))}">{escape(day_label(day.get("date"), frame.lang))}</a>'
                        for day, _ in days)
        day_nav = f'<nav class="day-nav" aria-label="{say("trip.plan")}">{links}</nav>'
    wants = want_list(say, detail, stops) if detail.get("items") else f'<p class="muted">{say("trip.wants.none")}</p>'
    checks = f'<section><h2>{say("trip.checks")}</h2><ul class="wants links">{check_rows}</ul></section>' if check_rows else ""
    return (
        f'{before}<h1>{escape(str(detail.get("title") or ""))}{badge}</h1><p class="meta" data-trip-version="V{version}">{meta}</p>{sub_note}'
        f'<div class="split"><section>{left_before}<h2>{say("trip.plan")}</h2>{day_nav}{blocks}</section><div class="aside">{aside_before}'
        f'<section><h2>{say("trip.wants")}</h2>{wants}</section>{checks}{aside_after}</div></div>'
    )


def render_example(frame: Frame) -> str:
    say, detail = frame.say, example_trip(frame.lang)
    start = f'<p class="start"><a class="btn primary" href="/auth/login">{say("home.start")}</a></p>' if frame.can_sign_in and not frame.signed_in else ""
    badge = f' <span class="tag">{say("example.badge")}</span>'
    sub_note = f'<p class="muted small example-sub">{say("example.note.short")}</p>'
    body = _trip_view(frame, detail, before="", badge=badge, sub_note=sub_note, aside_after=start)
    return document(frame, f'{detail["title"]} · TripWright', body, current="/example")


def _change_forms(frame: Frame, detail: dict[str, Any], error: str, facts: dict[str, Any], values: dict[str, str], *, title: str) -> str:
    say = frame.say
    action = f'method="post" action="/trips/{escape(detail["trip_id"])}/ai-edit"'
    days = _numbered(detail.get("plan") or {})
    if not days:
        return ""

    def kept(name: str) -> str:
        return escape(values.get(name, ""))

    day_options = "".join(
        f'<option value="{escape(str(day["date"]))}"{" selected" if values.get("day_date") == day["date"] else ""}>'
        f'{escape(day_label(day["date"], frame.lang))}</option>' for day, _ in days
    )
    stop_options = "".join(f'<option value="{escape(stop.id)}">{stop.number}. {escape(stop.start)} {escape(stop.what[:60])}</option>'
                           for _, stops in days for stop in stops if stop.id and not stop.hard)
    drop = (
        f'<div class="edit-block"><h3>{say("trip.drop")}</h3><form class="fields" {action}>'
        f'<label>{say("trip.drop.what")}<select name="remove_block" required>{stop_options}</select></label>'
        f'<div><button class="btn">{say("trip.drop.go")}</button></div></form></div>'
    ) if stop_options else ""
    opened = " open" if any(values.get(name) for name in ("add_block_text", "add_requirement", "remove_block")) else ""
    alert = form_error(frame, error, facts)
    return (
        f'{alert}<details class="edit-group"{opened}><summary>{say(title)}</summary>'
        f'<div class="edit-block"><h3>{say("trip.add")}</h3><form class="fields" {action} data-ai-edit-form="1">'
        f'<div class="pair"><label>{say("trip.add.day")}<select name="day_date">{day_options}</select></label>'
        f'<label>{say("trip.add.time")}<input type="time" name="block_start" value="{kept("block_start")}" required></label></div>'
        f'<label>{say("trip.add.what")}<input name="add_block_text" maxlength="300" value="{kept("add_block_text")}" placeholder="{say("trip.add.eg")}" required></label>'
        f'<div><button class="btn primary">{say("trip.add.go")}</button></div></form></div>'
        f'<div class="edit-block"><h3>{say("trip.want")}</h3><form class="fields" {action}>'
        f'<label>{say("trip.want.what")}<input name="add_requirement" maxlength="300" value="{kept("add_requirement")}" placeholder="{say("trip.want.eg")}" required></label>'
        f'<div><button class="btn primary">{say("trip.want.go")}</button></div></form></div>{drop}'
        + (f'<p class="muted small">{say("trip.more")}</p>' if frame.apps else "") + "</details>"
    )


def render_trip(frame: Frame, detail: dict[str, Any], *, error: str = "", facts: dict[str, Any] | None = None,
                values: dict[str, str] | None = None, asked: Asked | None = None, guides_count: int | None = None,
                planning: dict[str, Any] | None = None, allowance: dict[str, Any] | None = None,
                plan_error: str = "") -> str:
    """One trip of the signed-in traveler. After a refused change, ``error`` and ``facts`` say why and ``values`` refills the
    form. ``asked`` is None on a site without a model: the page then offers only the forms. ``guides_count`` and ``planning``
    are None when those switches are off."""
    say, values = frame.say, values or {}
    by_sentence = asked is not None and bool((detail.get("plan") or {}).get("days"))
    about_sentence = "sentence" in values or "decision" in values
    trip_id = escape(detail["trip_id"])
    guides_link = (f'<a href="/trips/{trip_id}/guides">{say("trip.guides", n=guides_count)}</a>'
                   if guides_count is not None else "")
    planning_html = (render_planning(frame, detail["trip_id"], planning, allowance or {}, error=plan_error)
                     if planning is not None and allowance is not None else "")
    asking_html = ask_section(frame, detail["trip_id"], int(detail.get("version") or 0), asked, error=error if about_sentence else "",
                              sentence=values.get("sentence", "")) if by_sentence else ""
    forms = _change_forms(frame, detail, "" if about_sentence else error, facts or {}, values, title="trip.change.self")
    views = "".join(
        f'<a href="{escape(canvas["hosted_path"])}">{escape(_in_language(canvas.get("title"), frame.lang) or canvas["slug"])}</a>'
        for canvas in detail.get("canvases") or []
    )
    others = (f'<section><h2>{say("trip.pages")}</h2><div class="views">{guides_link}'
              f'<a href="/app/?trip={trip_id}">{say("trip.app")}</a>{views}</div></section>')
    body = _trip_view(frame, detail, before=f'<p class="crumb"><a href="/">{say("trip.back")}</a></p>', left_before=planning_html,
                     aside_before=asking_html, aside_after=others + forms,
                     guides_href=f"/trips/{trip_id}/guides" if guides_count is not None else "")
    body += f'<p class="ends"><a href="/trips/{trip_id}/delete">{say("delete.trip.link")}</a></p>'
    if planning_html or asking_html:
        body += f"<script>{WAIT_SCRIPT}</script>"
    return document(frame, f'{detail["title"]} · TripWright', body)


def _in_language(title: Any, lang: str) -> str:
    return str(title.get(lang) or "") if isinstance(title, dict) else str(title or "")


def render_dashboard(frame: Frame, trips: list[dict[str, Any]], *, just_deleted: str = "", error: str = "",
                     values: dict[str, str] | None = None, other_sign_ins: list[str] = (), can_plan: bool = False,
                     plans_left: int | None = None, unlimited: bool = False) -> str:
    """``other_sign_ins`` names those that someone with a new, empty account may have used before; their trips are there."""
    say, kept = frame.say, {name: escape(value) for name, value in (values or {}).items()}
    rows = "".join(
        f'<li><a href="/trips/{escape(trip["trip_id"])}"><span class="trip-row"><b>{escape(str(trip["title"]))}</b>'
        f'<span data-trip-version="V{int(trip.get("version") or 0)}">'
        + " · ".join(filter(None, [
            date_span(str(trip.get("start") or ""), str(trip.get("end") or ""), frame.lang),
            _count(say, int(trip["days_count"])) if trip.get("days_count") else say("trip.unsaved"),
            escape(", ".join(str(area) for area in trip.get("areas") or [] if area != trip["title"])),
            say("trip.version", n=int(trip.get("version") or 0)) if int(trip.get("version") or 0) else "",
        ])) + f'</span></span><span class="go" aria-hidden="true">→</span></a></li>'
        for trip in trips
    )
    before = f'<p class="notice">{say("trips.empty.before", others=either(frame, other_sign_ins))}</p>' if other_sign_ins else ""
    listing = f'<ul class="triplist">{rows}</ul>' if rows else f'<p>{say("trips.empty")}</p>{before}'
    plan_label = say("trips.plan.unlimited") if unlimited else say("trips.plan", plans=plans_left if plans_left is not None else 0)
    form = (
        f'<section class="panel"><h2>{say("trips.new")}</h2>{form_error(frame, error)}'
        f'<form class="fields" method="post" action="/trips/new" data-create-trip-form="1">'
        f'<label>{say("trips.name")}<input name="title" maxlength="90" value="{kept.get("title", "")}" placeholder="{say("trips.name.eg")}"></label>'
        f'<div class="field-group"><span class="field-label">{say("trips.dates")}</span><div class="pair">'
        f'<label>{say("trips.start")}<input type="date" name="start" value="{kept.get("start", "")}" required></label>'
        f'<label>{say("trips.end")}<input type="date" name="end" value="{kept.get("end", "")}" required></label></div></div>'
        f'<label>{say("trips.areas")}<input name="areas" value="{kept.get("areas", "")}" placeholder="{say("trips.areas.eg")}"></label>'
        f'<label>{say("trips.wants")}<textarea name="requirements" rows="3" placeholder="{say("trips.wants.eg")}">{kept.get("requirements", "")}</textarea></label>'
        + (f'<label class="check"><input type="checkbox" name="plan" value="true">{plan_label}</label>' if can_plan else "")
        + f'<div><button class="btn primary">{say("trips.create")}</button></div></form></section>'
    )
    done = f'<p class="notice" role="status">{say("delete.trip.done" if just_deleted == "1" else "delete.trip.later")}</p>' if just_deleted in ("1", "later") else ""
    connect = f'<p class="muted small">{say("trips.connect")}</p>' if frame.apps else ""
    body = f'<h1>{say("trips.title")}</h1>{done}{listing}{form}{connect}'
    return document(frame, f'{say("trips.title")} · TripWright', body, current="/", narrow=True)


def render_private_overview(frame: Frame, meta: dict[str, Any], pages: list[tuple[str, dict[str, str], dict[str, str]]]) -> str:
    """The read-only trip behind the site passcode. ``pages`` are (slug, title, summary)."""
    say = frame.say
    facts = " · ".join(filter(None, [date_span(meta["start"], meta["end"], frame.lang), escape(meta.get("version_label") or "")]))
    rows = "".join(f'<li><a href="/t/{escape(slug)}"><b>{escape(title[frame.lang])}</b><span>{escape(summary[frame.lang])}</span></a></li>'
                   for slug, title, summary in pages)
    title = meta["title"][frame.lang]
    body = (
        f'<h1>{escape(title)}</h1><p class="meta">{facts}</p><p>{say("overview.note")}</p>'
        f'<p><a class="btn primary" href="/app/">{say("overview.open")}</a></p><ul class="triplist">{rows}</ul>'
        f'<form method="post" action="/_gate/logout"><button class="btn">{say("overview.lock")}</button></form>'
    )
    return document(frame, f"{title} · TripWright", body, door=True)
