"""Pages about trips: the list, one trip, the fictional example, and the read-only overview behind a passcode."""
from __future__ import annotations

import math
import re
import unicodedata
from dataclasses import dataclass
from datetime import date
from html import escape
from typing import Any
from urllib.parse import quote_plus

from tripwright.platform.change_model import HIDDEN, outgoing
from tripwright.platform.pages.changes import WAIT_SCRIPT, Asked, ask_section
from tripwright.platform.pages.email import either
from tripwright.platform.pages.example import SHOWN_DAY, example_trip
from tripwright.platform.pages.layout import Frame, document
from tripwright.platform.pages.planning import render_planning
from tripwright.platform.pages.text import Say, date_span, day_label, refusal
from tripwright.platform.place_time import PLACE_ABBREVIATIONS, query_allowed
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
    day_index: int = 0  # which day of the trip this stop belongs to (0-based)
    day_date: str = ""  # the day's ISO date, for day highlighting and day-tone styling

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
    for day_index, day in enumerate(plan.get("days") or []):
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
                              place_name=place_name, kind=str(line.get("kind") or ""),
                              day_index=day_index, day_date=str(day.get("date") or "")))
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
        side = _map_links(say, stop) if len(stop.maps) == 1 else ""
        inner = "" if side else _map_links(say, stop)
        rows.append(
            f'<li{anchor} data-stop-key="{escape(stop.key)}" data-day-date="{escape(stop.day_date)}">{stop.pin}<span class="t">{escape(stop.start)}</span><span class="what">{escape(stop.what)}'
            f'{f"<small>{escape(stop.note)}</small>" if stop.note else ""}{source(stop)}{inner}{pending}{extra}</span>{side}</li>'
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
    mini = _map_svg(say, stops, small=True, interactive=False, href="/example")
    extra = {"b2": [f'<small class="want-mark">{say("home.sample.want")}</small>']}
    preview = f'<div class="example-map-link">{mini}</div>' if mini else ""
    diff = (
        f'<div class="preview home-preview"><p class="preview-say">{say("home.preview.say")}</p>'
        f'<div class="marks"><del class="tw-rev-old">{say("home.preview.before")}</del>'
        f'<ins class="tw-rev-new">{say("home.preview.after")}</ins></div>'
        f'<p class="muted small">{say("home.preview.note")}</p></div>'
    )
    flow = (f'<div class="excerpt-flow">{stop_list(say, stops, extra_by_stop=extra)}{diff}</div>')
    return (
        f'<section class="excerpt" aria-label="{say("home.day")}">'
        f'<div class="excerpt-head"><h2 class="excerpt-title">{escape(day["title"])}</h2>'
        f'<p class="muted small">{say("home.sample")} · {escape(detail["title"])} · '
        f'<span class="nowrap">{escape(day_label(day["date"], frame.lang))}</span></p></div>'
        f'<div class="excerpt-body">{preview}{flow}</div></section>'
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


TRIP_VIEW_SCRIPT = r"""(function(){
function pinKeys(pin){return (pin.dataset.pin||"").split(/\s+/).filter(function(k){return k;});}
function stopKey(node){return node.dataset.stopKey||node.dataset.stop||node.dataset.routeStop||"";}
function stopNodes(){return document.querySelectorAll("[data-stop-key],[data-stop],[data-route-stop]");}
function visible(el){return !!(el&&(el.getClientRects?el.getClientRects().length:el.offsetParent));}
function mapScope(root){return root.querySelector(".map-frame")||root;}
function applyDay(root,day){
root.dataset.activeDay=day||"";
var scope=mapScope(root);
Array.prototype.forEach.call(scope.querySelectorAll("[data-day-date]"),function(el){
el.classList.toggle("day-off",!!day&&el.dataset.dayDate!==day);
});
Array.prototype.forEach.call(scope.querySelectorAll("[data-days]"),function(el){
var days=(el.dataset.days||"").split(/\s+/).filter(function(k){return k;});
el.classList.toggle("day-off",!!day&&days.indexOf(day)===-1);
});
Array.prototype.forEach.call(scope.querySelectorAll(".map-day-bridge"),function(el){el.classList.toggle("day-off",!!day);});
Array.prototype.forEach.call(root.querySelectorAll("[data-day-filter]"),function(btn){
var on=(btn.dataset.dayFilter==="all"&&!day)||btn.dataset.dayFilter===day;
btn.setAttribute("aria-pressed",on?"true":"false");btn.classList.toggle("active",on);
});
}
function clearSelection(){
Array.prototype.forEach.call(document.querySelectorAll("[data-pin]"),function(pin){pin.classList.remove("active");});
Array.prototype.forEach.call(stopNodes(),function(stop){stop.classList.remove("active");});
Array.prototype.forEach.call(document.querySelectorAll("[data-route-selected]"),function(label){label.textContent="";});
}
function setSelected(root,numbers){
var tpl=root.dataset.selectedTemplate||"";
Array.prototype.forEach.call(root.querySelectorAll("[data-route-selected]"),function(label){
label.textContent=tpl?tpl.replace("{n}",numbers):"";
});
}
function matchingStops(keys,day){
var out=[];var nodes=stopNodes();
for(var i=0;i<nodes.length;i++){
var node=nodes[i];if(keys.indexOf(stopKey(node))===-1)continue;
if(day&&(node.dataset.dayDate||"")!==day)continue;
out.push(node);
}
return out;
}
function findStop(keys,day){
var nodes=matchingStops(keys,day);
for(var i=0;i<nodes.length;i++){if(visible(nodes[i]))return nodes[i];}
if(nodes.length)return nodes[0];
if(day){var all=matchingStops(keys,"");for(var j=0;j<all.length;j++){if(visible(all[j]))return all[j];}if(all.length)return all[0];}
return null;
}
function inView(rect){
return rect.top>=0&&rect.bottom<=window.innerHeight&&rect.left>=0&&rect.right<=window.innerWidth;
}
function selectPin(root,pin){
var keys=pinKeys(pin);
if(!keys.length)return;
var active=root.dataset.activeDay||"";
var days=(pin.dataset.days||"").split(/\s+/).filter(function(k){return k;});
if(days.length===1){if(active!==days[0]){applyDay(root,days[0]);active=days[0];}}
else if(days.length>1&&active&&days.indexOf(active)===-1){applyDay(root,days[0]);active=days[0];}
var targets=matchingStops(keys,active);
var same=pin.classList.contains("active")&&targets.length>0&&targets.every(function(s){return s.classList.contains("active");});
if(same){clearSelection();return;}
clearSelection();
var numbers=pin.dataset.numbers||"";
Array.prototype.forEach.call(root.querySelectorAll("[data-pin]"),function(other){
var overlap=pinKeys(other).some(function(k){return keys.indexOf(k)!==-1;});
if(overlap)other.classList.add("active");
});
Array.prototype.forEach.call(targets,function(stop){stop.classList.add("active");});
setSelected(root,numbers);
var target=findStop(keys,active);
if(target&&!inView(target.getBoundingClientRect())&&target.scrollIntoView)target.scrollIntoView({block:"center"});
}
function selectStop(stop){
var key=stopKey(stop);
if(!key)return;
var root=document.querySelector("[data-route-map]");
if(!root)return;
var day=stop.dataset.dayDate||"";
var wasActive=stop.classList.contains("active");
if(day){applyDay(root,day);}else{day=root.dataset.activeDay||"";}
clearSelection();
if(wasActive)return;
var pins=Array.prototype.slice.call(root.querySelectorAll("[data-pin]"));
var pin=pins.find(function(candidate){return pinKeys(candidate).indexOf(key)!==-1;});
if(!pin){
Array.prototype.forEach.call(stopNodes(),function(node){
if(stopKey(node)===key&&(!day||(node.dataset.dayDate||"")===day))node.classList.add("active");
});
return;
}
var keys=pinKeys(pin);
Array.prototype.forEach.call(stopNodes(),function(node){
if(stopKey(node)===key&&(!day||(node.dataset.dayDate||"")===day))node.classList.add("active");
});
Array.prototype.forEach.call(pins,function(other){
var overlap=pinKeys(other).some(function(k){return keys.indexOf(k)!==-1;});
if(overlap)other.classList.add("active");
});
setSelected(root,pin.dataset.numbers||"");
var frame=root.querySelector(".map-frame");
if(!frame)return;
var active=root.querySelector(".route-pin.active")||pin;
var fr=frame.getBoundingClientRect(),pr=active.getBoundingClientRect();
var topBar=document.querySelector(".top");
var safeTop=topBar?Math.max(0,topBar.getBoundingClientRect().bottom):0;
if(pr.top<safeTop||pr.bottom>window.innerHeight||fr.bottom<safeTop+80||fr.top>window.innerHeight-40){
if(frame.scrollIntoView)frame.scrollIntoView({block:"center"});
pr=active.getBoundingClientRect();
if(pr.top<safeTop){window.scrollBy(0,pr.top-safeTop-16);}
}
}
function topBarBottom(){
var topBar=document.querySelector(".top");
return topBar?Math.max(0,topBar.getBoundingClientRect().bottom):0;
}
function scrollToDayHeading(day){
var block=document.getElementById(day);
if(!block)return;
var heading=block.querySelector("h3")||block;
var y=heading.getBoundingClientRect().top+(window.pageYOffset||document.documentElement.scrollTop)-topBarBottom()-8;
window.scrollTo(0,Math.max(0,y));
}
function cleanFlightPlace(raw){
var s=String(raw||"");
if(/[\r\n]/.test(s))return "";
if(typeof s.normalize==="function")s=s.normalize("NFKC");
var v=s.split(/\s+/).filter(function(part){return part;}).join(" ");
if(!v||Array.from(v).length>40)return "";
if(/[\x00-\x1f\x7f<>]/.test(v))return "";
if(/[\u3002\uff01\uff1f!?\uff1b;]/.test(v))return "";
if(/[\u3001\uff0c,]/.test(v))return "";
if(v.indexOf("@")!==-1)return "";
if(/(?:https?:\/\/|www\.|:\/\/|\b[a-z0-9-]+\.(?:com|net|org|io|cn|de|at|test|example)\b)/i.test(v))return "";
if(/(?:\u95e8\u7981|\u5bc6\u7801|\u9a8c\u8bc1\u7801|\u53e3\u4ee4|\u623f\u95f4\u53f7|\u623f\u53f7|door\s*code|passcode|pin\s*code|password|access\s*code|wifi|keybox|lockbox|\botp\b)/i.test(v))return "";
if((v.match(/[0-9]/g)||[]).length>=4)return "";
var probe=v.replace(/\b(?:St|Ste|Mt|Ft|Dr|Str|Pl|Sq|Av|Ave|Rd|Blvd|Mr|Mrs|Ms|No)\./gi,function(m){return m.slice(0,-1);});
if(probe.indexOf(".")!==-1)return "";
return v;
}
function flightUrls(origin,dest,start,end){
origin=cleanFlightPlace(origin);
dest=cleanFlightPlace(dest);
var iso=/^\d{4}-\d{2}-\d{2}$/;
if(!iso.test(start))start="";
if(!iso.test(end))end="";
var google="https://www.google.com/travel/flights";
if(dest){
var parts=["Flights"];
if(origin)parts.push("from",origin);
parts.push("to",dest);
if(start)parts.push("on",start);
if(start&&end&&end>start)parts.push("through",end);
google+="?q="+parts.map(encodeURIComponent).join("+");
}
var sky="https://www.skyscanner.net/";
if(/^[A-Za-z]{3}$/.test(origin)&&/^[A-Za-z]{3}$/.test(dest)&&start&&end&&end>start){
sky="https://www.skyscanner.net/transport/flights/"+origin.toUpperCase()+"/"+dest.toUpperCase()+"/"+start.slice(2,4)+start.slice(5,7)+start.slice(8,10)+"/"+end.slice(2,4)+end.slice(5,7)+end.slice(8,10)+"/";
}
return [google,sky];
}
function updateFlights(box){
var val=function(n){var el=box.querySelector('[data-flight="'+n+'"]');return el?el.value.trim():"";};
var urls=flightUrls(val("origin"),val("dest"),val("start"),val("end"));
var section=box.closest?box.closest(".flight"):null;
if(!section)return;
var g=section.querySelector("[data-flight-google]"),s=section.querySelector("[data-flight-skyscanner]");
if(g)g.setAttribute("href",urls[0]);
if(s)s.setAttribute("href",urls[1]);
}
function start(){
document.querySelectorAll("[data-route-map]").forEach(function(root){
root.addEventListener("click",function(e){
var dayBtn=e.target&&e.target.closest?e.target.closest("[data-day-filter]"):null;
if(dayBtn){
var choice=dayBtn.dataset.dayFilter||"all";
var cur=root.dataset.activeDay||"";
clearSelection();
applyDay(root,(choice==="all"||choice===cur)?"":choice);
return;
}
var pin=e.target&&e.target.closest?e.target.closest("[data-pin]"):null;
if(pin){selectPin(root,pin);}
});
root.addEventListener("keydown",function(e){
if(e.key!=="Enter"&&e.key!==" ")return;
var pin=e.target&&e.target.closest?e.target.closest("[data-pin]"):null;
if(pin){e.preventDefault();selectPin(root,pin);}
});
});
document.querySelectorAll(".day-nav a[href^='#']").forEach(function(link){
link.addEventListener("click",function(e){
var day=(link.getAttribute("href")||"").slice(1);
if(!day)return;
e.preventDefault();
var root=document.querySelector("[data-route-map]");
if(root){
var cur=root.dataset.activeDay||"";
clearSelection();
applyDay(root,cur===day?"":day);
}
if(window.history&&window.history.replaceState){window.history.replaceState(null,"","#"+day);}
scrollToDayHeading(day);
});
});
stopNodes().forEach(function(stop){
stop.addEventListener("click",function(e){
if(e.target&&e.target.closest&&e.target.closest("a,button,input,select,textarea,summary"))return;
selectStop(stop);
});
});
Array.prototype.forEach.call(document.querySelectorAll("[data-flight-form]"),function(box){
box.addEventListener("input",function(){updateFlights(box);});
updateFlights(box);
});
}
if(document.readyState==="loading"){document.addEventListener("DOMContentLoaded",start);}else{start();}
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


def _map_fit(coords: list[tuple[float, float]], width: int, height: int, *, vertical_margin: float = 48.0) -> tuple[int, float, float]:
    """The largest integer zoom (0..16) whose span fits with 64px side and the given top/bottom margins; one place is z=14.
    Cross-ocean pairs fall to z=0, where the whole 256px world fits inside the canvas and both pins stay inside the margin."""
    unique = list(dict.fromkeys((round(lat, 6), round(lon, 6)) for lat, lon in coords))
    if len(unique) <= 1:
        zoom = 14
    else:
        zoom = 0
        for candidate in range(16, -1, -1):
            pts = [_mercator_xy(lat, lon, candidate) for lat, lon in unique]
            xs, ys = [pt[0] for pt in pts], [pt[1] for pt in pts]
            if max(xs) - min(xs) <= width - 128 and max(ys) - min(ys) <= height - 2 * vertical_margin:
                zoom = candidate
                break
    pts = [_mercator_xy(lat, lon, zoom) for lat, lon in unique]
    xs, ys = [pt[0] for pt in pts], [pt[1] for pt in pts]
    cx, cy = (min(xs) + max(xs)) / 2.0, (min(ys) + max(ys)) / 2.0
    return zoom, cx, cy


def _label_width(label: str) -> float:
    return sum(13.0 if ord(ch) > 127 else 7.2 for ch in label)


def _map_svg(say: Say, stops: list[Stop], *, small: bool = False, interactive: bool = True, href: str = "") -> str:
    """A real Web Mercator basemap (OpenStreetMap Germany raster tiles) with an aligned SVG route and pin overlay.
    The tiles are plain CSS background layers positioned in percentages, so the street map and the SVG stay aligned at
    every width and a blocked or offline tile falls back to the light teal field with no broken image icon or border."""
    points = [stop for stop in stops if stop.coords]
    if not points:
        return ""
    width, height = (480, 280) if small else (640, 560)
    zoom, center_x, center_y = _map_fit([stop.coords for stop in points if stop.coords], width, height,
                                        vertical_margin=48.0 if small else 64.0)

    def project(stop: Stop) -> tuple[float, float]:
        lat, lon = stop.coords or (0.0, 0.0)
        wx, wy = _mercator_xy(lat, lon, zoom)
        return round(wx - center_x + width / 2.0, 1), round(wy - center_y + height / 2.0, 1)

    # Tiles covering the canvas, strictly clamped to the world.
    left_x, top_y = center_x - width / 2.0, center_y - height / 2.0
    max_tile = 2 ** zoom - 1
    tx0 = max(0, math.floor(left_x / 256.0))
    tx1 = min(max_tile, math.floor((left_x + width - 0.01) / 256.0))
    ty0 = max(0, math.floor(top_y / 256.0))
    ty1 = min(max_tile, math.floor((top_y + height - 0.01) / 256.0))
    tiles = []
    for ty in range(ty0, ty1 + 1):
        for tx in range(tx0, tx1 + 1):
            url = f"https://tile.openstreetmap.de/{zoom}/{tx}/{ty}.png"
            left_pct = (tx * 256.0 - left_x) / width * 100.0
            top_pct = (ty * 256.0 - top_y) / height * 100.0
            tiles.append(
                f'<div class="map-tile" aria-hidden="true" style="left:{left_pct:.3f}%;top:{top_pct:.3f}%;'
                f'width:{256.0 / width * 100.0:.3f}%;height:{256.0 / height * 100.0:.3f}%;'
                f'background-image:url(\'{url}\')"></div>'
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
            cluster = {"stops": [stop], "geo_x": x, "geo_y": y, "x": x, "y": y}
            by_coord[key] = cluster
            clusters.append(cluster)

    r = 9.0 if small else 11.0
    mobile_scale = 1.7  # site.css enlarges route pins on narrow screens
    for cluster in clusters:
        members = cluster["stops"]
        numbers_text = "·".join(str(stop.number) for stop in members)
        cluster["numbers"] = numbers_text
        cluster["keys"] = " ".join(stop.key for stop in members)
        cluster["days"] = " ".join(dict.fromkeys(stop.day_date for stop in members if stop.day_date))
        label = next((stop.place_name.strip() for stop in members if stop.place_name.strip()), "")
        if not label:
            label = members[0].what.strip().split(" · ")[0]
        cluster["label"] = label if len(label) <= 30 else label[:29] + "…"
        booked = any(stop.fixed for stop in members)
        meal = all(stop.kind == "meal" and not stop.fixed for stop in members)
        cluster["kind_class"] = "meal" if meal else ("booked" if booked else "visit")
        if meal:
            cluster["shape_kind"], cluster["box_w"] = "meal", 2 * r
            cluster["half_w"], cluster["half_h"] = r, r
        elif len(members) > 1:
            font = r + 1.5
            box_w = max(2 * r, len(numbers_text) * font * 0.66 + font * 1.05)
            cluster["shape_kind"], cluster["box_w"] = "multi", box_w
            cluster["half_w"], cluster["half_h"] = box_w / 2.0, r
        else:
            cluster["shape_kind"], cluster["box_w"] = "single", 2 * r
            cluster["half_w"], cluster["half_h"] = r, r

    # Push overlapping projected pins apart in display space, keeping them inside the safe margin.
    safe = 16.0 if small else 20.0
    min_gap_min = 24.0 if small else 28.0

    def clamp(cluster: dict[str, Any]) -> None:
        cluster["x"] = max(safe + cluster["half_w"] * mobile_scale,
                           min(width - safe - cluster["half_w"] * mobile_scale, cluster["x"]))
        cluster["y"] = max(safe + cluster["half_h"] * mobile_scale,
                           min(height - safe - cluster["half_h"] * mobile_scale, cluster["y"]))

    for cluster in clusters:
        clamp(cluster)
    for _ in range(600):
        changed = False
        for i, first in enumerate(clusters):
            for j in range(i + 1, len(clusters)):
                second = clusters[j]
                dx, dy = second["x"] - first["x"], second["y"] - first["y"]
                dist = math.hypot(dx, dy)
                need = max(min_gap_min, mobile_scale * (max(first["half_w"], first["half_h"])
                                                        + max(second["half_w"], second["half_h"])) + 4.0)
                if dist >= need - 1e-6:
                    continue
                if dist < 1e-6:
                    angle = (i + 1) * 2.399 + (j + 1) * 1.137
                    ux, uy = math.cos(angle), math.sin(angle)
                else:
                    ux, uy = dx / dist, dy / dist
                push = (need - dist) / 2.0
                first["x"] -= ux * push
                first["y"] -= uy * push
                second["x"] += ux * push
                second["y"] += uy * push
                clamp(first)
                clamp(second)
                changed = True
        if not changed:
            break

    # The route follows the ordered stop list per day (merging only consecutive identical points), so return legs
    # inside a day stay, while each day gets its own tone and cross-day connections become a light dashed bridge.
    day_groups: list[tuple[int, str, list[tuple[float, float]]]] = []
    for stop in points:
        key = (round(stop.coords[0], 5), round(stop.coords[1], 5)) if stop.coords else (0.0, 0.0)
        cluster = by_coord[key]
        point = (cluster["geo_x"], cluster["geo_y"])
        day_key = (stop.day_index, stop.day_date)
        if not day_groups or day_groups[-1][:2] != day_key:
            day_groups.append((stop.day_index, stop.day_date, []))
        route = day_groups[-1][2]
        if not route or route[-1] != point:
            route.append(point)

    def arrow_for(route: list[tuple[float, float]]) -> str:
        if len(route) < 2:
            return ""
        (x1, y1), (x2, y2) = route[-2], route[-1]
        length = math.hypot(x2 - x1, y2 - y1)
        if length <= 0:
            return ""
        ux, uy = (x2 - x1) / length, (y2 - y1) / length
        size = 10 if not small else 8
        reach = 18 if not small else 16
        tip = (x2 - ux * reach, y2 - uy * reach)
        base = (tip[0] - ux * size, tip[1] - uy * size)
        px, py = -uy * size * 0.55, ux * size * 0.55
        return (f'<polygon class="map-arrow" points="{tip[0]:.1f},{tip[1]:.1f} '
                f'{base[0] + px:.1f},{base[1] + py:.1f} {base[0] - px:.1f},{base[1] - py:.1f}"></polygon>')

    bridges = []
    for first, second in zip(day_groups, day_groups[1:]):
        if not first[2] or not second[2]:
            continue
        (x1, y1), (x2, y2) = first[2][-1], second[2][0]
        if (x1, y1) != (x2, y2):
            bridges.append(f'<line class="map-day-bridge" x1="{x1:.1f}" y1="{y1:.1f}" x2="{x2:.1f}" y2="{y2:.1f}"></line>')
    legs = []
    for leg_index, (day_index, day_date, route) in enumerate(day_groups):
        if not route:
            continue
        line = " ".join(f"{x},{y}" for x, y in route)
        tone = (day_index if day_index else leg_index) % 3
        legs.append(
            f'<g class="map-day-leg day-tone-{tone}" data-day-date="{escape(day_date)}" data-day-index="{day_index}">'
            f'<polyline class="map-line-shadow" points="{line}"></polyline>'
            f'<polyline class="map-line" points="{line}"></polyline>{arrow_for(route)}</g>'
        )
    leaders = []
    for cluster in clusters:
        gx, gy, cx, cy = cluster["geo_x"], cluster["geo_y"], cluster["x"], cluster["y"]
        if math.hypot(cx - gx, cy - gy) > 1.0:
            leaders.append(
                f'<line class="map-leader" data-days="{escape(cluster["days"])}" x1="{gx:.1f}" y1="{gy:.1f}" x2="{cx:.1f}" y2="{cy:.1f}"></line>'
                f'<circle class="map-anchor" data-days="{escape(cluster["days"])}" cx="{gx:.1f}" cy="{gy:.1f}" r="2.5"></circle>'
            )

    interactive_attr = ' tabindex="0" role="button"' if interactive else ""
    pins = []
    for cluster in clusters:
        cx, cy = cluster["x"], cluster["y"]
        numbers_text, keys, kind_class = cluster["numbers"], cluster["keys"], cluster["kind_class"]
        if cluster["shape_kind"] == "meal":
            shape = (f'<rect class="pin-dot meal" x="{cx - r:.1f}" y="{cy - r:.1f}" width="{2 * r:.1f}" '
                     f'height="{2 * r:.1f}" rx="2"></rect>')
        elif cluster["shape_kind"] == "multi":
            box_w = cluster["box_w"]
            shape = (f'<rect class="pin-dot {kind_class}" x="{cx - box_w / 2:.1f}" y="{cy - r:.1f}" '
                     f'width="{box_w:.1f}" height="{2 * r:.1f}" rx="2"></rect>')
        else:
            shape = f'<circle class="pin-dot {kind_class}" cx="{cx:.1f}" cy="{cy:.1f}" r="{r:.1f}"></circle>'
        label = cluster["label"]
        aria = f"{numbers_text}. {escape(label)}"
        halo = f'<circle class="pin-halo" cx="{cx:.1f}" cy="{cy:.1f}" r="{r + 6:.1f}"></circle>'
        pins.append(
            f'<g class="route-pin {kind_class}" data-pin="{escape(keys)}" data-numbers="{escape(numbers_text)}"'
            f' data-days="{escape(cluster["days"])}"{interactive_attr} aria-label="{aria}"><title>{aria}</title>{halo}{shape}'
            f'<text x="{cx:.1f}" y="{cy + r * 0.38:.1f}" text-anchor="middle">{escape(numbers_text)}</text></g>'
        )

    pin_rects = [
        (cluster["x"] - cluster["half_w"] * mobile_scale - 3.0,
         cluster["x"] + cluster["half_w"] * mobile_scale + 3.0,
         cluster["y"] - cluster["half_h"] * mobile_scale - 3.0,
         cluster["y"] + cluster["half_h"] * mobile_scale + 3.0)
        for cluster in clusters
    ]

    def blocks(a: tuple[float, float, float, float], b: tuple[float, float, float, float]) -> bool:
        return a[0] < b[1] and b[0] < a[1] and a[2] < b[3] and b[2] < a[3]

    labels, placed = [], []
    limit_bottom = height - 10.0 if small else height - 40.0
    for cluster in clusters:
        label = cluster["label"]
        if not label or (small and len(clusters) >= 5):
            continue
        cx, cy = cluster["x"], cluster["y"]
        text_w = _label_width(label) * 1.65  # conservative for the 18px title-size label on phones
        edge, gap = cluster["half_w"] * mobile_scale, 6.0
        base_y = cy + r * 0.38

        def box_of(tx: float, anchor: str, ty: float) -> tuple[float, float, float, float]:
            x0 = tx if anchor == "start" else tx - text_w if anchor == "end" else tx - text_w / 2.0
            return (x0, x0 + text_w, ty - 18.0, ty + 6.0)

        sides = [(-1.0, "end"), (1.0, "start")] if cx >= width / 2.0 else [(1.0, "start"), (-1.0, "end")]
        anchors = []
        for sign, anchor in sides:
            anchors.append((cx + sign * (edge + gap), anchor))
        center_tx = max(8.0 + text_w / 2.0, min(width - 8.0 - text_w / 2.0, cx))
        anchors.extend([(center_tx, "middle"), (8.0, "start"), (width - 8.0, "end")])
        floor_baseline = max(28.0, limit_bottom - 6.0)
        rows_y = []
        ty = 28.0
        while ty <= floor_baseline + 1e-6:
            rows_y.append(ty)
            ty += 16.0
        candidates = []
        for row_y in rows_y:
            for tx, anchor in anchors:
                bb = box_of(tx, anchor, row_y)
                if bb[0] < 8.0 - 1e-6 or bb[1] > width - 8.0 + 1e-6 or bb[2] < 10.0 - 1e-6 or bb[3] > limit_bottom + 1e-6:
                    continue
                if any(blocks(bb, rect) for rect in pin_rects):
                    continue
                distance = abs(row_y - base_y) + 0.2 * abs(tx - cx)
                candidates.append((distance, tx, anchor, row_y, bb))
        candidates.sort(key=lambda entry: entry[0])

        chosen = fallback = None
        for _, tx, anchor, row_y, bb in candidates:
            if not any(blocks(bb, other) for other in placed):
                chosen = (tx, anchor, row_y, bb)
                break
            if fallback is None:
                fallback = (tx, anchor, row_y, bb)
        if chosen is None:
            chosen = fallback
        if chosen is None:
            tx = max(8.0 + text_w / 2.0, min(width - 8.0 - text_w / 2.0, cx))
            ty = max(28.0, min(limit_bottom - 6.0, cy - edge - 12.0))
            chosen = (tx, "middle", ty, box_of(tx, "middle", ty))
        tx, anchor, ty, bb = chosen
        placed.append(bb)
        labels.append(
            f'<text class="map-label" data-days="{escape(cluster["days"])}" x="{tx:.1f}" y="{ty:.1f}" text-anchor="{anchor}">{escape(label)}</text>'
        )

    credit = (
        '<span class="map-credit"><a href="https://www.openstreetmap.org/copyright" target="_blank" '
        'rel="noopener" aria-label="© OpenStreetMap contributors">© OpenStreetMap</a></span>'
    )
    cover = (f'<a class="map-cover-link" href="{escape(href)}" aria-label="{escape(say("trips.example.title"))}"></a>'
             if href else "")
    daybar = ""
    if interactive:
        seen_days: list[tuple[int, str]] = []
        for day_index, day_date, _ in day_groups:
            if day_date and (day_index, day_date) not in seen_days:
                seen_days.append((day_index, day_date))
        if len(seen_days) >= 2:
            buttons = [f'<button type="button" class="map-day-btn active" data-day-filter="all" aria-pressed="true">{escape(say("trip.map.day.all"))}</button>']
            for day_index, day_date in seen_days:
                tone = day_index % 3
                month_day = f"{int(day_date[5:7])}/{int(day_date[8:10])}" if len(day_date) >= 10 else day_date
                buttons.append(
                    f'<button type="button" class="map-day-btn" data-day-filter="{escape(day_date)}" aria-pressed="false">'
                    f'<span class="day-swatch day-tone-{tone}" aria-hidden="true"></span>{escape(month_day)}</button>'
                )
            daybar = (f'<div class="map-daybar" role="group" aria-label="{escape(say("trip.map.day.label"))}">'
                      + "".join(buttons) + "</div>")
    return (
        daybar
        + f'<div class="map-frame" style="aspect-ratio:{width}/{height}">'
        f'<div class="map-tiles" aria-hidden="true">{"".join(tiles)}</div>'
        f'<svg class="route-map{" mini" if small else ""}" viewBox="0 0 {width} {height}" preserveAspectRatio="xMidYMid meet" role="img" '
        f'aria-label="{escape(say("trip.route.title"))}">'
        + "".join(bridges) + "".join(legs)
        + "".join(leaders) + "".join(pins) + "".join(labels) + "</svg>" + cover + credit + "</div>"
    )

def _route_panel(say: Say, stops: list[Stop]) -> str:
    svg = _map_svg(say, stops)
    mapped = sum(1 for stop in stops if stop.coords)
    note = f'<p class="muted small">{say("trip.route.no_coords")}</p>' if mapped < len(stops) else ""
    rows = []
    for stop in stops:
        side = _map_links(say, stop) if len(stop.maps) == 1 else ""
        inner = "" if side else _map_links(say, stop)
        rows.append(
            f'<li id="stop-{escape(stop.key)}" class="route-stop" data-route-stop="{escape(stop.key)}" data-number="{stop.number}" data-day-date="{escape(stop.day_date)}">'
            f'{stop.pin}<span class="t">{escape(stop.start)}</span><span class="what">{escape(stop.what)}'
            f'{f"<small>{escape(stop.note)}</small>" if stop.note else ""}{inner}</span>{side}</li>'
        )
    template = escape(say("trip.route.selected", n="{n}"), quote=True)
    return (
        f'<div class="route-inner route-full" data-route-map data-selected-template="{template}">'
        f'<div class="route-side">{note}<p class="muted small route-selected" data-route-selected aria-live="polite"></p>'
        f'<ol class="route-stops">{"".join(rows)}</ol></div>'
        f'<div class="map-wrap">{svg}</div></div>'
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


_FLIGHT_LIMIT = 40
_FLIGHT_SENSITIVE = re.compile(
    r"(?:门禁|密码|验证码|口令|房间号|房号|door\s*code|passcode|pin\s*code|password|access\s*code|wifi|keybox|lockbox|\botp\b)",
    re.I,
)
_FLIGHT_URL = re.compile(r"(?:https?://|www\.|://|\b[a-z0-9-]+\.(?:com|net|org|io|cn|de|at|test|example)\b)", re.I)
_FLIGHT_ABBREVIATION = re.compile(r"\b(?:" + "|".join(PLACE_ABBREVIATIONS) + r")\.", re.I)


def _safe_flight_place(value: Any) -> str:
    """A flight-search place name safe to send out; same rules as the client's cleanFlightPlace (NFKC, <=40 chars)."""
    raw = str(value or "")
    if "\n" in raw or "\r" in raw:
        return ""
    v = " ".join(unicodedata.normalize("NFKC", raw).split())
    if not v or len(v) > _FLIGHT_LIMIT:
        return ""
    if any(ord(ch) < 32 or ord(ch) == 127 for ch in v) or "<" in v or ">" in v:
        return ""
    if any(ch in v for ch in "。！？!?；;、，,@"):
        return ""
    if _FLIGHT_URL.search(v) or _FLIGHT_SENSITIVE.search(v):
        return ""
    if len(re.findall(r"[0-9]", v)) >= 4:
        return ""
    probe = _FLIGHT_ABBREVIATION.sub(lambda match: match.group(0)[:-1], v)
    if "." in probe:
        return ""
    if outgoing(v) == HIDDEN or not query_allowed(v, ""):
        return ""
    return v


def _safe_iso_date(value: Any) -> str:
    raw = str(value or "").strip()
    if not re.fullmatch(r"\d{4}-\d{2}-\d{2}", raw):
        return ""
    try:
        date.fromisoformat(raw)
    except ValueError:
        return ""
    return raw


def _flight_destination(plan: dict[str, Any]) -> str:
    """The trip's destination from its areas, then a day's area, then a privacy-filtered short title extraction."""
    for area in plan.get("areas") or []:
        place = _safe_flight_place(area)
        if place:
            return place
    for day in plan.get("days") or []:
        place = _safe_flight_place(day.get("area"))
        if place:
            return place
    raw = " ".join(str(plan.get("title") or "").split())
    if not raw or len(raw) > 80 or outgoing(raw) == HIDDEN or not query_allowed(raw, ""):
        return ""
    number = r"(?:[0-9]+|one|two|three|four|five|six|seven|eight|nine|ten|[一二两三四五六七八九十]+)"
    title = re.sub(rf"^\s*{number}\s*(?:days?|天|日)(?:\s+in)?\s+", "", raw, flags=re.I)
    title = re.sub(rf"\s*{number}\s*(?:日游|日行程|天游|天|日)$", "", title)
    title = re.sub(r"\s+[0-9]+\s+days?$", "", title, flags=re.I)
    return _safe_flight_place(title)


def _flight_urls(origin: str, dest: str, start: str, end: str) -> tuple[str, str]:
    """Google Flights prefill query and Skyscanner path (only when both ends are IATA codes and both dates exist)."""
    origin, dest = _safe_flight_place(origin), _safe_flight_place(dest)
    if not dest:
        google = "https://www.google.com/travel/flights"
    else:
        parts = ["Flights"]
        if origin:
            parts += ["from", origin]
        parts += ["to", dest]
        if start:
            parts += ["on", start]
        if start and end and end > start:
            parts += ["through", end]
        google = "https://www.google.com/travel/flights?q=" + quote_plus(" ".join(parts))
    if (re.fullmatch(r"[A-Za-z]{3}", origin) and re.fullmatch(r"[A-Za-z]{3}", dest)
            and start and end and end > start):
        skyscanner = (f"https://www.skyscanner.net/transport/flights/{origin.upper()}/{dest.upper()}/"
                      f"{start[2:4]}{start[5:7]}{start[8:10]}/{end[2:4]}{end[5:7]}{end[8:10]}/")
    else:
        skyscanner = "https://www.skyscanner.net/"
    return google, skyscanner


def _flight_section(frame: Frame, plan: dict[str, Any]) -> str:
    """Compact no-sign-in flight comparison entry in the aside; SSR links work without JavaScript."""
    say = frame.say
    dest = _flight_destination(plan)
    start = _safe_iso_date(plan.get("start"))
    end = _safe_iso_date(plan.get("end"))
    if not (dest or start):
        return ""
    if end and start and end <= start:
        end = ""
    google, skyscanner = _flight_urls("", dest, start, end)
    def field(name: str, label: str, kind: str, value: str, placeholder: str = "") -> str:
        ph = f' placeholder="{escape(placeholder)}"' if placeholder else ""
        return (f'<label>{escape(label)}<input type="{kind}" data-flight="{name}" name="flight_{name}" '
                f'value="{escape(value)}"{ph}></label>')
    inputs = "".join([
        field("origin", say("trip.flight.origin"), "text", "", say("trip.flight.origin.ph")),
        field("dest", say("trip.flight.dest"), "text", dest, say("trip.flight.dest.ph")),
        field("start", say("trip.flight.start"), "date", start),
        field("end", say("trip.flight.end"), "date", end),
    ])
    return (
        f'<section class="flight" aria-label="{escape(say("trip.flight.title"))}">'
        f'<h2>{escape(say("trip.flight.title"))}</h2>'
        f'<div class="flight-fields" data-flight-form="1">{inputs}</div>'
        f'<div class="flight-links">'
        f'<a data-flight-google href="{escape(google)}" target="_blank" rel="noopener noreferrer">{escape(say("trip.flight.google"))}</a>'
        f'<a data-flight-skyscanner href="{escape(skyscanner)}" target="_blank" rel="noopener noreferrer">{escape(say("trip.flight.skyscanner"))}</a>'
        f'</div><p class="flight-note">{escape(say("trip.flight.note"))}</p></section>'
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
                f'<tr id="stop-{escape(stop.key)}" data-stop="{escape(stop.key)}" data-day-date="{escape(stop.day_date)}"><td data-label="{escape(say("trip.table.date"))}">{escape(day_text)}</td>'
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
        return f'<div class="trip-views">{tabs}{content}</div>'
    return f'<div class="trip-views">{tabs}<div class="trip-view" data-view-panel="{escape(view)}">{content}</div></div>'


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
    flight = _flight_section(frame, plan)
    split_class = "split with-map" if map_panel else "split route-split" if view == "route" else "split"
    view_label = {"day": "trip.view.day", "table": "trip.view.table", "route": "trip.view.route"}[view]
    plan_heading = "" if open_now and not stops else f'<h2>{escape(say(view_label))}</h2>'
    return (
        f'{before}<h1>{escape(str(detail.get("title") or ""))}{status_badge}</h1><p class="meta" data-trip-version="V{version}">{meta}</p>{sub_note}'
        f'<div class="{split_class}">{map_panel}<section class="split-main">{left_before}{plan_heading}{plan_body}</section><div class="aside">{aside_before}'
        f'<section><h2>{say("trip.wants")}</h2>{wants}</section>{checks}{flight}{aside_after}</div></div>'
        f'<script>{TRIP_VIEW_SCRIPT}</script>'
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
    mini = _map_svg(say, example_stops, small=True, interactive=False)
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
