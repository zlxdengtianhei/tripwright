"""Choose the page's light/dark appearance for one request, without any script.

Order: ?theme= in the address, then the visitor's saved choice (cookie), then ``auto`` (follow
``prefers-color-scheme``). ``auto`` writes no ``data-theme`` attribute; ``dark`` and ``light`` do.
The top-bar toggle is a plain link that cycles auto -> dark -> light -> auto and the cookie keeps it.
"""
from __future__ import annotations

from urllib.parse import parse_qsl, quote, urlencode

from starlette.datastructures import MutableHeaders
from starlette.requests import Request
from starlette.types import ASGIApp, Receive, Scope, Send

THEME_COOKIE = "tw_theme"
MODES = ("auto", "dark", "light")
NEXT_MODE = {"auto": "dark", "dark": "light", "light": "auto"}
_COOKIE_MAX_AGE = 365 * 86400


def next_mode(mode: str) -> str:
    """The next appearance mode in the topbar cycle (one source for appearance and layout)."""
    return NEXT_MODE.get(mode, "dark")


def from_request(request: Request) -> str:
    """The visitor's explicit choice from ?theme=, then the cookie; ``auto`` when neither names dark or light."""
    query = (request.query_params.get("theme") or "").strip().lower()
    if query in MODES:
        return query
    cookie = (request.cookies.get(THEME_COOKIE) or "").strip().lower()
    if cookie in MODES:
        return cookie
    return "auto"


def negotiate(request: Request) -> str | None:
    """The value of ``data-theme`` for this response, or None to follow the system preference."""
    mode = from_request(request)
    return mode if mode in ("dark", "light") else None


def cycle_link(request: Request, mode: str, *, path: str | None = None) -> str:
    """Address of this page in the next appearance mode, keeping the page's other query choices (such as lang)."""
    query = [(k, v) for k, v in parse_qsl(request.url.query, keep_blank_values=True) if k != "theme"]
    here = "/" + quote(path or request.url.path).lstrip("/")
    return f"{here}?{urlencode([*query, ('theme', next_mode(mode))])}"


class ThemeMiddleware:
    """Keep a ``?theme=`` choice for the visitor's next pages, and tell caches which pages vary by appearance."""

    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            return await self.app(scope, receive, send)
        request = Request(scope)
        chosen = (request.query_params.get("theme") or "").strip().lower()
        chosen = chosen if chosen in MODES else None
        secure = request.url.scheme == "https" or request.headers.get("x-forwarded-proto", "").lower() == "https"

        async def themed(message):
            if message["type"] == "http.response.start":
                headers = MutableHeaders(scope=message)
                page = headers.get("content-type", "").startswith("text/html")
                if page:
                    headers.add_vary_header("Cookie")
                if chosen and (page or 300 <= message["status"] < 400):
                    headers.append("set-cookie", f"{THEME_COOKIE}={chosen}; Max-Age={_COOKIE_MAX_AGE}; Path=/; "
                                                 f"SameSite=Lax{'; Secure' if secure else ''}")
            await send(message)

        await self.app(scope, receive, themed)
