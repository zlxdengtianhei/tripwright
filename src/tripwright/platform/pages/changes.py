"""The part of a trip page where one sentence becomes a change: the question, the answer with before and after, the choice."""
from __future__ import annotations

from dataclasses import dataclass
from html import escape
from typing import Any

from tripwright.platform.pages.layout import Frame
from tripwright.platform.pages.text import COMPANIES, TEXT, Say, day_label, refusal, speaker

# The button says what is happening while the model reads; without scripts the page simply takes a while.
WAIT_SCRIPT = """document.querySelectorAll("form[data-wait]").forEach(function(f){f.addEventListener("submit",function(){
var b=f.querySelector("button");b.disabled=true;f.querySelector("[role=status]").textContent=f.dataset.wait;});});
window.addEventListener("pageshow",function(e){if(e.persisted)location.reload();});"""
# These end where a connected AI app goes on.
_GO_ON_ELSEWHERE = ("budget_spent", "your_day_spent", "ask_limit", "too_long", "no_changes_left")


@dataclass(frozen=True)
class Asked:
    """What a trip page knows about sentences: the vendor whose model answers, the answer that waits for a decision, and
    whether the last one can be undone."""

    vendor: str
    draft: dict[str, Any] | None = None
    undo: bool = False
    changes_left: int | None = None
    unlimited: bool = False
    total: int = 5
    versions: tuple[dict[str, Any], ...] = ()


def change_error(lang: str, code: str, vendor: str) -> str:
    """Why a sentence or a decision led to nothing; what the forms refuse too is said in the forms' words."""
    key = next((key for key in (f"change.error.{code}", f"form.error.{code}") if key in TEXT), None)
    return speaker(lang)(key, company=COMPANIES.get(vendor, "")) if key else ""


def ask_section(frame: Frame, trip_id: str, version: int, asked: Asked, *, error: str, sentence: str) -> str:
    say, draft = frame.say, asked.draft
    action = f'<form class="fields" method="post" action="/trips/{escape(trip_id)}/changes"'
    alert = ""
    if message := change_error(frame.lang, error, asked.vendor):
        alert = f'<p class="alert" role="alert">{message}{" " + say("ask.connect") if frame.apps and error in _GO_ON_ELSEWHERE else ""}</p>'
    saved = ""
    if asked.undo and not draft and not alert:
        saved = (f'<div class="notice saved"><span>{say("ask.saved", n=version)}</span><form method="post" action="/trips/{escape(trip_id)}/changes">'
                 f'<input type="hidden" name="version" value="{version}"><button class="btn" name="decision" value="undo">{say("ask.undo")}</button></form></div>')
    label = "ask.answer" if draft and draft["outcome"] == "question" else "ask.what"
    left = ""
    if asked.unlimited:
        left = f'<p class="muted small ask-left">{say("ask.left.unlimited")}</p>'
    elif asked.changes_left is not None:
        left = (f'<p class="muted small ask-left">{say("ask.left.none")}</p>' if asked.changes_left <= 0
                else f'<p class="muted small ask-left">{say("ask.left", n=asked.changes_left, total=asked.total)}</p>')
    ask = (
        f'{action} data-wait="{say("ask.wait")}"><label>{say(label)}<textarea name="sentence" rows="2" maxlength="600" '
        f'placeholder="{say("ask.eg")}" required>{escape(sentence)}</textarea></label>'
        f'<p class="muted small">{say("ask.sends", company=COMPANIES[asked.vendor])}</p>'
        f'<div class="ask-go"><button class="btn{"" if draft and draft["outcome"] == "change" else " primary"}">{say("ask.go")}</button>'
        f'<span class="muted small" role="status">{say("ask.note") if draft else ""}</span></div></form>'
    )
    answer = _answer(frame, trip_id, draft) if draft else ""
    pinned = " pinned" if draft or (asked.undo and not alert) else ""
    panel = f'<section class="panel asking{pinned}" id="change"><h2>{say("ask.title")}</h2>{alert}{saved}{answer}{left}{ask}</section>'
    return panel + _versions(frame, trip_id, asked.versions)


def _versions(frame: Frame, trip_id: str, versions: tuple[dict[str, Any], ...]) -> str:
    """Every saved version, newest first, with the current one marked and a switch button for every other one."""
    if not versions:
        return ""
    say = frame.say
    rows = []
    for version in versions:
        number = int(version.get("number") or 0)
        tag = f' <span class="tag">{say("ask.versions.current")}</span>' if version.get("current") else ""
        extra = []
        if version.get("restored_from"):
            extra.append(say("ask.versions.restored", n=int(version["restored_from"])))
        if version.get("summary"):
            extra.append(str(version["summary"]))
        switch = "" if version.get("current") else (
            f'<form method="post" action="/trips/{escape(trip_id)}/switch">'
            f'<input type="hidden" name="version" value="{number}">'
            f'<button class="btn">{say("ask.versions.switch")}</button></form>'
        )
        rows.append(
            f'<li class="version-row{" current" if version.get("current") else ""}" data-version="{number}">'
            f'<span class="version-number">V{number}{tag}</span>'
            f'<span class="version-meta">{escape(" · ".join(extra))}</span>{switch}</li>'
        )
    return (f'<section class="panel versions" id="versions"><h2>{say("ask.versions.title")}</h2>'
            f'<ol class="version-list">{"".join(rows)}</ol></section>')


def _answer(frame: Frame, trip_id: str, draft: dict[str, Any]) -> str:
    say, outcome = frame.say, draft["outcome"]
    changes = outcome == "change"
    hard = [use for use in draft["requests"] if changes and use["strength"] in ("must", "forbid")]
    breaks = [use for use in hard if use["status"] == "exception"]
    musts = "".join(
        _request(use, say("ask.must.checked" if use["checked"] else f"ask.must.{use['status']}")) for use in hard if use not in breaks)
    # Without a change nothing was met or given up: the reason alone says how the request stands in the way.
    requests = "".join(
        _request(use, say(f"ask.{status}") if changes else "")
        for status in ("given_up", "exception", "kept") for use in draft["requests"] if use["status"] == status and use not in hard)
    parts = [
        f'<h3>{say("ask.draft" if changes else "ask." + outcome)}</h3>',
        f'<p class="muted small">{say("ask.said", sentence=draft["sentence"])}</p>',
        "".join(f'<p class="alert" role="alert">{say("ask.breaks", text=use["text"], quote=use["quote"])}</p>' for use in breaks),
        f'<p>{escape(draft["say"])}</p>' if draft["say"] else "",
        "".join(f'<p>{_reason(frame, reason)}</p>' for reason in draft["refused"]),
        _revisions(frame, draft),
        _listed(say, "ask.must", musts),
        _listed(say, "ask.requests", requests),
        _listed(say, "ask.remember", "".join(f"<li>{escape(want)}</li>" for want in draft["new_requests"])),
        _listed(say, "ask.unchecked", "".join(f"<li>{escape(fact)}</li>" for fact in draft["unchecked"])),
    ]
    buttons = f'<button class="btn" name="decision" value="discard">{say("ask.discard" if changes else "ask.close")}</button>'
    if changes:
        buttons = f'<button class="btn primary" name="decision" value="adopt">{say("ask.adopt.exception" if breaks else "ask.adopt")}</button>{buttons}'
    return (
        f'<div class="answer" data-outcome="{outcome}">{"".join(parts)}<form class="btnrow" method="post" action="/trips/{escape(trip_id)}/changes">'
        f'<input type="hidden" name="draft" value="{escape(draft["id"])}">{buttons}</form></div>'
    )


def _request(use: dict[str, Any], verdict: str) -> str:
    where = f'<span class="where">{verdict}</span>' if verdict else ""
    return f'<li><span>{escape(use["text"])}<small>{escape(use["reason"])}</small></span>{where}</li>'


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
        days.setdefault(title["date"], []).append(_line(say, "ask.day_title", old, str(title["after"]), "",
                                                          [say("ask.private.kept", text=text) for text in title["kept_private"]]))
    for change in draft["changes"]:
        before, after = change["before"], change["after"]
        moved = bool(before and after and before["date"] != after["date"])
        old = _stop(before, frame.lang if moved else "") if before else ""
        new = _stop(after, "") if after else ""
        notes = [stop["note"] if stop else "" for stop in (before, after)]
        if notes[0] != notes[1]:
            old, new = (" · ".join(filter(None, pair)) for pair in zip((old, new), notes))
        private = [say(f"ask.private.{fate}", text=text) for fate in ("kept", "lost") for text in change[f"{fate}_private"]]
        days.setdefault((after or before)["date"], []).append(_line(say, f"ask.{change['change']}", old, new, change["why"], private))
    return "".join(f'<h4>{escape(day_label(day, frame.lang))}</h4><ul class="revisions">{"".join(rows)}</ul>' for day, rows in sorted(days.items()))


def _stop(stop: dict[str, Any], lang: str) -> str:
    hours = "–".join(filter(None, [stop["start"], stop["end"]]))
    return " ".join(filter(None, [day_label(stop["date"], lang) if lang else "", hours, stop["what"]]))


def _line(say: Say, kind: str, old: str, new: str, why: str, private: list[str]) -> str:
    """``private`` holds finished sentences; the rest is plain text."""
    marks = (f'<del class="tw-rev-old">{escape(old)}</del>' if old else "") + (f'<ins class="tw-rev-new">{escape(new)}</ins>' if new else "")
    small = "".join(f"<small>{line}</small>" for line in [escape(why), *private] if line)
    return f'<li><span class="where">{say(kind)}</span><span class="marks">{marks}{small}</span></li>'
