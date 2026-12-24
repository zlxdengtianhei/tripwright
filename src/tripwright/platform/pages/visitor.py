"""Pages anyone can read: what this is, and how to connect an AI app."""
from __future__ import annotations

from html import escape

from tripwright.platform.pages.layout import ISSUES_URL, SETUP_URL, Frame, copy_line, document
from tripwright.platform.pages.text import COMPANIES
from tripwright.platform.pages.trips import example_excerpt

_CLAUDE_HELP = "https://support.claude.com/en/articles/11175166-get-started-with-custom-connectors-using-remote-mcp"
_OPENAI_HELP = "https://developers.openai.com/api/docs/guides/custom-mcp-server"


def render_home(frame: Frame, *, one_sentence: bool = False, demos: list[tuple[str, dict[str, str]]] = ()) -> str:
    """``one_sentence``: this server has a model that changes a trip on its page. ``demos`` are (address, title) of public
    pages it also hosts."""
    say = frame.say
    see = f'<a class="btn{"" if frame.can_sign_in else " primary"}" href="/example">{say("home.example")}</a>'
    start = f'<a class="btn primary" href="/auth/login">{say("home.start")}</a>' if frame.can_sign_in else ""
    rows = "".join(
        f'<tr><th scope="row">{say(f"home.diff.{case}")}</th>'
        f'<td data-label="{say("home.diff.plain")}">{say(f"home.diff.{case}.plain")}</td>'
        f'<td data-label="{say("home.diff.with")}">{say(f"home.diff.{case}.with")}</td></tr>'
        for case in (("chat", "plan", "shots", "facts") if frame.apps else ("chat", "plan", "facts"))  # a screenshot comes in through an AI app
    )
    steps = "".join(
        f'<li><span class="n">{n}</span><div><h3>{say(f"home.how.{step}")}</h3><p>{say(f"home.how.{step}.note")}</p></div></li>'
        for n, step in enumerate(["create", "sentence" if one_sentence else "hand", *(["app"] if frame.apps else [])], 1)
    )
    more = "".join(f'<a href="{escape(href)}">{escape(title[frame.lang])}</a>' for href, title in demos)
    if more:
        more = f'<section class="part"><h2>{say("home.demos")}</h2><div class="views">{more}</div></section>'
    body = (
        f'<div class="hero"><div><h1>{say("home.h1")}</h1><p class="lede">{say("home.lede.sentence" if one_sentence else "home.lede")}</p>'
        f'<div class="btnrow">{start}{see}</div></div>{example_excerpt(frame)}</div>'
        f'<section class="part"><h2>{say("home.diff")}</h2><table class="compare"><thead><tr><th scope="col">{say("home.diff.case")}</th>'
        f'<th scope="col">{say("home.diff.plain")}</th><th scope="col">{say("home.diff.with")}</th></tr></thead><tbody>{rows}</tbody></table></section>'
        f'<section class="part"><h2>{say("home.how")}</h2><ol class="steps">{steps}</ol></section>'
        f'<section class="part"><h2>{say("home.self")}</h2><p>{say("home.self.note", url=SETUP_URL)}</p></section>{more}'
    )
    return document(frame, say("home.title"), body)


def render_not_invited(frame: Frame) -> str:
    say = frame.say
    body = f'<h1>{say("connect.title")}</h1><p class="lede">{say("connect.closed")}</p><p><a class="btn" href="/">{say("trip.back")}</a></p>'
    return document(frame, f'{say("connect.title")} · TripWright', body, narrow=True)


def render_connect(frame: Frame, *, mcp_url: str) -> str:
    say = frame.say

    def steps(app: str) -> str:
        return "".join(f'<li><span class="n">{n}</span><p>{say(f"connect.{app}.{n}")}</p></li>' for n in (1, 2, 3))

    def app(name: str, inner: str) -> str:
        return f'<section class="part"><h2>{say(f"connect.{name}")}</h2>{inner}</section>'

    url = escape(mcp_url)
    code = (
        f'<p>{say("connect.code.1")}</p><pre class="line">claude mcp add --transport http tripwright {url}</pre>'
        f'<p>{say("connect.code.2")}</p><pre class="line">codex mcp add tripwright --url {url}\ncodex mcp login tripwright</pre>'
    )
    says = "".join(f"<li>{say(f'connect.say.{n}')}</li>" for n in range(4))
    body = (
        f'<h1>{say("connect.title")}</h1><p class="lede">{say("connect.lede")}</p>{copy_line(say, mcp_url)}<p>{say("connect.once")}</p><p>{say("connect.end")}</p>'
        + app("claude", f'<ol class="steps">{steps("claude")}</ol>')
        + app("chatgpt", f'<ol class="steps">{steps("chatgpt")}</ol>')
        + app("code", code)
        + app("say", f'<ul class="says">{says}</ul>')
        + f'<p class="muted small">{say("connect.source", claude=_CLAUDE_HELP, openai=_OPENAI_HELP)}</p>'
    )
    return document(frame, f'{say("connect.title")} · TripWright', body, current="/connect", narrow=True)


def render_privacy(frame: Frame, *, contact_email: str | None = None, asks: str | None = None, guides: bool = False,
                   plans: bool = False, mail_server: str | None = None) -> str:
    """``asks``: the vendor whose model answers sentences on a trip page. ``guides``: guides can be uploaded here. ``plans``: the
    site plans whole trips. ``mail_server``: who carries the codes for signing in by email."""
    say = frame.say
    contact = (say("privacy.contact.email", email=escape(contact_email)) if contact_email
               else say("privacy.contact.issue", url=ISSUES_URL))
    notes = {}
    if mail_server:
        notes["account"] = say("privacy.account.note") + say("privacy.account.email", mail_server=mail_server)
    if asks:
        notes["model"] = f'{say("privacy.model.note", company=COMPANIES[asks])}{say(f"privacy.kept.{asks}")}'
    if guides:
        notes["guides"] = f'{say("privacy.guides.note")}{say("privacy.kept.vertex")}'
    if plans:
        notes["plans"] = f'{say("privacy.plans.note")}{say("privacy.kept.vertex")}{say("privacy.plans.places")}</p><p>{say("privacy.plans.count")}'
    parts = "".join(
        f'<section class="part" id="{part}"><h2>{say(f"privacy.{part}")}</h2><p>{notes.get(part) or say(f"privacy.{part}.note")}</p>'
        + (f"<p>{contact}</p>" if part == "delete" else "") + "</section>"
        for part in ("account", "trips", *(part for part in ("model", "guides", "plans") if part in notes), "ai", "chat", "lookup", "count", "log", "backup", "delete")
    )
    return document(frame, f'{say("privacy.title")} · TripWright',
                    f'<h1>{say("privacy.title")}</h1><p class="lede">{say("privacy.lede")}</p>{parts}', current="/privacy", narrow=True)
