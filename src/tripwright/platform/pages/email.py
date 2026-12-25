"""Signing in by email: the form for an address, the page for the code, and the email with it."""
from __future__ import annotations

from html import escape
from typing import Any
from urllib.parse import urlencode

from tripwright.platform.pages.changes import WAIT_SCRIPT
from tripwright.platform.pages.layout import Frame, door
from tripwright.platform.pages.text import TEXT, speaker

_WAIT = f"<script>{WAIT_SCRIPT}</script>"
_CODE_IS_GONE = ("email_code_spent", "email_code_expired")
_NO_EMAIL_NOW = ("email_often", "email_guesses", "email_network", "email_day_full", "email_not_sent")


def alert(frame: Frame, error: str, facts: dict[str, Any], *, others: list[str] = ()) -> str:
    """Why signing in did not go on. ``others`` are the other ways to sign in, named when an email cannot be had now."""
    if not error:
        return ""
    key = f"login.error.{error}"
    more = frame.say("login.email.others", others=either(frame, others)) if others and error in _NO_EMAIL_NOW else ""
    return f'<p class="alert" role="alert">{frame.say(key if key in TEXT else "login.error.other", **facts)}{more}</p>'


def either(frame: Frame, names: list[str]) -> str:
    return frame.say("login.email.or").join(names)


def address_form(frame: Frame, *, next_path: str, address: str = "", adding: bool = False) -> str:
    say = frame.say
    link = '<input type="hidden" name="link" value="1">' if adding else ""
    return (
        f'<form class="fields" method="post" action="/auth/email" data-wait="{say("login.email.wait")}">'
        f'<input type="hidden" name="next" value="{escape(next_path)}">{link}<label>{say("login.email.address")}'
        f'<input type="email" name="email" value="{escape(address)}" maxlength="254" autocomplete="email" required></label>'
        f'<button class="btn{" primary" if adding else ""}">{say("login.email.go")}</button><span class="muted small" role="status"></span></form>{_WAIT}'
    )


def render_add_email(frame: Frame, *, address: str, error: str = "", facts: dict[str, Any] | None = None) -> str:
    say = frame.say
    body = (f'<p>{say("email.add.how")}</p>{alert(frame, error, facts or {})}{address_form(frame, next_path="/account", address=address, adding=True)}'
            f'<p><a href="/account">{say("email.add.back")}</a></p>')
    return door(frame, say("email.add.title"), body, current="/account")


def render_email_code(frame: Frame, *, address: str, next_path: str, adding: bool, minutes: int, others: list[str], error: str = "",
                      facts: dict[str, Any] | None = None) -> str:
    """Where the code goes, right after it was sent; once the code no longer works, where to get another. It says the same whether
    or not the address has an account."""
    say = frame.say
    kept = f'<input type="hidden" name="next" value="{escape(next_path)}">' + ('<input type="hidden" name="link" value="1">' if adding else "")
    back = "/auth/email" if adding else "/auth/login?" + escape(urlencode({"next": next_path}))
    why, gone = alert(frame, error, facts or {}, others=others), error in _CODE_IS_GONE
    again = (
        f'<form class="fields" method="post" action="/auth/email" data-wait="{say("login.email.wait")}">{kept}'
        f'<input type="hidden" name="email" value="{escape(address)}"><button class="btn{" primary" if gone else ""}">{say("email.late.again")}</button>'
        f'<span class="muted small" role="status"></span></form><p><a href="{back}">{say("email.late.other")}</a></p>{_WAIT}'
    )
    if gone:
        body = f'{why}<p>{say("email.again.how", address=address)}</p>{again}'
    else:
        body = (
            f'<p>{say("email.code.sent", address=address, minutes=minutes)}</p>{why}'
            f'<form class="fields" method="post" action="/auth/email/code">{kept}<label>{say("email.code.field")}'
            '<input class="digits" name="code" inputmode="numeric" autocomplete="one-time-code" maxlength="12" required autofocus></label>'
            f'<button class="btn primary">{say("email.code.add" if adding else "email.code.go")}</button></form>'
            f'<h2>{say("email.late")}</h2><p>{say("email.late.how")}</p>{again}'
        )
    return door(frame, say("email.again.title" if gone else "email.code.title"), body, current="/account" if adding else "/auth/login")


def code_email(lang: str, *, code: str, site: str, adding: bool, minutes: int) -> tuple[str, str, str]:
    """The subject, the text and the HTML of the email. The code is in the subject, so a phone shows it without opening anything."""
    say, kind = speaker(lang), "mail.add" if adding else "mail.code"
    subject = TEXT[f"{kind}.subject"][0 if lang == "zh" else 1].format(code=code)
    lead, rest = say(f"{kind}.lead"), [say(f"{kind}.how", site=site, minutes=minutes), say("mail.care"), say("mail.ignore")]
    text = "\n\n".join([f"{lead}\n{code}", *rest]) + "\n"
    html = (
        f'<!doctype html><html lang="{lang}"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width"></head>'
        '<body style="margin:0;padding:24px;font:16px/1.6 -apple-system,\'PingFang SC\',\'Microsoft YaHei\',\'Segoe UI\',sans-serif;color:#1f1f1f;background:#fff">'
        f'<p style="margin:0">{lead}</p><p style="margin:8px 0 16px;font-size:32px;font-weight:600;letter-spacing:4px">{code}</p>'
        + "".join(f'<p style="margin:0 0 12px">{part}</p>' for part in rest) + "</body></html>"
    )
    return subject, text, html
