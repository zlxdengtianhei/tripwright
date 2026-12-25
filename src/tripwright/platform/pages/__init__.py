"""Server-rendered pages of the hosted site. Rendering only: no storage, no auth decisions.

``text.py`` holds every sentence in both languages, ``layout.py`` the shared frame and stylesheet. The page modules are
grouped by who reads them: ``visitor`` (anyone), ``access`` (doors: sign-in, passcodes, app permission, errors) with
``email`` for the codes sent by email, ``account`` (their sign-ins, with ``apps`` for the AI apps they connected), ``trips``
(a signed-in traveler, and the fictional example that uses the same trip page), with ``changes`` for the part of it where
one sentence becomes a change and ``deletion`` for the pages that ask before something is deleted.
"""
from tripwright.platform.pages.access import (
    account_name,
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
from tripwright.platform.pages.account import render_account
from tripwright.platform.pages.apps import render_connected_apps
from tripwright.platform.pages.changes import Asked, change_error
from tripwright.platform.pages.deletion import is_confirmed, render_account_deleted, render_delete_account, render_delete_trip
from tripwright.platform.pages.email import code_email, render_add_email, render_email_code
from tripwright.platform.pages.guides import render_guides
from tripwright.platform.pages.layout import Frame
from tripwright.platform.pages.planning import render_planning
from tripwright.platform.pages.text import guide_error, plan_error, refusal
from tripwright.platform.pages.trips import render_dashboard, render_example, render_private_overview, render_trip
from tripwright.platform.pages.visitor import render_connect, render_home, render_not_invited, render_privacy

__all__ = [
    "Asked", "Frame", "account_name", "change_error", "code_email", "guide_error", "is_confirmed", "plan_error", "refusal",
    "render_account", "render_account_deleted", "render_add_email", "render_email_code", "render_connect", "render_not_invited", "render_connected_apps", "render_consent", "render_dashboard",
    "render_delete_account", "render_delete_trip", "render_error", "render_example", "render_home",
    "render_link_code", "render_link_confirm", "render_link_entry", "render_link_offer", "render_link_sent",
    "render_guides", "render_login", "render_planning", "render_privacy", "render_private_overview", "render_share_passcode",
    "render_site_passcode", "render_trip",
]
