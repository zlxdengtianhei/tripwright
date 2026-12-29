"""The pages that ask before a trip or an account is deleted. Each names what goes, and nothing goes without its button."""
from __future__ import annotations

from html import escape
from typing import Any

from tripwright.platform.pages.layout import Frame, document
from tripwright.platform.pages.text import TEXT, date_span


def is_confirmed(typed: str) -> bool:
    """Whether the words that delete an account were typed, in either language."""
    return " ".join(typed.split()).casefold() in {words.casefold() for words in TEXT["delete.account.words"]}


def _page(frame: Frame, title: str, body: str) -> str:
    return document(frame, f"{title} · TripWright", f'<div class="door"><h1>{escape(title)}</h1>{body}</div>')


def render_delete_trip(frame: Frame, detail: dict[str, Any], *, which: str, changed: bool = False) -> str:
    """``which`` comes back with the button: the page may be old, and another trip may have the name by then."""
    say, plan, address = frame.say, detail.get("plan") or {}, f'/trips/{escape(detail["trip_id"])}'
    facts = " · ".join(filter(None, [date_span(str(plan.get("start") or ""), str(plan.get("end") or ""), frame.lang),
                                     say("trip.version", n=int(detail.get("version") or 0))]))
    alert = f'<p class="alert" role="alert">{say("delete.trip.changed")}</p>' if changed else ""
    return _page(frame, say("delete.trip.title"), (
        f'{alert}<p class="notice"><b>{escape(str(detail["title"]))}</b><br>{facts}</p>'
        f'<p>{say("delete.trip.what")}</p><p class="muted small">{say("delete.trip.soft.note")}</p><p class="muted small">{say("delete.trip.kept")}</p>'
        f'<div class="choices"><a class="btn primary" href="{address}">{say("delete.trip.no")}</a>'
        f'<form method="post" action="{address}/delete"><input type="hidden" name="which" value="{escape(which)}">'
        f'<button class="btn">{say("delete.trip.go")}</button></form></div>'
    ))


def render_delete_account(frame: Frame, *, account: str, trips: list[str], ways: list[str], apps: list[str], problem: str = "",
                          counted: bool = False, deleted_trips: list[str] | None = None) -> str:
    """``trips``, ``ways`` (to sign in) and ``apps`` are names. ``problem`` is "words" or "changed". ``counted``: something is
    kept of what the account used for free."""
    say, lang = frame.say, 0 if frame.lang == "zh" else 1

    def line(key: str, names: list[str]) -> str:
        return f'<li>{say(key, n=len(names))}{escape(("：" if lang == 0 else ": ") + ("、" if lang == 0 else ", ").join(names))}</li>' if names else ""

    known = [TEXT.get(f"link.way.{way}", (way, way))[lang] for way in ways]
    alert = f'<p class="alert" role="alert">{say(f"delete.account.{problem}.wrong")}</p>' if problem else ""
    words = TEXT["delete.account.words"][lang]
    return _page(frame, say("delete.account.title"), (
        f'{alert}<p>{say("delete.account.what")}</p>'
        f'<ul>{line("delete.account.trips", trips)}{line("delete.account.deleted_trips", list(deleted_trips or []))}'
        f'{line("delete.account.ways", known)}{line("delete.account.apps", apps)}</ul>'
        f'<p><b>{say("delete.forever")}</b> {say("delete.account.again")}</p><p class="muted small">{say("delete.account.kept")}{say("delete.account.counted") if counted else ""}</p>'
        f'<form class="fields" method="post" action="/account/delete"><input type="hidden" name="account" value="{escape(account)}">'
        f'<label>{say("delete.account.type", words=words)}<input name="words" autocomplete="off" autocapitalize="off" required></label>'
        f'<div class="choices"><a class="btn primary" href="/account">{say("delete.account.no")}</a>'
        f'<button class="btn">{say("delete.account.go")}</button></div></form>'
    ))


def render_account_deleted(frame: Frame, *, later: bool = False) -> str:
    say = frame.say
    return _page(frame, say("delete.account.done"), (f'<p>{say("delete.account.later")}</p>' if later else "")
                 + f'<p>{say("delete.account.done.note")}</p><p><a class="btn" href="/">{say("error.home")}</a></p>')
