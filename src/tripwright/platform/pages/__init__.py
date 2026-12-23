"""Server-rendered pages of the hosted site. Rendering only: no storage, no auth decisions.

``text.py`` holds every sentence in both languages, ``layout.py`` the shared frame and stylesheet. The page modules are
grouped by who reads them: ``visitor`` (anyone), ``access`` (doors: sign-in, passcodes, app permission, errors) and
``apps`` (the AI apps they connected), ``trips`` (a signed-in traveler, and the fictional example that uses the same trip page),
with ``changes`` for the part of it where one sentence becomes a change.
"""
from tripwright.platform.pages.access import (
    render_consent,
    render_error,
    render_link_code,
    render_link_confirm,
    render_link_entry,
    render_link_offer,
    render_link_sent,
    render_login,
    render_share_passcode,
    render_site_passcode,
)
from tripwright.platform.pages.apps import render_connected_apps
from tripwright.platform.pages.changes import Asked, change_error
from tripwright.platform.pages.layout import Frame
from tripwright.platform.pages.text import refusal
from tripwright.platform.pages.trips import render_dashboard, render_example, render_private_overview, render_trip
from tripwright.platform.pages.visitor import render_connect, render_home, render_privacy

__all__ = [
    "Asked", "Frame", "change_error", "refusal",
    "render_connect", "render_connected_apps", "render_consent", "render_dashboard", "render_error", "render_example", "render_home",
    "render_link_code", "render_link_confirm", "render_link_entry", "render_link_offer", "render_link_sent",
    "render_login", "render_privacy", "render_private_overview", "render_share_passcode", "render_site_passcode", "render_trip",
]
