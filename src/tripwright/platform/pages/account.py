"""The account page: who is signed in, how the account is opened, the AI apps it lets in, and the way out."""
from __future__ import annotations

from html import escape

from tripwright.platform.pages.access import way_name
from tripwright.platform.pages.layout import Frame, document
from tripwright.platform.pages.text import Say


def render_account(frame: Frame, *, ways: list[str], addresses: list[str] = (), connected_apps: str = "",
                   more_sign_ins: list[tuple[str, str]] = (), add_email: bool = False,
                   mini_apps: list[str] = (), enter_code: bool = False, can_delete: bool = False,
                   allowance: dict[str, object] | None = None) -> str:
    """``ways`` are the providers this account signs in with, ``addresses`` its email addresses. ``connected_apps`` is that
    section, already rendered. ``more_sign_ins`` are the (name, display name) of the providers it could still add, ``mini_apps``
    the apps it could still be opened from. ``enter_code`` offers the other side of that: joining an account made on the website."""
    say = frame.say
    used = "".join(f"<li>{way_name(frame, way)}</li>" for way in dict.fromkeys(ways) if way != "email")
    used += "".join(f'<li>{say("account.ways.email", address=address)}</li>' for address in addresses)
    who = f'<p>{say("account.who", name=frame.user_name)}</p>' if frame.user_name else ""
    body = (f'<h1>{say("account.title")}</h1>{who}'
            f'<section class="part"><h2>{say("account.ways")}</h2><ul class="says">{used}</ul></section>'
            f'{_more_sign_ins(say, more_sign_ins, add_email, mini_apps)}'
            f'{_allowance_section(say, allowance)}')
    if enter_code:
        body += f'<section class="part"><h2>{say("trips.link.enter")}</h2><p>{say("trips.link.enter.note")}</p></section>'
    body += (f'{connected_apps}<section class="part"><form method="post" action="/auth/logout">'
             f'<button class="btn">{say("nav.sign_out")}</button></form></section>')
    if can_delete:
        body += f'<p class="ends"><a href="/account/delete">{say("delete.account.link")}</a></p>'
    return document(frame, f'{say("account.title")} · TripWright', body, current="/account", narrow=True)


def _more_sign_ins(say: Say, providers: list[tuple[str, str]], add_email: bool, mini_apps: list[str]) -> str:
    if not providers and not add_email and not mini_apps:
        return ""
    buttons = "".join(
        f'<form method="post" action="/auth/oauth/{escape(name)}/start"><input type="hidden" name="link" value="1">'
        f'<input type="hidden" name="next" value="/account">'
        f'<button class="btn">{say("trips.sign_in.add", provider=label)}</button></form>' for name, label in providers
    )
    if add_email:
        buttons += f'<a class="btn" href="/auth/email">{say("trips.sign_in.add.email")}</a>'
    buttons += "".join(
        f'<form method="post" action="/auth/link/new"><input type="hidden" name="to" value="{escape(name)}">'
        f'<button class="btn">{say(f"trips.link.{name}")}</button></form>' for name in mini_apps
    )
    return f'<section class="part"><h2>{say("trips.sign_in")}</h2><p>{say("trips.sign_in.why")}</p><div class="views">{buttons}</div></section>'


def _allowance_section(say: Say, allowance: dict[str, object] | None) -> str:
    if allowance is None:
        return ""
    if allowance.get("unlimited"):
        return (f'<section class="part" id="allowance"><h2>{say("account.allowance")}</h2>'
                f'<p>{say("account.allowance.unlimited")}</p></section>')
    plans_left = int(allowance.get("plans_left") or 0)
    changes_left = int(allowance.get("changes_left") or 0)
    plans_total = int(allowance.get("plans_total") or 1)
    changes_total = int(allowance.get("changes_total") or 5)
    return (
        f'<section class="part" id="allowance"><h2>{say("account.allowance")}</h2>'
        f'<ul class="says"><li>{say("account.allowance.plans", left=plans_left, total=plans_total)}</li>'
        f'<li>{say("account.allowance.changes", left=changes_left, total=changes_total)}</li></ul>'
        f'<p class="muted small">{say("account.allowance.note")}</p></section>'
    )
