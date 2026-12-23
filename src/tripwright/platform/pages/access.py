"""Doors and dead ends: sign-in, passcodes, permission for an AI app, and errors."""
from __future__ import annotations

import re
from html import escape
from urllib.parse import urlencode

from tripwright.platform.pages.layout import Frame, document
from tripwright.platform.pages.text import TEXT, speaker


def _door(frame: Frame, title: str, body: str, *, kind: str = "", outside: bool = False, current: str = "") -> str:
    return document(frame, f"{title} · TripWright", f'<div class="door {kind}"><h1>{escape(title)}</h1>{body}</div>', door=outside, current=current)


def render_login(
    frame: Frame, *, providers: list[tuple[str, str]], next_path: str, error: str = "", test_accounts: bool = False,
) -> str:
    """``providers`` are the (name, display name) pairs that can be used now; ``error`` is an error code."""
    say = frame.say
    alert = ""
    if error:
        key = f"login.error.{error}"
        alert = f'<p class="alert" role="alert">{say(key if key in TEXT else "login.error.other")}</p>'
    choices = "".join(
        f'<a class="btn primary" href="/auth/oauth/{escape(name)}/start?{escape(urlencode({"next": next_path}))}">{say("login.with", name=label)}</a>'
        for name, label in providers
    )
    inner = f'<p>{say("login.lede")}</p>{alert}'
    if choices:
        inner += f'<div class="choices">{choices}</div><p class="muted small">{say("login.new")}</p>'
    elif not test_accounts:
        inner += f'<p class="notice">{say("login.none")}</p><p><a class="btn" href="/example">{say("home.example")}</a></p>'
    if test_accounts:
        form = f'<form method="post" action="/auth/oauth/dev_local/start"><input type="hidden" name="next" value="{escape(next_path)}">'
        ready = "".join(
            f'{form}<input type="hidden" name="account_id" value="{account}"><input type="hidden" name="display_name" value="{name}">'
            f'<button class="btn" data-test-login="{account}">{say("login.test.as", name=name)}</button></form>'
            for account, name in (("alice", "Alice"), ("bob", "Bob"))
        )
        inner += (
            f'<h2>{say("login.test")}</h2><p class="muted small">{say("login.test.note")}</p><div class="choices">{ready}</div>'
            f'{form}<div class="fields"><label>{say("login.test.id")}<input name="account_id" pattern="[a-z0-9][a-z0-9._\\-]*" required></label>'
            f'<div><button class="btn">{say("login.test.go")}</button></div></div></form>'
        )
    return _door(frame, say("login.title"), inner, current="/auth/login")


def _passcode(frame: Frame, kind: str, *, action: str = "", hidden: str = "", outside: bool = False) -> str:
    say = frame.say
    where = f' action="{escape(action)}"' if action else ""
    form = (
        f'<p>{say(f"{kind}.lede")}</p><form class="fields" method="post"{where}>{hidden}<label>{say("gate.field")}'
        '<input type="password" name="passcode" autocomplete="current-password" required autofocus></label>'
        f'<button class="btn primary">{say("gate.open")}</button></form>'
    )
    return _door(frame, say(f"{kind}.title"), form, outside=outside)


def render_site_passcode(frame: Frame, *, action: str, next_path: str) -> str:
    return _passcode(frame, "gate", action=action, hidden=f'<input type="hidden" name="next" value="{escape(next_path)}">', outside=True)


def render_share_passcode(frame: Frame) -> str:
    return _passcode(frame, "share")


def render_consent(
    *,
    lang: str,
    client_name: str,
    redirect_host: str,
    scopes: tuple[str, ...],
    user_display: str,
    hidden_fields: dict[str, str],
) -> str:
    """Ask a signed-in user to let an AI app use their trips. Posts ``action=approve|deny`` back."""
    say = speaker(lang)
    fields = "".join(f'<input type="hidden" name="{escape(k)}" value="{escape(v)}">' for k, v in hidden_fields.items())
    # A scope without a sentence is shown by its own name: never hide something the user is about to allow.
    can = "".join(f'<li>{say(f"consent.scope.{s}") if f"consent.scope.{s}" in TEXT else f"<code>{escape(s)}</code>"}</li>' for s in scopes)
    on_device = re.fullmatch(r"(localhost|127\.0\.0\.1|\[?::1\]?)(:\d+)?", redirect_host) is not None
    local = f'<p class="notice">{say("consent.local", client=client_name)}</p>' if on_device else ""
    inner = (
        f'<p>{say("consent.who", user=user_display)}</p><p>{say("consent.can")}</p><ul>{can}</ul><p>{say("consent.care")}</p>{local}'
        f'<form method="post" action="/oauth/authorize">{fields}<div class="choices">'
        f'<button class="btn" name="action" value="deny">{say("consent.deny")}</button>'
        f'<button class="btn primary" name="action" value="approve">{say("consent.allow")}</button></div></form>'
        f'<p class="muted small">{say("consent.back", host=redirect_host)}</p>'
    )
    # ``title`` is plain text here: _door escapes it, so the client name goes in unescaped.
    title = TEXT["consent.title"][0 if lang == "zh" else 1].format(client=client_name)
    return _door(Frame(lang), title, inner, kind="consent", outside=True)


def render_error(frame: Frame, status: int) -> str:
    say = frame.say
    kind = str(status) if f"error.{status}" in TEXT else "other"
    return _door(frame, say(f"error.title.{kind}"), f'<p>{say(f"error.{kind}")}</p><p><a class="btn" href="/">{say("error.home")}</a></p>')
