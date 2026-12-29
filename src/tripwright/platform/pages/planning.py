"""The part of a trip page where the site plans the whole trip: allowance, progress, start and stop."""
from __future__ import annotations

import json
from html import escape
from typing import Any

from tripwright.platform.pages.layout import Frame

STATES = ("idle", "waiting", "working", "done", "failed", "stopped")
STEPS = ("requests", "needs", "places", "draft", "check", "fix", "save")
OPEN = ("waiting", "working")
STEP_LABELS = ("requests", "places", "draft", "check")

# The page starts, stops and watches a plan in ordinary steps: the buttons post to the same API, and the status is the
# server's own words. Everything changing is written with textContent.
PLANNING_SCRIPT = """(function(){
var sec=document.querySelector("[data-plan-section]");
if(!sec)return;
var trip=sec.dataset.trip;
var words=JSON.parse(sec.dataset.words);
var statusEl=sec.querySelector("[data-plan-status]");
var detailEl=sec.querySelector("[data-plan-detail]");
var startForm=sec.querySelector("[data-plan-start]");
var stopForm=sec.querySelector("[data-plan-stop]");
var stepsEl=sec.querySelector("[data-plan-steps]");
var progressBox=sec.querySelector("[data-plan-progress-box]");
var progressEl=sec.querySelector("[data-plan-progress]");
var elapsedEl=sec.querySelector("[data-plan-elapsed]");
var startBtn=startForm?startForm.querySelector("button"):null;
var timer=null;
var clockTimer=null;
function busy(form,on){if(!form)return;Array.prototype.forEach.call(form.querySelectorAll("button"),function(b){b.disabled=!!on;});}
function busyActions(on){busy(startForm,on);busy(stopForm,on);}
function isOpen(s){return s==="waiting"||s==="working";}
var wasOpen=isOpen(sec.dataset.state||"idle");
function fill(text,value){return String(text).replace("{detail}",String(value||"")).replace("{percent}",String(value||""));}
function label(state,step){
if(state==="working"){return words.steps[step]||words.steps._;}
return words.states[state]||words.states.idle;
}
function stepIndex(state,step){
if(state==="waiting")return 0;
var at=words.stepAt||{};
return at[step]===undefined?0:at[step];
}
function paintSteps(state,step){
if(!stepsEl)return;
var nowOpen=isOpen(state);
if(progressBox)progressBox.hidden=!nowOpen;
stepsEl.hidden=!nowOpen;
if(!nowOpen)return;
var active=stepIndex(state,step);
Array.prototype.forEach.call(stepsEl.children,function(li,i){
if(i===active)li.setAttribute("aria-current","step");else li.removeAttribute("aria-current");
if(i<active)li.classList.add("done");else li.classList.remove("done");
});
if(progressEl)progressEl.value=Math.min(4,active+1);
}
function paintElapsed(){
if(!elapsedEl)return;
var raw=sec.dataset.started||"";
var started=raw?Date.parse(raw):NaN;
if(isNaN(started))started=parseInt(sec.dataset.localStart||"0",10)||Date.now();
var seconds=Math.max(0,Math.round((Date.now()-started)/1000));
elapsedEl.textContent=words.elapsed.replace("{seconds}",String(seconds));
}
function tickClock(){
clockTimer=null;
if(!isOpen(sec.dataset.state||"idle"))return;
paintElapsed();
clockTimer=setTimeout(tickClock,1000);
}
function startClock(){
if(clockTimer)return;
if(!sec.dataset.started&&!sec.dataset.localStart)sec.dataset.localStart=String(Date.now());
paintElapsed();
clockTimer=setTimeout(tickClock,1000);
}
function stopClock(){if(clockTimer){clearInterval(clockTimer);clockTimer=null;}}
function showDetail(text){
if(text){detailEl.textContent=String(text);detailEl.hidden=false;}
else{detailEl.textContent="";detailEl.hidden=true;}
}
function stopPoll(){if(timer){clearTimeout(timer);timer=null;}}
function schedule(){stopPoll();timer=setTimeout(poll,2500);}
function render(s){
s=s||{state:"idle"};
var state=s.state||"idle";
var nowOpen=isOpen(state);
sec.dataset.state=state;
if(s.started)sec.dataset.started=String(s.started);
statusEl.textContent=label(state,s.step||"");
paintSteps(state,s.step||"");
if(startBtn){startBtn.textContent=(state==="done"||state==="failed"||state==="stopped")?words.restart:words.start;}
if(startForm){startForm.hidden=nowOpen;}
if(stopForm){stopForm.hidden=!nowOpen;}
showDetail(s.detail||"");
if(nowOpen){var wasClosed=!wasOpen;wasOpen=true;startClock();schedule();if(wasClosed&&typeof location!=="undefined"&&location.reload){location.reload();}}
else{stopPoll();stopClock();var wasOpenBefore=wasOpen;wasOpen=false;if(wasOpenBefore&&(state==="done"||state==="stopped"||state==="failed")&&typeof location!=="undefined"&&location.reload){location.reload();}}
}
function problem(r){
return r.json().catch(function(){return {};}).then(function(j){
var detail=j&&j.detail?j.detail:("HTTP "+r.status);
return new Error(detail);
});
}
function poll(){
timer=null;
fetch("/api/v1/trips/"+encodeURIComponent(trip)+"/plan",{credentials:"same-origin",headers:{"Accept":"application/json"}})
.then(function(r){if(!r.ok)throw new Error("HTTP "+r.status);return r.json();})
.then(function(s){render(s);})
.catch(function(){showDetail(words.pollError);schedule();});
}
function post(url){
showDetail("");
return fetch(url,{method:"POST",credentials:"same-origin",headers:{"Accept":"application/json"}})
.then(function(r){if(!r.ok)return problem(r).then(function(e){throw e;});return r.json();});
}
if(startForm){startForm.addEventListener("submit",function(e){
e.preventDefault();
busyActions(true);
post("/api/v1/trips/"+encodeURIComponent(trip)+"/plan").then(function(s){render(s);},function(err){showDetail(err.message);}).then(function(){busyActions(false);});
});}
if(stopForm){stopForm.addEventListener("submit",function(e){
e.preventDefault();
busyActions(true);
post("/api/v1/trips/"+encodeURIComponent(trip)+"/plan/stop").then(function(s){render(s);},function(err){showDetail(err.message);}).then(function(){busyActions(false);});
});}
if(isOpen(sec.dataset.state||"idle")){wasOpen=true;startClock();schedule();}
if(typeof window!=="undefined"&&window.__twPlanTestHook){window.__twPlanTestHook({busyActions:busyActions});}
})();"""


def status_text(frame: Frame, status: dict[str, Any]) -> str:
    state = str(status.get("state") or "idle")
    step = str(status.get("step") or "")
    if state == "working":
        return frame.say(f"plan.step.{step}" if step in STEPS else "plan.step.other")
    return frame.say(f"plan.state.{state}" if state in STATES else "plan.state.idle")


def words(frame: Frame) -> dict[str, Any]:
    """What the script says, all of it from ``text.py``."""
    say = frame.say
    return {
        "states": {state: say(f"plan.state.{state}") for state in STATES},
        "steps": {**{step: say(f"plan.step.{step}") for step in STEPS}, "_": say("plan.step.other")},
        "stepAt": {"requests": 0, "needs": 0, "places": 1, "draft": 2, "check": 3, "fix": 3, "save": 3},
        "start": say("plan.start"),
        "restart": say("plan.restart"),
        "pollError": say("plan.poll.error"),
        "elapsed": say("plan.elapsed", seconds="{seconds}"),
    }


def _bar_text(frame: Frame, status: dict[str, Any], allowance: dict[str, Any]) -> str:
    say = frame.say
    state, step = str(status.get("state") or "idle"), str(status.get("step") or "")
    unlimited = bool(allowance.get("unlimited"))
    left = int(allowance.get("total_left") if allowance.get("total_left") is not None else allowance.get("plans_left") or 0)
    total = int(allowance.get("total") or 5)
    if state == "done":
        if unlimited:
            return say("plan.bar.done.unlimited")
        return say("plan.bar.done", left=left, total=total) if left > 0 else say("plan.bar.done.none")
    if state == "idle":
        if unlimited:
            return say("plan.bar.idle.unlimited")
        return say("plan.bar.idle", left=left, total=total) if left > 0 else say("plan.bar.idle.none")
    return status_text(frame, {"state": state, "step": step})


def _step_index(state: str, step: str) -> int:
    if state == "waiting":
        return 0
    if state != "working":
        return -1
    return {"requests": 0, "needs": 0, "places": 1, "draft": 2, "check": 3, "fix": 3, "save": 3}.get(step, 0)


def _steps(frame: Frame, state: str, step: str, *, open_now: bool) -> str:
    active = _step_index(state, step)
    items = "".join(
        '<li data-plan-step="%d"%s>%s</li>' % (number, ' aria-current="step"' if number == active else "",
                                                escape(frame.say(f"plan.steps.{key}")))
        for number, key in enumerate(STEP_LABELS)
    )
    progress = max(0, min(4, active + 1)) if open_now else 0
    return (
        f'<div class="plan-progress-box" data-plan-progress-box{"" if open_now else " hidden"}>'
        f'<p class="muted small">{escape(frame.say("plan.steps.title"))}</p>'
        f'<progress class="plan-progress" data-plan-progress max="4" value="{progress}"></progress>'
        f'<ol class="plan-steps" data-plan-steps{"" if open_now else " hidden"}>{items}</ol>'
        f'<p class="muted small plan-elapsed" data-plan-elapsed aria-live="off">{escape(frame.say("plan.elapsed", seconds=0))}</p>'
        f'<p class="muted small">{escape(frame.say("plan.loading.note"))}</p></div>'
    )


def render_planning(frame: Frame, trip_id: str, status: dict[str, Any], allowance: dict[str, Any], *,
                    error: str = "") -> str:
    """The planning panel: the server's own state first, then the script that watches or starts a plan."""
    say = frame.say
    state = str(status.get("state") or "idle")
    step = str(status.get("step") or "")
    detail = str(error or status.get("detail") or "")
    tid = escape(trip_id)
    start_label = say("plan.restart") if state in ("done", "failed", "stopped") else say("plan.start")
    open_now = state in OPEN
    left_now = allowance.get("total_left") if allowance.get("total_left") is not None else allowance.get("plans_left")
    can_start = bool(allowance.get("unlimited")) or int(left_now or 0) > 0
    start_form = (
        f'<form class="btnrow" method="post" action="/trips/{tid}/plan/start" data-plan-start{" hidden" if open_now else ""}>'
        f'<button class="btn primary">{escape(start_label)}</button></form>'
    ) if can_start else ""
    stop_form = (
        f'<form method="post" action="/trips/{tid}/plan/stop" data-plan-stop{"" if open_now else " hidden"}>'
        f'<button class="btn">{say("plan.stop")}</button></form>'
    )
    words_json = escape(json.dumps(words(frame), ensure_ascii=False), quote=True)
    return (
        f'<section class="panel planning" id="plan" data-plan-section data-trip="{tid}" data-state="{escape(state)}" '
        f'data-words="{words_json}" data-started="{escape(str(status.get("started") or ""))}"><div class="plan-head"><h2>{say("plan.title")}</h2>'
        f'<p class="plan-status" data-plan-status role="status">{escape(_bar_text(frame, status, allowance))}</p>'
        f'<div class="plan-actions">{start_form}{stop_form}</div></div>'
        f'<p class="alert" data-plan-detail role="alert"{"" if detail else " hidden"}>{escape(detail)}</p>'
        f'{_steps(frame, state, step, open_now=open_now)}'
        f'<script>{PLANNING_SCRIPT}</script></section>'
    )
