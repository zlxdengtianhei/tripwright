"""The frame every server-rendered page shares: head, header, language switch, stylesheet, copy button."""
from __future__ import annotations

from dataclasses import dataclass
from functools import lru_cache
from html import escape
from pathlib import Path
from urllib.parse import quote

from tripwright.platform.appearance import next_mode
from tripwright.platform.locale import HTML_LANG
from tripwright.platform.pages.text import Say, speaker
from tripwright.site import theme

SITE_THEME = "fieldguide"
SOURCE_URL = "https://github.com/zlxdengtianhei/tripwright"
ISSUES_URL = SOURCE_URL + "/issues"
SETUP_URL = SOURCE_URL + "/blob/main/deploy/SETUP.md"

_MARK = (
    '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 32 32" width="28" height="28" aria-hidden="true">'
    '<path d="M 3 25 L 12 9 L 17 17 L 21 12 L 29 25 Z" fill="#0f766e"/>'
    '<path d="M 6.5 25 c 2.6 -4.6 5.6 -5.2 8.5 -8.6 2.2 -2.6 4.2 -4.1 6.2 -5.4" fill="none" '
    'stroke="#ffffff" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"/></svg>'
)
# The topbar mark uses theme variables so the dark theme gets steel blue + blue-charcoal, not green.
_MARK_BRAND = _MARK.replace('fill="#0f766e"', 'fill="var(--accent)"').replace('stroke="#ffffff"', 'stroke="var(--ground)"')
_ICON = f'<link rel="icon" href="data:image/svg+xml,{quote(_MARK)}">'

# Thin line SVG icons for the appearance toggle (sun / moon / auto), no script and no emoji.
_SUN = ('<svg viewBox="0 0 24 24" width="20" height="20" aria-hidden="true" fill="none" stroke="currentColor" '
        'stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"><circle cx="12" cy="12" r="4"/>'
        '<path d="M12 2v2M12 20v2M4.93 4.93l1.41 1.41M17.66 17.66l1.41 1.41M2 12h2M20 12h2'
        'M6.34 17.66l-1.41 1.41M19.07 4.93l-1.41 1.41"/></svg>')
_MOON = ('<svg viewBox="0 0 24 24" width="20" height="20" aria-hidden="true" fill="none" stroke="currentColor" '
         'stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"><path d="M21 12.79A9 9 0 1 1 11.21 3 7 7 0 0 0 21 12.79z"/>'
         '</svg>')
_AUTO = ('<svg viewBox="0 0 24 24" width="20" height="20" aria-hidden="true" fill="none" stroke="currentColor" '
         'stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"><circle cx="12" cy="12" r="9"/>'
         '<path d="M12 3v18" /><path d="M12 3a9 9 0 0 1 0 18z" fill="currentColor" stroke="none"/></svg>')

# The button stays hidden until the script runs, so a page without scripts shows only the address to select.
_COPY_SCRIPT = """document.querySelectorAll("button[data-copy]").forEach(function(b){
b.hidden=false;var idle=b.textContent;
b.addEventListener("click",function(){
var field=b.parentNode.querySelector("input");
function done(){b.textContent=b.dataset.done;setTimeout(function(){b.textContent=idle;},2000);}
function select(){field.focus();field.select();if(document.execCommand("copy"))done();}
if(navigator.clipboard)navigator.clipboard.writeText(field.value).then(done,select);else select();
});});"""


@dataclass(frozen=True)
class Frame:
    """What a page's header needs to know about this request."""

    lang: str
    switch: dict[str, str] | None = None
    user_name: str | None = None  # None: nobody is signed in; empty: an account without a name
    can_sign_in: bool = False
    apps: bool = True  # this server lets the reader connect an AI app
    theme: str | None = None  # explicit data-theme value (dark/light); None follows the system
    theme_mode: str = "auto"  # auto/dark/light, for the next state and icon of the toggle
    theme_switch: str = ""  # href of the topbar toggle; empty falls back to a relative query link

    @property
    def signed_in(self) -> bool:
        return self.user_name is not None

    @property
    def say(self) -> Say:
        return speaker(self.lang, apps=self.apps)


@lru_cache(maxsize=1)
def stylesheet() -> str:
    scheme = theme.load(SITE_THEME)
    own = Path(__file__).with_name("site.css").read_text(encoding="utf-8")
    missing = theme.used(own) - set(scheme.variables)
    if missing:
        raise ValueError(f"site.css reads values the design file does not give: {', '.join(sorted(missing))}")
    return theme.style(SITE_THEME) + "\n" + own


def copy_line(say: Say, address: str) -> str:
    return (
        f'<div class="copyline"><input type="text" readonly value="{escape(address)}" aria-label="{say("address")}">'
        f'<button type="button" class="btn" data-copy data-done="{say("copied")}" hidden>{say("copy")}</button></div>'
    )


def _switch(frame: Frame) -> str:
    if not frame.switch:
        return ""
    links = "".join(
        f'<a href="{escape(frame.switch[code])}" hreflang="{HTML_LANG[code]}" lang="{HTML_LANG[code]}"'
        f'{_current(code == frame.lang, "true")}>{label}</a>'
        for code, label in (("zh", "中文"), ("en", "EN"))
    )
    return f'<div class="lang" role="group" aria-label="{frame.say("lang.label")}">{links}</div>'


def _current(yes: bool, value: str = "page") -> str:
    return f' aria-current="{value}"' if yes else ""


def _theme_toggle(frame: Frame) -> str:
    """A compact 44x44 pure link that cycles auto -> dark -> light -> auto (no script, cookie keeps it)."""
    say = frame.say
    mode = frame.theme_mode if frame.theme_mode in ("dark", "light") else "auto"
    nxt = next_mode(mode)
    icon = {"auto": _AUTO, "dark": _SUN, "light": _MOON}[mode]
    label = say(f"theme.to.{nxt}")
    href = frame.theme_switch or f"?theme={nxt}"
    return (f'<a class="theme-toggle" href="{escape(href)}" aria-label="{escape(label)}" '
            f'title="{escape(label)}" data-theme-toggle="{nxt}">{icon}</a>')


def _navigation(frame: Frame, current: str) -> str:
    first = ("/", "nav.trips") if frame.signed_in else ("/example", "nav.example")
    links = "".join(f'<a href="{href}"{_current(href == current)}>{frame.say(key)}</a>' for href, key in [first])
    return f'<nav class="site-nav" aria-label="{frame.say("nav.label")}">{links}</nav>'


def _account(frame: Frame, current: str) -> str:
    if frame.signed_in:
        label = f' aria-label="{frame.say("nav.account", name=frame.user_name)}"' if frame.user_name else ""
        return (f'<a class="btn account" href="/account"{label}{_current(current == "/account")}>'
                f'<span>{escape(frame.user_name) if frame.user_name else frame.say("nav.account.unnamed")}</span></a>')
    if frame.can_sign_in and current != "/auth/login":
        return f'<a class="btn" href="/auth/login">{frame.say("nav.sign_in")}</a>'
    return ""


def document(frame: Frame, title: str, body: str, *, current: str = "", door: bool = False, narrow: bool = False) -> str:
    """One page. ``title`` is plain text. A ``door`` stands in front of the whole site, so it links to nothing behind it.
    A ``narrow`` page reads in one column in the middle."""
    say = frame.say
    column = "wrap narrow" if narrow else "wrap"
    brand = f"{_MARK_BRAND}<span>TripWright</span>"
    toggle = _theme_toggle(frame)
    if door:
        bar, footer, icon = f'<span class="brand">{brand}</span><span class="site-tools">{_switch(frame)}{toggle}</span>', "", ""
    else:
        bar = f'<a class="brand" href="/">{brand}</a>{_navigation(frame, current)}<span class="site-tools">{_switch(frame)}{toggle}{_account(frame, current)}</span>'
        apps_line = ""
        if frame.apps:
            apps_href = "/connect" if frame.signed_in else "/auth/login?next=%2Fconnect"
            apps_line = f' · <a href="{apps_href}">{say("foot.apps")}</a>'
        footer = f'<footer class="{column}">TripWright · <a href="{SOURCE_URL}">{say("foot.source")}</a> · <a href="/privacy">{say("foot.privacy")}</a>{apps_line}</footer>'
        icon = _ICON
    attributes = f'data-theme="{frame.theme}"' if frame.theme in ("dark", "light") else ""
    script = f"<script>{_COPY_SCRIPT}</script>" if "data-copy" in body else ""
    return (
        f'<!doctype html><html lang="{HTML_LANG[frame.lang]}" data-language="{frame.lang}"{(" " + attributes) if attributes else ""}><head><meta charset="utf-8">'
        f'<meta name="viewport" content="width=device-width,initial-scale=1"><meta name="referrer" content="strict-origin-when-cross-origin"><title>{escape(title)}</title>'
        f'{icon}<style>{stylesheet()}</style></head><body><a class="skip" href="#main">{say("nav.skip")}</a>'
        f'<header class="top"><div class="bar wrap site-bar">{bar}</div></header>'
        f'<main id="main" class="{column}">{body}</main>{footer}{script}</body></html>'
    )


def door(frame: Frame, title: str, body: str, *, kind: str = "", outside: bool = False, current: str = "") -> str:
    """A page with one thing to do on it. ``outside`` puts it in front of the whole site."""
    return document(frame, f"{title} · TripWright", f'<div class="door {kind}"><h1>{escape(title)}</h1>{body}</div>', door=outside, current=current)
