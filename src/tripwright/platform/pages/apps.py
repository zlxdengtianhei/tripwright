"""The AI apps a person connected, each with a button that ends its access. Part of the account page."""
from __future__ import annotations

import re
from datetime import UTC, datetime
from html import escape
from typing import Protocol

from tripwright.platform.pages.layout import Frame
from tripwright.platform.pages.text import Say, date_span

_ON_DEVICE = re.compile(r"(localhost|127\.0\.0\.1|\[?::1\]?)(:\d+)?")


def is_on_device(host: str) -> bool:
    return _ON_DEVICE.fullmatch(host) is not None


class App(Protocol):
    client_id: str
    name: str
    proven_host: str
    return_hosts: tuple[str, ...]
    connected_at: float


def _origin(say: Say, app: App) -> str:
    """Where the app comes from. Its name is its own claim, so this is what tells a real one from a copy."""
    elsewhere = [host for host in app.return_hosts if not is_on_device(host) and host != app.proven_host]
    places = [escape(host) for host in filter(None, [app.proven_host, *elsewhere])]
    if len(elsewhere) < len(app.return_hosts) and any(map(is_on_device, app.return_hosts)):
        places.append(say("apps.on_device"))
    return " · ".join(places)


def render_connected_apps(frame: Frame, apps: list[App], *, just_ended: bool = False) -> str:
    """Empty when no app is connected, none was just disconnected and this reader cannot connect one."""
    say = frame.say
    done = f'<p class="notice" role="status">{say("apps.ended")}</p>' if just_ended else ""
    connect = f'<p><a href="/connect">{say("nav.connect")}</a></p>' if frame.apps else ""
    if not apps:
        inner = done + (f'<p>{say("apps.none")}</p>' if frame.apps else "") + connect
        return f'<section class="part" id="apps"><h2>{say("apps.title")}</h2>{inner}</section>' if inner else ""
    rows = []
    for app in apps:
        day = datetime.fromtimestamp(app.connected_at, UTC).date().isoformat()
        rows.append(
            f'<li><span><b>{escape(app.name)}</b><small>{_origin(say, app)}</small>'
            f'<small>{say("apps.since", day=date_span(day, day, frame.lang))}</small></span>'
            f'<form method="post" action="/auth/apps/disconnect"><input type="hidden" name="app" value="{escape(app.client_id)}">'
            f'<button class="btn" aria-label="{say("apps.end.which", app=app.name)}">{say("apps.end")}</button></form></li>'
        )
    return (f'<section class="part" id="apps"><h2>{say("apps.title")}</h2>{done}<p>{say("apps.note")}</p>{connect}'
            f'<ul class="applist">{"".join(rows)}</ul></section>')
