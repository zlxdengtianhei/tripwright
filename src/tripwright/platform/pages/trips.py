"""Pages about trips: the list, one trip, the fictional example, and the read-only overview behind a passcode."""
from __future__ import annotations

import math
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
from tripwright.platform.place_time import query_allowed
from tripwright.platform.planner.places import clean_area, clean_place_name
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
    coords: tuple[float, float] | None = None  # latitude, longitude when the place is known
    place_name: str = ""  # short place name for the map label, when the stop has a known place
    kind: str = ""  # visit, meal, ride, or anchor; fixed time is booked and visit is hollow, meal is square

    @property
    def pin(self) -> str:
        shape = "pin" if self.fixed else "pin meal" if self.kind == "meal" else "pin visit"
        return f'<span class="{shape}">{self.number}</span>'

    @property
    def key(self) -> str:
        return self.id or f"n{self.number}"


def _in_maps(plan: dict[str, Any], day: dict[str, Any], line: dict[str, Any]) -> tuple[tuple[str, str], ...]:
    """Where a stop is on the map from structured places only: coordinates when known, otherwise a short place name."""
    places = {place.get("id"): place for place in plan.get("places") or []}
    known = [places[one] for one in dict.fromkeys([line.get("place"), line.get("destination"), *(line.get("options") or [])]) if one in places]
    if known:
        out = []
        for place in known[:3]:
            name = str(place.get("name") or place.get("name_local") or "")
            coords = place.get("coords")
            if isinstance(coords, (list, tuple)) and len(coords) == 2:
                out.append((name, google_search(f"{coords[0]},{coords[1]}")))
                continue
            raw = str(place.get("name_local") or place.get("name") or "")
            if outgoing(raw) == HIDDEN or not query_allowed(raw, ""):
                continue
            short = clean_place_name(raw)
            if short:
                out.append((name, google_search(short)))
        return tuple(out)
    if line.get("kind") not in ("visit", "meal"):
        return ()  # a rest, a ride, or words that must not go to a map service
    raw = str(line.get("place") or "")
    if outgoing(raw) == HIDDEN or outgoing(str(line.get("text") or "")) == HIDDEN or not query_allowed(raw, ""):
        return ()
    short = clean_place_name(raw)
    if not short:
        return ()  # free activity prose without an explicit place gets no map search link
    title = plan.get("title")
    near = ""
    for area in [day.get("area"), *(plan.get("areas") or [])]:
        if area and area != title:
            near = clean_area(area)
            if near:
                break
    query = short if not near or near.casefold() in short.casefold() else f"{short} {near}"
    return (("", google_search(query)),)


def _numbered(plan: dict[str, Any]) -> list[tuple[dict[str, Any], list[Stop]]]:
    place_by_id = {place.get("id"): place for place in plan.get("places") or []}
    places = {pid: place.get("name") or place.get("name_local") for pid, place in place_by_id.items()}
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
            place = place_by_id.get(line.get("place") or line.get("destination") or "")
            coords = tuple(place["coords"]) if place and isinstance(place.get("coords"), (list, tuple)) and len(place["coords"]) == 2 else None
            place_name = str(place.get("name") or place.get("name_local") or "") if place else ""
            stops.append(Stop(number, str(line.get("id") or ""), str(start or ""), fixed,
                              " · ".join(dict.fromkeys(str(part) for part in named if part)),
                              " · ".join(filter(None, [", ".join(who), line.get("note")])), hard=line in (day.get("anchors") or []),
                              maps=_in_maps(plan, day, line), source=str(line.get("source") or ""), coords=coords,
                              place_name=place_name, kind=str(line.get("kind") or "")))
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
        anchor = f' id="stop-{escape(stop.key)}"'
        pending = "".join(f'<small class="pending-check">{say("trip.checks.inline", question=question)}</small>'
                          for question in checks_by_stop.get(stop.id, []))
        extra = "".join(extra_by_stop.get(stop.id, []))
        rows.append(
            f'<li{anchor} data-stop-key="{escape(stop.key)}">{stop.pin}<span class="t">{escape(stop.start)}</span><span class="what">{escape(stop.what)}'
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
    days = _numbered(detail["plan"])
    day, stops = days[SHOWN_DAY]
    mini = _map_svg(say, stops, small=True, osm_only=True)
    extra = {"b2": [f'<small class="want-mark">{say("home.sample.want")}</small>']}
    template = escape(say("trip.route.selected", n="{n}"), quote=True)
    preview = (f'<div class="example-map-link" role="group" data-route-map data-selected-template="{template}" '
               f'aria-label="{escape(say("trips.example.title"))}">{mini}</div>' if mini else "")
    flow = (f'<div class="excerpt-flow">{stop_list(say, stops, extra_by_stop=extra)}</div>')
    diff = (
        f'<div class="preview home-preview"><p class="preview-say">{say("home.preview.say")}</p>'
        f'<div class="marks"><del class="tw-rev-old">{say("home.preview.before")}</del>'
        f'<ins class="tw-rev-new">{say("home.preview.after")}</ins></div>'
        f'<p class="muted small">{say("home.preview.note")}</p></div>'
    )
    return (
        f'<section class="excerpt" aria-label="{say("home.day")}">'
        f'<div class="excerpt-head"><h2 class="excerpt-title">{escape(day["title"])}</h2>'
        f'<p class="muted small">{say("home.sample")} · {escape(detail["title"])} · '
        f'<span class="nowrap">{escape(day_label(day["date"], frame.lang))}</span></p></div>'
        f'<div class="excerpt-body">{preview}{flow}</div>{diff}</section>'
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


TRIP_VIEW_SCRIPT = """(function(){
function tileState(el){
if(el.dataset.fallback&&!el.dataset.swapped&&el.complete&&el.naturalWidth>0&&el.naturalWidth<300){
el.dataset.swapped="1";el.src=el.dataset.fallback;return;
}
if(el.complete&&el.naturalWidth===0)el.style.display="none";
}
Array.prototype.forEach.call(document.querySelectorAll(".map-tile"),function(el){
tileState(el);
el.addEventListener("load",function(){tileState(el);});
el.addEventListener("error",function(){el.style.display="none";});
});
function pinKeys(pin){return (pin.dataset.pin||"").split(/\\s+/).filter(function(k){return k;});}
function stopNodes(){return document.querySelectorAll("[data-stop-key],[data-stop],[data-route-stop]");}
function visible(el){return !!(el&&(el.getClientRects?el.getClientRects().length:el.offsetParent));}
function clearSelection(){
Array.prototype.forEach.call(document.querySelectorAll("[data-pin]"),function(pin){pin.classList.remove("active");});
Array.prototype.forEach.call(stopNodes(),function(stop){stop.classList.remove("active");});
Array.prototype.forEach.call(document.querySelectorAll("[data-route-selected]"),function(label){label.textContent="";});
}
function selectPin(root,pin){
var keys=pinKeys(pin);
var same=keys.length&&keys.every(function(k){return pin.classList.contains("active");});
if(same){clearSelection();return;}
clearSelection();
var numbers=pin.dataset.numbers||"";
Array.prototype.forEach.call(document.querySelectorAll("[data-pin]"),function(other){
var overlap=pinKeys(other).some(function(k){return keys.indexOf(k)!==-1;});
if(overlap)other.classList.add("active");
});
Array.prototype.forEach.call(stopNodes(),function(stop){
var k=stop.dataset.stopKey||stop.dataset.stop||stop.dataset.routeStop;
if(k&&keys.indexOf(k)!==-1)stop.classList.add("active");
});
var tpl=root.dataset.selectedTemplate||"";
Array.prototype.forEach.call(document.querySelectorAll("[data-route-selected]"),function(label){
label.textContent=tpl?tpl.replace("{n}",numbers):"";
});
var first=String(keys[0]||"").replace(/"/g,"");
if(!first)return;
var all=document.querySelectorAll('[data-stop-key="'+first+'"], [data-stop="'+first+'"], [data-route-stop="'+first+'"]');
var target=null;
for(var i=0;i<all.length;i++){if(visible(all[i])){target=all[i];break;}}
if(target&&target.scrollIntoView)target.scrollIntoView({block:"center"});
}
document.querySelectorAll("[data-route-map]").forEach(function(root){
root.addEventListener("click",function(e){
var pin=e.target&&e.target.closest?e.target.closest("[data-pin]"):null;
if(pin){selectPin(root,pin);}
});
root.addEventListener("keydown",function(e){
if(e.key!=="Enter"&&e.key!==" ")return;
var pin=e.target&&e.target.closest?e.target.closest("[data-pin]"):null;
if(pin){e.preventDefault();selectPin(root,pin);}
});
});
stopNodes().forEach(function(stop){
stop.addEventListener("click",function(e){
if(e.target&&e.target.closest&&e.target.closest("a,button,input,select,textarea,summary"))return;
var key=stop.dataset.stopKey||stop.dataset.stop||stop.dataset.routeStop;
if(!key)return;
var root=document.querySelector("[data-route-map]");
if(!root)return;
var pin=Array.prototype.slice.call(root.querySelectorAll("[data-pin]")).find(function(candidate){
return pinKeys(candidate).indexOf(key)!==-1;
});
if(pin)selectPin(root,pin);
});
});
})();"""

DASHBOARD_SCRIPT = """(function(){
var form=document.querySelector("[data-create-trip-form]");
if(!form)return;
var start=form.querySelector('[name=start]'),end=form.querySelector('[name=end]');
function iso(d){var pad=function(n){return String(n).padStart(2,"0");};return d.getFullYear()+"-"+pad(d.getMonth()+1)+"-"+pad(d.getDate());}
function addDays(value,n){var d=new Date((value||iso(new Date()))+"T00:00:00");if(isNaN(d.getTime()))d=new Date();d.setDate(d.getDate()+Math.max(1,n)-1);return iso(d);}
function onActivate(node,fn){node.addEventListener("click",fn);node.addEventListener("keydown",function(e){if(e.key==="Enter"||e.key===" "){e.preventDefault();fn();}});}
Array.prototype.forEach.call(form.querySelectorAll("[data-quick-days]"),function(button){
onActivate(button,function(){
var base=(start&&start.value)||iso(new Date());
if(start)start.value=base;
if(end)end.value=addDays(base,parseInt(button.dataset.quickDays,10));
});
});
Array.prototype.forEach.call(form.querySelectorAll("[data-chip-group]"),function(group){
var field=form.querySelector('[name="'+group.dataset.chipGroup+'"]');
Array.prototype.forEach.call(group.querySelectorAll("[data-chip-value]"),function(button){
onActivate(button,function(){
if(field)field.value=button.dataset.chipValue;
Array.prototype.forEach.call(group.querySelectorAll("[data-chip-value]"),function(other){
var on=other===button;other.classList.toggle("active",on);other.setAttribute("aria-pressed",on?"true":"false");
});
});
});
});
})();"""


def _mercator_xy(lat: float, lon: float, zoom: int) -> tuple[float, float]:
    """Web Mercator pixel position at ``zoom`` with 256-pixel tiles."""
    scale = 256.0 * (2 ** zoom)
    x = (lon + 180.0) / 360.0 * scale
    lat = max(-85.05112878, min(85.05112878, lat))
    rad = math.radians(lat)
    y = (1.0 - math.log(math.tan(rad) + 1.0 / math.cos(rad)) / math.pi) / 2.0 * scale
    return x, y


def _map_fit(coords: list[tuple[float, float]], width: int, height: int) -> tuple[int, float, float]:
    """The largest integer zoom (3..16) whose span fits with 64px side and 48px top/bottom margins; one place is z=14."""
    unique = list(dict.fromkeys((round(lat, 6), round(lon, 6)) for lat, lon in coords))
    if len(unique) <= 1:
        zoom, cx, cy = 14, 0.0, 0.0
    else:
        zoom = 3
        for candidate in range(16, 2, -1):
            pts = [_mercator_xy(lat, lon, candidate) for lat, lon in unique]
            xs, ys = [pt[0] for pt in pts], [pt[1] for pt in pts]
            if max(xs) - min(xs) <= width - 128 and max(ys) - min(ys) <= height - 96:
                zoom = candidate
                break
        cx, cy = 0.0, 0.0
    pts = [_mercator_xy(lat, lon, zoom) for lat, lon in unique]
    xs, ys = [pt[0] for pt in pts], [pt[1] for pt in pts]
    cx, cy = (min(xs) + max(xs)) / 2.0, (min(ys) + max(ys)) / 2.0
    return zoom, cx, cy


def _label_width(label: str) -> float:
    return sum(13.0 if ord(ch) > 127 else 7.2 for ch in label)


def _map_svg(say: Say, stops: list[Stop], *, small: bool = False, osm_only: bool = False) -> str:
    """A real Web Mercator basemap (CARTO Voyager raster tiles) with an aligned SVG route and pin overlay.
    The tiles are plain <img> elements positioned in percentages, so the street map and the SVG stay aligned at
    every width; a tile that fails to load is hidden by TRIP_VIEW_SCRIPT and the teal field shows the route."""
    points = [stop for stop in stops if stop.coords]
    if not points:
        return ""
    width, height = (480, 280) if small else (640, 560)
    zoom, center_x, center_y = _map_fit([stop.coords for stop in points if stop.coords], width, height)

    def project(stop: Stop) -> tuple[float, float]:
        lat, lon = stop.coords or (0.0, 0.0)
        wx, wy = _mercator_xy(lat, lon, zoom)
        return round(wx - center_x + width / 2.0, 1), round(wy - center_y + height / 2.0, 1)

    # Tiles covering the canvas, clamped to the world.
    left_x, top_y = center_x - width / 2.0, center_y - height / 2.0
    max_tile = 2 ** zoom - 1
    tx0, tx1 = math.floor(left_x / 256.0), math.floor((left_x + width - 0.01) / 256.0)
    ty0, ty1 = math.floor(top_y / 256.0), math.floor((top_y + height - 0.01) / 256.0)
    tiles = []
    for ty in range(ty0, ty1 + 1):
        for tx in range(tx0, tx1 + 1):
            if not (0 <= tx <= max_tile and 0 <= ty <= max_tile):
                continue
            sub = "abc"[(tx + ty) % 3]
            url = f"https://{sub}.basemaps.cartocdn.com/rastertiles/voyager/{zoom}/{tx}/{ty}@2x.png"
            fallback = f"https://tile.openstreetmap.de/{zoom}/{tx}/{ty}.png"
            left_pct = (tx * 256.0 - left_x) / width * 100.0
            top_pct = (ty * 256.0 - top_y) / height * 100.0
            source = fallback if osm_only else url
            extra = f'data-carto="{url}"' if osm_only else f'data-fallback="{fallback}"'
            tiles.append(
                f'<img class="map-tile" src="{source}" {extra} alt="" loading="eager" decoding="async" '
                f'referrerpolicy="no-referrer" style="left:{left_pct:.3f}%;top:{top_pct:.3f}%;'
                f'width:{256.0 / width * 100.0:.3f}%;height:{256.0 / height * 100.0:.3f}%">'
            )

    # One cluster per shared coordinate; order follows the day.
    clusters: list[dict[str, Any]] = []
    by_coord: dict[tuple[float, float], dict[str, Any]] = {}
    for stop in points:
        key = (round(stop.coords[0], 5), round(stop.coords[1], 5)) if stop.coords else (0.0, 0.0)
        if key in by_coord:
            by_coord[key]["stops"].append(stop)
        else:
            x, y = project(stop)
            cluster = {"stops": [stop], "x": x, "y": y}
            by_coord[key] = cluster
            clusters.append(cluster)

    route: list[tuple[float, float]] = []
    for cluster in clusters:
        point = (cluster["x"], cluster["y"])
        if not route or route[-1] != point:
            route.append(point)
    line = " ".join(f"{x},{y}" for x, y in route)
    arrow = ""
    if len(route) >= 2:
        (x1, y1), (x2, y2) = route[-2], route[-1]
        length = math.hypot(x2 - x1, y2 - y1)
        if length > 0:
            ux, uy = (x2 - x1) / length, (y2 - y1) / length
            size = 10 if not small else 8
            reach = 18 if not small else 16
            tip = (x2 - ux * reach, y2 - uy * reach)
            base = (tip[0] - ux * size, tip[1] - uy * size)
            px, py = -uy * size * 0.55, ux * size * 0.55
            arrow = (f'<polygon class="map-arrow" points="{tip[0]:.1f},{tip[1]:.1f} '
                     f'{base[0] + px:.1f},{base[1] + py:.1f} {base[0] - px:.1f},{base[1] - py:.1f}"></polygon>')

    pins, labels, placed = [], [], []
    for cluster in clusters:
        cx, cy = cluster["x"], cluster["y"]
        members = cluster["stops"]
        numbers_text = "·".join(str(stop.number) for stop in members)
        keys = " ".join(stop.key for stop in members)
        label = next((stop.place_name.strip() for stop in members if stop.place_name.strip()), "")
        if not label:
            label = members[0].what.strip().split(" · ")[0]
        label = label if len(label) <= 30 else label[:29] + "…"
        booked = any(stop.fixed for stop in members)
        meal = all(stop.kind == "meal" and not stop.fixed for stop in members)
        kind_class = "meal" if meal else ("booked" if booked else "visit")
        if meal:
            shape = (f'<rect class="pin-dot meal" x="{cx - 12:.1f}" y="{cy - 12:.1f}" width="24" height="24" rx="6"></rect>')
            half = 12.0
        elif len(members) > 1:
            box_w = max(28.0, len(numbers_text) * 8.2 + 15.0)
            shape = (f'<rect class="pin-dot {kind_class}" x="{cx - box_w / 2:.1f}" y="{cy - 12:.1f}" '
                     f'width="{box_w:.1f}" height="24" rx="10"></rect>')
            half = box_w / 2.0
        else:
            shape = f'<circle class="pin-dot {kind_class}" cx="{cx:.1f}" cy="{cy:.1f}" r="12"></circle>'
            half = 12.0
        aria = f"{numbers_text}. {escape(label)}"
        halo = f'<circle class="pin-halo" cx="{cx:.1f}" cy="{cy:.1f}" r="18"></circle>'
        pins.append(
            f'<g class="route-pin {kind_class}" data-pin="{escape(keys)}" data-numbers="{escape(numbers_text)}" '
            f'tabindex="0" role="button" aria-label="{aria}"><title>{aria}</title>{halo}{shape}'
            f'<text x="{cx:.1f}" y="{cy + 4.5:.1f}" text-anchor="middle">{escape(numbers_text)}</text></g>'
        )
        if label:
            text_w = _label_width(label)
            gap = 6.0
            right_x, left_x = cx + half + gap, cx - half - gap
            prefer_left = cx >= width / 2
            if prefer_left and left_x - text_w >= 4:
                tx, anchor = left_x, "end"
            elif not prefer_left and right_x + text_w <= width - 4:
                tx, anchor = right_x, "start"
            elif right_x + text_w <= width - 4:
                tx, anchor = right_x, "start"
            elif left_x - text_w >= 4:
                tx, anchor = left_x, "end"
            elif cx < width / 2:
                tx, anchor = max(4.0, min(width - 4 - text_w, right_x)), "start"
            else:
                tx, anchor = min(width - 4, max(4 + text_w, left_x)), "end"
            x0, x1 = (tx, tx + text_w) if anchor == "start" else (tx - text_w, tx)
            ty = cy + 4.5
            for offset in (0.0, -18.0, 18.0, -36.0, 36.0):
                candidate_y = max(14.0, min(height - 8.0, ty + offset))
                if not any(abs(candidate_y - oy) < 17 and x0 < ox1 and x1 > ox0 for ox0, ox1, oy in placed):
                    ty = candidate_y
                    break
            placed.append((x0, x1, ty))
            labels.append(
                f'<text class="map-label" x="{tx:.1f}" y="{ty:.1f}" text-anchor="{anchor}">{escape(label)}</text>'
            )

    credit = (
        '<span class="map-credit"><a href="https://www.openstreetmap.org/copyright" target="_blank" '
        'rel="noopener noreferrer">© OpenStreetMap</a> · '
        '<a href="https://carto.com/attributions" target="_blank" rel="noopener noreferrer">© CARTO</a></span>'
    )
    return (
        f'<div class="map-frame" style="aspect-ratio:{width}/{height}">'
        f'<div class="map-tiles" aria-hidden="true">{"".join(tiles)}</div>'
        f'<svg class="route-map{" mini" if small else ""}" viewBox="0 0 {width} {height}" preserveAspectRatio="xMidYMid meet" role="img" '
        f'aria-label="{escape(say("trip.route.title"))}">'
        + (f'<polyline class="map-line-shadow" points="{line}"></polyline>'
           f'<polyline class="map-line" points="{line}"></polyline>{arrow}' if line else "")
        + "".join(pins) + "".join(labels) + "</svg>" + credit + "</div>"
    )

def _route_panel(say: Say, stops: list[Stop]) -> str:
    svg = _map_svg(say, stops)
    mapped = sum(1 for stop in stops if stop.coords)
    note = f'<p class="muted small">{say("trip.route.no_coords")}</p>' if mapped < len(stops) else ""
    rows = []
    for stop in stops:
        map_links = _map_links(say, stop)
        rows.append(
            f'<li id="stop-{escape(stop.key)}" class="route-stop" data-route-stop="{escape(stop.key)}" data-number="{stop.number}">'
            f'{stop.pin}<span class="t">{escape(stop.start)}</span><span class="what">{escape(stop.what)}'
            f'{f"<small>{escape(stop.note)}</small>" if stop.note else ""}{map_links}</span></li>'
        )
    template = escape(say("trip.route.selected", n="{n}"), quote=True)
    return (
        f'<div class="route-inner" data-route-map data-selected-template="{template}">'
        f'{svg}{note}<p class="muted small route-selected" data-route-selected aria-live="polite"></p>'
        f'<ol class="route-stops">{"".join(rows)}</ol></div>'
    )


def _map_panel(say: Say, stops: list[Stop]) -> str:
    """The interactive route map always shown beside the day view, whether or not there is a full route view below."""
    svg = _map_svg(say, stops)
    if not svg:
        return ""
    template = escape(say("trip.route.selected", n="{n}"), quote=True)
    title = say("trip.map.panel")
    return (
        f'<section class="trip-map-panel" aria-label="{escape(title)}"><h2>{escape(title)}</h2>'
        f'<div class="route-inner" data-route-map data-map-panel data-selected-template="{template}">'
        f'{svg}<p class="muted small route-selected" data-route-selected aria-live="polite"></p></div></section>'
    )


def _view_tabs(say: Say, base: str, view: str) -> str:
    links = []
    for key, label, href in (("day", "trip.view.day", base), ("table", "trip.view.table", f"{base}/table"),
                             ("route", "trip.view.route", f"{base}/route")):
        current = ' aria-current="page"' if key == view else ""
        links.append(f'<a class="view-tab" href="{escape(href)}" data-view-tab="{key}"{current}>{escape(say(label))}</a>')
    return f'<nav class="view-tabs" aria-label="{escape(say("trip.view.label"))}" data-trip-views>{"".join(links)}</nav>'

def _trip_views(frame: Frame, detail: dict[str, Any], shown_days: list[tuple[dict[str, Any], list[Stop]]], stops: list[Stop], *,
                guides_href: str = "", checks_by_stop: dict[str, list[str]] | None = None, view: str = "day", base: str = "/example") -> str:
    say = frame.say
    checks_by_stop = checks_by_stop or {}
    blocks = "".join(
        f'<article class="day-block" id="{escape(str(day.get("date") or ""))}">{_day_heading(day, frame.lang)}'
        f'{stop_list(say, day_stops, guides_href=guides_href, checks_by_stop=checks_by_stop) if day_stops else ""}</article>'
        for day, day_stops in shown_days
    )
    links = "".join(f'<a href="#{escape(str(day.get("date") or ""))}">{escape(day_label(day.get("date"), frame.lang))}</a>'
                    for day, _ in shown_days)
    day_nav = f'<nav class="day-nav" aria-label="{say("trip.plan")}">{links}</nav>' if shown_days else ""
    table_rows = []
    for day, day_stops in shown_days:
        day_text = day_label(day.get("date"), frame.lang)
        for stop in day_stops:
            map_links = _map_links(say, stop)
            table_rows.append(
                f'<tr id="stop-{escape(stop.key)}" data-stop="{escape(stop.key)}"><td data-label="{escape(say("trip.table.date"))}">{escape(day_text)}</td>'
                f'<td data-label="{escape(say("trip.table.time"))}"><span class="t">{escape(stop.start)}</span></td>'
                f'<td data-label="{escape(say("trip.table.what"))}">{escape(stop.what)}'
                f'{f"<small>{escape(stop.note)}</small>" if stop.note else ""}</td>'
                f'<td data-label="{escape(say("trip.table.place"))}">{map_links}</td></tr>'
            )
    table = (
        f'<div class="table-scroll"><table class="compare trip-table"><thead><tr>'
        f'<th>{say("trip.table.date")}</th><th>{say("trip.table.time")}</th><th>{say("trip.table.what")}</th><th>{say("trip.table.place")}</th>'
        f'</tr></thead><tbody>{"".join(table_rows)}</tbody></table></div>'
    )
    tabs = _view_tabs(say, base, view)
    if view == "route":
        content = _route_panel(say, stops)
    elif view == "table":
        content = table
    else:
        content = f'<div class="trip-view" data-view-panel="day">{day_nav}{blocks}</div>'
        return f'<div class="trip-views">{tabs}{content}</div><script>{TRIP_VIEW_SCRIPT}</script>'
    return f'<div class="trip-views">{tabs}<div class="trip-view" data-view-panel="{escape(view)}">{content}</div></div><script>{TRIP_VIEW_SCRIPT}</script>'


def _trip_view(frame: Frame, detail: dict[str, Any], *, before: str, badge: str = "", sub_note: str = "", left_before: str = "",
               aside_before: str = "", aside_after: str = "", guides_href: str = "", planning: dict[str, Any] | None = None,
               updating: bool = False, view: str = "day") -> str:
    say, plan = frame.say, detail.get("plan") or {}
    days = _numbered(plan)
    shown_days = [(day, day_stops) for day, day_stops in days
                  if day_stops or (day.get("title") and day.get("title") != day.get("date"))]
    stops = [stop for _, day_stops in shown_days for stop in day_stops]
    open_now = bool(planning and str(planning.get("state") or "") in ("waiting", "working"))
    span = date_span(str(plan.get("start") or ""), str(plan.get("end") or ""), frame.lang)
    version = int(detail.get("version") or 0)
    if stops:
        meta = " · ".join(filter(None, [span, _count(say, len(shown_days)), say("trip.version", n=version)]))
    elif open_now or days:
        meta = span
    else:
        meta = say("trip.unsaved")
    if plan.get("timezone") == "UTC":
        meta += f'<br>{say("trip.zone.unknown")}'

    status_badge = badge
    if open_now:
        status_badge += f' <span class="tag updating">{say("trip.planning.badge")}</span>'
    if updating:
        status_badge += f' <span class="tag updating">{say("trip.updating.badge")}</span>'
    checks_by_stop, check_rows = _pending_checks(detail, stops)
    base = f'/trips/{detail["trip_id"]}' if detail.get("trip_id") else "/example"
    if stops:
        plan_body = _trip_views(frame, detail, shown_days, stops, guides_href=guides_href, checks_by_stop=checks_by_stop, view=view, base=base)
    elif open_now:
        plan_body = ""
    else:
        plan_body = f'<p class="notice empty-plan">{say("trips.empty.plan" if planning is not None else "trips.empty.plan.manual")}</p>'
    wants = want_list(say, detail, stops) if detail.get("items") else f'<p class="muted">{say("trip.wants.none")}</p>'
    checks = f'<section><h2>{say("trip.checks")}</h2><ul class="wants links">{check_rows}</ul></section>' if check_rows else ""
    map_panel = _map_panel(say, stops) if view in ("day", "table") and any(stop.coords for stop in stops) else ""
    split_class = "split with-map" if map_panel else "split"
    view_label = {"day": "trip.view.day", "table": "trip.view.table", "route": "trip.view.route"}[view]
    plan_heading = "" if open_now and not stops else f'<h2>{escape(say(view_label))}</h2>'
    return (
        f'{before}<h1>{escape(str(detail.get("title") or ""))}{status_badge}</h1><p class="meta" data-trip-version="V{version}">{meta}</p>{sub_note}'
        f'<div class="{split_class}">{map_panel}<section class="split-main">{left_before}{plan_heading}{plan_body}</section><div class="aside">{aside_before}'
        f'<section><h2>{say("trip.wants")}</h2>{wants}</section>{checks}{aside_after}</div></div>'
    )


def render_example(frame: Frame, view: str = "day") -> str:
    say, detail = frame.say, example_trip(frame.lang)
    start = f'<p class="start"><a class="btn primary" href="/auth/login">{say("home.start")}</a></p>' if frame.can_sign_in and not frame.signed_in else ""
    badge = f' <span class="tag">{say("example.badge")}</span>'
    sub_note = f'<p class="muted small example-sub">{say("example.note.short")}</p>'
    body = _trip_view(frame, detail, before="", badge=badge, sub_note=sub_note, aside_after=start, view=view)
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
        f'<label>{say("trip.add.place")}<input name="add_block_place" maxlength="120" value="{kept("add_block_place")}" placeholder="{say("trip.add.place.eg")}"></label>'
        f'<div><button class="btn primary">{say("trip.add.go")}</button></div></form></div>'
        f'<div class="edit-block"><h3>{say("trip.want")}</h3><form class="fields" {action}>'
        f'<label>{say("trip.want.what")}<input name="add_requirement" maxlength="300" value="{kept("add_requirement")}" placeholder="{say("trip.want.eg")}" required></label>'
        f'<div><button class="btn primary">{say("trip.want.go")}</button></div></form></div>{drop}'
        + (f'<p class="muted small">{say("trip.more")}</p>' if frame.apps else "") + "</details>"
    )


def render_trip(frame: Frame, detail: dict[str, Any], *, error: str = "", facts: dict[str, Any] | None = None,
                values: dict[str, str] | None = None, asked: Asked | None = None, guides_count: int | None = None,
                planning: dict[str, Any] | None = None, allowance: dict[str, Any] | None = None,
                plan_error: str = "", guide_notices: list[str] | None = None, view: str = "day") -> str:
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
    if asked is not None and allowance is not None and asked.changes_left is not None:
        asked = Asked(asked.vendor, draft=asked.draft, undo=asked.undo, changes_left=asked.changes_left,
                      unlimited=asked.unlimited, total=int(allowance.get("total") or 5), versions=asked.versions)
    asking_html = ask_section(frame, detail["trip_id"], int(detail.get("version") or 0), asked, error=error if about_sentence else "",
                              sentence=values.get("sentence", "")) if by_sentence else ""
    forms = _change_forms(frame, detail, "" if about_sentence else error, facts or {}, values, title="trip.change.self")
    views = "".join(
        f'<a href="{escape(canvas["hosted_path"])}">{escape(_in_language(canvas.get("title"), frame.lang) or canvas["slug"])}</a>'
        for canvas in detail.get("canvases") or []
    )
    others = (f'<section><h2>{say("trip.pages")}</h2><div class="views">{guides_link}'
              f'<a href="/app/?trip={trip_id}">{say("trip.app")}</a>{views}</div></section>')
    updating = bool(asked is not None and asked.draft is not None) or bool(detail.get("updating"))
    sub_note = ""
    if guide_notices:
        separator = "；" if frame.lang == "zh" else "; "
        sub_note = (f'<p class="alert" role="alert" data-guide-errors>'
                    f'{say("trip.guides.failed", detail=separator.join(guide_notices))}</p>')
    body = _trip_view(frame, detail, before=f'<p class="crumb"><a href="/">{say("trip.back")}</a></p>', sub_note=sub_note,
                     left_before=planning_html, aside_before=asking_html, aside_after=others + forms, planning=planning,
                     updating=updating, guides_href=f"/trips/{trip_id}/guides" if guides_count is not None else "", view=view)
    body += f'<p class="ends"><a href="/trips/{trip_id}/delete">{say("delete.trip.link")}</a></p>'
    if planning_html or asking_html:
        body += f"<script>{WAIT_SCRIPT}</script>"
    return document(frame, f'{detail["title"]} · TripWright', body)


def _in_language(title: Any, lang: str) -> str:
    return str(title.get(lang) or "") if isinstance(title, dict) else str(title or "")


def render_dashboard(frame: Frame, trips: list[dict[str, Any]], *, just_deleted: str = "", error: str = "",
                     values: dict[str, str] | None = None, other_sign_ins: list[str] = (), can_plan: bool = False,
                     plans_left: int | None = None, unlimited: bool = False, total: int = 5,
                     deleted_trips: list[dict[str, Any]] | None = None, planning_ids: frozenset[str] | set[str] | tuple[str, ...] = (),
                     updating_ids: frozenset[str] | set[str] | tuple[str, ...] = (),
                     just_restored: str = "", just_purged: str = "", guides_on: bool = True) -> str:
    """The signed-in home page: trips with status and delete, recently deleted trips, a new-trip form with inline guides,
    quick defaults and a direct example card. ``other_sign_ins`` names sign-ins a new empty account may have used before."""
    say, kept = frame.say, {name: escape(value) for name, value in (values or {}).items()}
    planning_ids, updating_ids = set(planning_ids), set(updating_ids)
    rows = []
    for trip in trips:
        tid = escape(str(trip["trip_id"]))
        badges = ""
        if str(trip["trip_id"]) in planning_ids or trip.get("planning"):
            badges += f'<span class="tag updating">{say("trips.planning")}</span>'
        if str(trip["trip_id"]) in updating_ids or trip.get("updating"):
            badges += f'<span class="tag updating">{say("trips.updating")}</span>'
        if badges:
            badges = f'<span class="trip-tags">{badges}</span>'
        meta = " · ".join(filter(None, [
            date_span(str(trip.get("start") or ""), str(trip.get("end") or ""), frame.lang),
            _count(say, int(trip["days_count"])) if trip.get("days_count") else say("trip.unsaved"),
            escape(", ".join(str(area) for area in trip.get("areas") or [] if area != trip["title"])),
            say("trip.version", n=int(trip.get("version") or 0)) if int(trip.get("version") or 0) else "",
        ]))
        rows.append(
            f'<li class="trip-item"><a href="/trips/{tid}"><span class="trip-row"><b>{escape(str(trip["title"]))}</b>'
            f'<span data-trip-version="V{int(trip.get("version") or 0)}">{meta}</span>{badges}</span>'
            f'<span class="go" aria-hidden="true">→</span></a>'
            f'<a class="trip-delete" href="/trips/{tid}/delete">{say("trips.delete")}</a></li>'
        )
    before = f'<p class="notice">{say("trips.empty.before", others=either(frame, other_sign_ins))}</p>' if other_sign_ins else ""
    if rows:
        listing = f'<ul class="triplist">{"".join(rows)}</ul>'
    else:
        listing = f'<p class="notice">{say("trips.empty.new")}</p>{before}'
    plan_label = (say("trips.plan.unlimited") if unlimited
                  else say("trips.plan", left=plans_left if plans_left is not None else 0, total=total))
    allowance_note = ""
    if not unlimited and plans_left is not None:
        allowance_note = (f'<p class="muted small plan-left" data-plan-left>'
                          f'{say("account.allowance.total", left=plans_left, total=total)}</p>')
    travelers = kept.get("travelers", "1")
    pace = kept.get("pace", "")
    traveler_chips = "".join(
        f'<span class="chip{(" active" if travelers == value else "")}" role="button" tabindex="0" data-chip-value="{value}" '
        f'aria-pressed="{"true" if travelers == value else "false"}">{say(f"trips.travelers.{label_key}")}</span>'
        for value, label_key in (("1", "1"), ("2", "2"), ("family", "family"), ("friends", "friends"))
    )
    pace_chips = "".join(
        f'<span class="chip{(" active" if pace == value else "")}" role="button" tabindex="0" data-chip-value="{value}" '
        f'aria-pressed="{"true" if pace == value else "false"}">{say(f"trips.pace.{value}")}</span>'
        for value in ("relaxed", "medium", "packed")
    )
    form = (
        f'<section class="panel" id="new-trip"><h2>{say("trips.new")}</h2>{form_error(frame, error)}'
        f'<form class="fields" method="post" action="/trips/new" enctype="multipart/form-data" data-create-trip-form="1">'
        f'<label>{say("trips.name")}<input name="title" maxlength="90" value="{kept.get("title", "")}" placeholder="{say("trips.name.eg")}"></label>'
        f'<div class="field-group"><span class="field-label">{say("trips.dates")}</span>'
        f'<div class="quick-dates" data-quick-dates><span class="muted small">{say("trips.quick.dates")}</span>'
        f'<span class="chip" role="button" tabindex="0" data-quick-days="3">{say("trips.quick.3")}</span>'
        f'<span class="chip" role="button" tabindex="0" data-quick-days="5">{say("trips.quick.5")}</span>'
        f'<span class="chip" role="button" tabindex="0" data-quick-days="7">{say("trips.quick.7")}</span></div>'
        f'<div class="pair"><label>{say("trips.start")}<input type="date" name="start" value="{kept.get("start", "")}" required></label>'
        f'<label>{say("trips.end")}<input type="date" name="end" value="{kept.get("end", "")}" required></label></div></div>'
        f'<label>{say("trips.areas")}<input name="areas" value="{kept.get("areas", "")}" placeholder="{say("trips.areas.eg")}" required></label>'
        f'<div class="field-group"><label>{say("trips.travelers")}'
        f'<input type="hidden" name="travelers" value="{travelers}"><span class="chips" data-chip-group="travelers">{traveler_chips}</span></label>'
        f'<span class="muted small">{say("trips.travelers.note")}</span></div>'
        f'<div class="field-group"><label>{say("trips.pace")}'
        f'<input type="hidden" name="pace" value="{pace}"><span class="chips" data-chip-group="pace">{pace_chips}</span></label>'
        f'<span class="muted small">{say("trips.pace.note")}</span></div>'
        f'<label>{say("trips.wants")}<textarea name="requirements" rows="3" placeholder="{say("trips.wants.eg")}">{kept.get("requirements", "")}</textarea></label>'
        + (f'<details class="inline-guides"{(" open" if kept.get("guide_text") or kept.get("guide_link") else "")}><summary>{say("trips.guides.inline")}</summary>'
           f'<p class="muted small">{say("trips.guides.note")}</p>'
           f'<label>{say("trips.guides.text")}<textarea name="guide_text" rows="3">{kept.get("guide_text", "")}</textarea></label>'
           f'<label>{say("trips.guides.link")}<input type="url" name="guide_link" value="{kept.get("guide_link", "")}" placeholder="https://"></label>'
           f'<label>{say("trips.guides.file")}<input type="file" name="guide_file" accept=".jpg,.jpeg,.png,.webp,.heic,.pdf,.docx,.txt,.md,.zip"></label>'
           f'</details>' if guides_on else "")
        + allowance_note
        + (f'<label class="check"><input type="checkbox" name="plan" value="true">{plan_label}</label>' if can_plan else "")
        + f'<div><button class="btn primary" type="submit" data-create-submit>{say("trips.create")}</button></div></form></section>'
    )
    example = example_trip(frame.lang)
    example_stops = [stop for _, day_stops in _numbered(example["plan"]) for stop in day_stops]
    mini = _map_svg(say, example_stops, small=True)
    example_card = (
        f'<section class="part home-example"><h2>{say("trips.example.title")}</h2>'
        f'<div class="example-card">{mini}<p>{say("trips.example.note")}</p>'
        f'<p><a class="btn" href="/example">{say("nav.example")}</a></p></div></section>'
    )
    deleted = list(deleted_trips or [])
    deleted_rows = "".join(
        f'<li class="deleted-row"><span><b>{escape(str(trip.get("title") or trip["trip_id"]))}</b> '
        f'<small class="muted">{escape(date_span(str(trip.get("start") or ""), str(trip.get("end") or ""), frame.lang))}</small></span>'
        f'<span class="deleted-actions">'
        f'<form method="post" action="/trips/{escape(str(trip["trip_id"]))}/restore"><button class="btn">{say("trips.deleted.restore")}</button></form>'
        f'<form method="post" action="/trips/{escape(str(trip["trip_id"]))}/purge"><button class="btn">{say("trips.deleted.purge")}</button></form>'
        f'</span></li>'
        for trip in deleted
    )
    deleted_html = (
        f'<details class="deleted-trips" id="recently-deleted"><summary>{say("trips.deleted.title")} ({len(deleted)})</summary>'
        f'<p class="muted small">{say("trips.deleted.note")}</p>'
        + (f'<ul class="deleted-list">{deleted_rows}</ul>' if deleted_rows else f'<p class="muted">{say("trips.deleted.empty")}</p>')
        + '</details>'
    )
    done_parts = []
    if just_deleted == "1":
        done_parts.append(f'<p class="notice" role="status">{say("delete.trip.done")}</p>')
    elif just_deleted == "later":
        done_parts.append(f'<p class="notice" role="status">{say("delete.trip.later")}</p>')
    if just_restored == "1":
        done_parts.append(f'<p class="notice" role="status">{say("trips.restored")}</p>')
    if just_purged == "1":
        done_parts.append(f'<p class="notice" role="status">{say("trips.purged")}</p>')
    elif just_purged == "later":
        done_parts.append(f'<p class="notice" role="status">{say("delete.trip.later")}</p>')
    done = "".join(done_parts)
    connect = f'<p class="muted small">{say("trips.connect")}</p>' if frame.apps else ""
    body = (
        f'<h1>{say("trips.title")}</h1>{done}'
        f'<section class="part" id="my-trips"><h2>{say("trips.mine")}</h2>{listing}{connect}</section>'
        f'{example_card}{form}{deleted_html}<script>{DASHBOARD_SCRIPT}</script><script>{TRIP_VIEW_SCRIPT}</script>'
    )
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
