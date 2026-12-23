"""The part of a trip page where one sentence becomes a change: the question, the answer with before and after, the choice."""
from __future__ import annotations

from dataclasses import dataclass
from html import escape
from typing import Any

from tripwright.platform.pages.layout import Frame
from tripwright.platform.pages.text import TEXT, Say, day_label, refusal, speaker

# The button says what is happening while the model reads; without scripts the page simply takes a while.
WAIT_SCRIPT = """document.querySelectorAll("form[data-wait]").forEach(function(f){f.addEventListener("submit",function(){
var b=f.querySelector("button");b.disabled=true;f.querySelector("[role=status]").textContent=f.dataset.wait;});});
window.addEventListener("pageshow",function(e){if(e.persisted)location.reload();});"""
# These two end where a connected AI app goes on.
_GO_ON_ELSEWHERE = ("budget_spent", "ask_limit", "too_long")


@dataclass(frozen=True)
class Asked:
    """What a trip page knows about sentences: the answer that waits for a decision, and whether the last one can be undone."""

    draft: dict[str, Any] | None = None
    undo: bool = False


def change_error(lang: str, code: str) -> str:
    """Why a sentence or a decision led to nothing; what the forms refuse too is said in the forms' words."""
    key = next((key for key in (f"change.error.{code}", f"form.error.{code}") if key in TEXT), None)
    return speaker(lang)(key) if key else ""


def ask_section(frame: Frame, trip_id: str, version: int, asked: Asked, *, error: str, sentence: str) -> str:
    say, draft = frame.say, asked.draft
    action = f'<form class="fields" method="post" action="/trips/{escape(trip_id)}/changes"'
    alert = ""
    if message := change_error(frame.lang, error):
        alert = f'<p class="alert" role="alert">{message}{" " + say("ask.connect") if error in _GO_ON_ELSEWHERE else ""}</p>'
    saved = ""
    if asked.undo and not draft and not alert:
        saved = (f'<div class="notice saved"><span>{say("ask.saved", n=version)}</span><form method="post" action="/trips/{escape(trip_id)}/changes">'
                 f'<input type="hidden" name="version" value="{version}"><button class="btn" name="decision" value="undo">{say("ask.undo")}</button></form></div>')
    label = "ask.answer" if draft and draft["outcome"] == "question" else "ask.what"
    ask = (
        f'{action} data-wait="{say("ask.wait")}"><label>{say(label)}<textarea name="sentence" rows="2" maxlength="600" '
        f'placeholder="{say("ask.eg")}" required>{escape(sentence)}</textarea></label>'
        f'<div class="ask-go"><button class="btn{"" if draft and draft["outcome"] == "change" else " primary"}">{say("ask.go")}</button>'
        f'<span class="muted small" role="status">{say("ask.note")}</span></div></form>'
    )
    answer = _answer(frame, trip_id, draft) if draft else ""
    return f'<section class="panel asking" id="change"><h2>{say("ask.title")}</h2>{alert}{saved}{answer}{ask}</section>'


def _answer(frame: Frame, trip_id: str, draft: dict[str, Any]) -> str:
    say, outcome = frame.say, draft["outcome"]
    uses = {"kept": [], "given_up": [], "exception": []}
    for use in draft["requests"]:
        uses[use["status"]].append(use)
    # Without a change nothing was met or given up: the reason alone says how the request stands in the way.
    met = {status: f'<span class="where">{say("ask." + status)}</span>' if outcome == "change" else "" for status in uses}
    requests = "".join(
        f'<li><span>{escape(use["text"])}<small>{escape(use["reason"])}</small></span>{met[status]}</li>'
        for status in ("given_up", "exception", "kept") for use in uses[status]
    )
    parts = [
        f'<h3>{say("ask.draft" if outcome == "change" else "ask." + outcome)}</h3>',
        f'<p class="muted small">{say("ask.said", sentence=draft["sentence"])}</p>',
        f'<p>{escape(draft["say"])}</p>' if draft["say"] else "",
        "".join(f'<p>{_reason(frame, reason)}</p>' for reason in draft["refused"]),
        _revisions(frame, draft),
        _listed(say, "ask.requests", requests),
        _listed(say, "ask.remember", "".join(f"<li>{escape(want)}</li>" for want in draft["new_requests"])),
        _listed(say, "ask.unchecked", "".join(f"<li>{escape(fact)}</li>" for fact in draft["unchecked"])),
    ]
    buttons = f'<button class="btn" name="decision" value="discard">{say("ask.discard" if outcome == "change" else "ask.close")}</button>'
    if outcome == "change":
        buttons = f'<button class="btn primary" name="decision" value="adopt">{say("ask.adopt")}</button>{buttons}'
    return (
        f'<div class="answer" data-outcome="{outcome}">{"".join(parts)}<form class="btnrow" method="post" action="/trips/{escape(trip_id)}/changes">'
        f'<input type="hidden" name="draft" value="{escape(draft["id"])}">{buttons}</form></div>'
    )


def _reason(frame: Frame, reason: dict[str, Any]) -> str:
    if "free" in reason:  # the same sentence as for a line added by hand
        return escape(refusal("time_taken", {"when": reason["when"], "what": reason["about"], "free": reason["free"]}, frame.lang))
    key = f"ask.why.{reason['code']}"
    if key not in TEXT or ("{about}" in TEXT[key][0] and not reason["about"]):
        key = "ask.why.other"
    return frame.say(key, about=reason["about"])


def _listed(say: Say, title: str, rows: str) -> str:
    return f'<h4>{say(title)}</h4><ul class="wants">{rows}</ul>' if rows else ""


def _revisions(frame: Frame, draft: dict[str, Any]) -> str:
    """Before and after, stop by stop, with the design file's marks for what was struck and what is new."""
    say = frame.say
    days: dict[str, list[str]] = {}
    for title in draft["titles"]:
        old = title["before"] if title["before"] != title["date"] else ""
        days.setdefault(title["date"], []).append(_line(say, "ask.day_title", old, str(title["after"]), ""))
    for change in draft["changes"]:
        before, after = change["before"], change["after"]
        moved = bool(before and after and before["date"] != after["date"])
        old = _stop(before, frame.lang if moved else "") if before else ""
        new = _stop(after, "") if after else ""
        if before and after and old == new and before["note"] != after["note"]:
            old, new = " · ".join(filter(None, [old, before["note"]])), " · ".join(filter(None, [new, after["note"]]))
        days.setdefault((after or before)["date"], []).append(_line(say, f"ask.{change['change']}", old, new, change["why"]))
    return "".join(f'<h4>{escape(day_label(day, frame.lang))}</h4><ul class="revisions">{"".join(rows)}</ul>' for day, rows in sorted(days.items()))


def _stop(stop: dict[str, Any], lang: str) -> str:
    hours = "–".join(filter(None, [stop["start"], stop["end"]]))
    return " ".join(filter(None, [day_label(stop["date"], lang) if lang else "", hours, stop["what"]]))


def _line(say: Say, kind: str, old: str, new: str, why: str) -> str:
    marks = (f'<del class="tw-rev-old">{escape(old)}</del>' if old else "") + (f'<ins class="tw-rev-new">{escape(new)}</ins>' if new else "")
    return f'<li><span class="where">{say(kind)}</span><span class="marks">{marks}{f"<small>{escape(why)}</small>" if why else ""}</span></li>'
