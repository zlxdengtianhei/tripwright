"""Doors and dead ends: sign-in, joining two accounts, passcodes, permission for an AI app, and errors."""
from __future__ import annotations

from html import escape
from typing import Any
from urllib.parse import urlencode

from tripwright.platform.pages.apps import is_on_device
from tripwright.platform.pages.email import address_form, alert
from tripwright.platform.pages.layout import Frame, door
from tripwright.platform.pages.text import TEXT, speaker


def render_login(
    frame: Frame, *, providers: list[tuple[str, str]], next_path: str, error: str = "", facts: dict[str, Any] | None = None,
    by_email: bool = False, address: str = "", test_accounts: bool = False,
) -> str:
    """``providers`` are the (name, display name) pairs that can be used now; ``error`` is an error code and ``facts`` what its
    sentence names. ``by_email`` offers a code by email, ``address`` is the one typed before."""
    say = frame.say
    choices = "".join(
        f'<a class="btn primary" href="/auth/oauth/{escape(name)}/start?{escape(urlencode({"next": next_path}))}">{say("login.with", name=label)}</a>'
        for name, label in providers
    )
    inner = f'<p>{say("login.lede")}</p>{alert(frame, error, facts or {}, others=[label for _, label in providers])}'
    if choices:
        inner += f'<div class="choices">{choices}</div>'
    if by_email:
        inner += f'<h2>{say("login.email")}</h2>{address_form(frame, next_path=next_path, address=address)}'
    if choices or by_email:
        inner += f'<p class="muted small">{say("login.new")}</p>'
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
    return door(frame, say("login.title"), inner, kind="login-compact", current="/auth/login")


def _link_form(code: str, buttons: str) -> str:
    return f'<form method="post" action="/auth/link"><input type="hidden" name="code" value="{escape(code)}"><div class="choices">{buttons}</div></form>'


def way_name(frame: Frame, provider: str) -> str:
    key = f"link.way.{provider}"
    return TEXT[key if key in TEXT else "link.way.other"][0 if frame.lang == "zh" else 1]


def account_name(frame: Frame, name: str, ways: list[str]) -> str:
    """How a sentence calls an account: by its name, or by what it signs in with."""
    return name or way_name(frame, ways[0] if ways else "")


def render_link_entry(frame: Frame, *, error: str = "") -> str:
    """Where a mini app's own account enters the code that the website shows."""
    say, alert = frame.say, ""
    if error:
        key = f"link.error.{error}"
        alert = f'<p class="alert" role="alert">{say(key if key in TEXT else "link.error.other")}</p>'
    form = (
        f'{alert}<p>{say("link.enter.how")}</p><form class="fields" method="get" action="/auth/link"><label>{say("link.enter.code")}'
        '<input name="code" maxlength="12" autocomplete="off" autocapitalize="characters" spellcheck="false" required></label>'
        f'<button class="btn primary">{say("link.enter.go")}</button></form>'
    )
    return door(frame, say("link.enter.title"), form)


def _titled(frame: Frame, key: str, **values: str) -> str:
    """A title in plain text: ``door`` escapes it, so a person's name goes in unescaped."""
    return TEXT[key][0 if frame.lang == "zh" else 1].format(**values)


def render_link_offer(frame: Frame, *, code: str, owner: str, ways: list[str]) -> str:
    """Before a code is used: whose account it is, so nobody hands their trips to a stranger by accident."""
    say = frame.say
    joined = ("、" if frame.lang == "zh" else ", ").join(dict.fromkeys(way_name(frame, way) for way in ways))
    buttons = f'<button class="btn primary" name="act" value="claim">{say("link.offer.go")}</button><a class="btn" href="/">{say("link.offer.no")}</a>'
    inner = f'<p>{say("link.offer.what", owner=owner, ways=joined)}</p><p class="notice">{say("link.offer.care")}</p>{_link_form(code, buttons)}'
    return door(frame, _titled(frame, "link.offer.title", owner=owner), inner)


def render_link_sent(frame: Frame, *, owner: str) -> str:
    return door(frame, frame.say("link.sent.title"), f'<p>{frame.say("link.sent.what", owner=owner)}</p>')


def render_link_code(frame: Frame, *, code: str, to: str, bot: str | None) -> str:
    """The website's side while nobody has entered the code. ``to`` is the mini app the person picked."""
    say = frame.say
    key = f"link.code.{to}" if f"link.code.{to}" in TEXT else "link.code.telegram"
    how = say("link.code.telegram.open", url=f"https://t.me/{bot}?start={code}", bot=bot) if bot else say(key)
    return door(frame, say("link.code.title"), f'<p class="code">{code[:4]} {code[4:]}</p><p>{how}</p><p>{say("link.code.then")}</p>')


def render_link_confirm(frame: Frame, *, code: str, provider: str, name: str) -> str:
    say = frame.say
    buttons = f'<button class="btn primary" name="act" value="confirm">{say("link.confirm.go")}</button><a class="btn" href="/">{say("link.confirm.no")}</a>'
    inner = f'<p>{say("link.confirm.what", app=way_name(frame, provider), name=name)}</p><p class="notice">{say("link.confirm.care")}</p>{_link_form(code, buttons)}'
    return door(frame, say("link.confirm.title"), inner)


def _passcode(frame: Frame, kind: str, *, action: str = "", hidden: str = "", outside: bool = False) -> str:
    say = frame.say
    where = f' action="{escape(action)}"' if action else ""
    form = (
        f'<p>{say(f"{kind}.lede")}</p><form class="fields" method="post"{where}>{hidden}<label>{say("gate.field")}'
        '<input type="password" name="passcode" autocomplete="current-password" required autofocus></label>'
        f'<button class="btn primary">{say("gate.open")}</button></form>'
    )
    return door(frame, say(f"{kind}.title"), form, outside=outside)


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
    local = f'<p class="notice">{say("consent.local", client=client_name)}</p>' if is_on_device(redirect_host) else ""
    inner = (
        f'<p>{say("consent.who", user=user_display)}</p><p>{say("consent.can")}</p><ul>{can}</ul><p>{say("consent.care")}</p>{local}'
        f'<form method="post" action="/oauth/authorize">{fields}<div class="choices">'
        f'<button class="btn" name="action" value="deny">{say("consent.deny")}</button>'
        f'<button class="btn primary" name="action" value="approve">{say("consent.allow")}</button></div></form>'
        f'<p class="muted small">{say("consent.back", host=redirect_host)}</p>'
    )
    # ``title`` is plain text here: ``door`` escapes it, so the client name goes in unescaped.
    title = TEXT["consent.title"][0 if lang == "zh" else 1].format(client=client_name)
    return door(Frame(lang), title, inner, kind="consent", outside=True)


def render_error(frame: Frame, status: int) -> str:
    say = frame.say
    kind = str(status) if f"error.{status}" in TEXT else "other"
    return door(frame, say(f"error.title.{kind}"), f'<p>{say(f"error.{kind}")}</p><p><a class="btn" href="/">{say("error.home")}</a></p>')
