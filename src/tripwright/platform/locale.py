"""Choose the interface language for one request.

Order: ?lang= in the address, then the visitor's saved choice (cookie), then the browser's
Accept-Language, then English. Every page that varies by language goes through ``negotiate``.
"""
from __future__ import annotations

from urllib.parse import parse_qsl, quote, urlencode

from starlette.datastructures import MutableHeaders
from starlette.requests import Request
from starlette.types import ASGIApp, Receive, Scope, Send

LANGUAGES = ("zh", "en")
DEFAULT_LANGUAGE = "en"
LANG_COOKIE = "tw_lang"
HTML_LANG = {"zh": "zh-CN", "en": "en"}
_COOKIE_MAX_AGE = 365 * 86400


def _supported(tag: str | None) -> str | None:
    primary = (tag or "").strip().lower().replace("_", "-").split("-")[0]
    return primary if primary in LANGUAGES else None


def from_accept_language(header: str | None) -> str | None:
    """Return the supported language the browser prefers most, or None when it names none."""
    ranked: list[tuple[float, int, str]] = []
    for position, part in enumerate((header or "")[:1000].split(",")):
        tag, *params = [piece.strip() for piece in part.split(";")]
        language, quality = _supported(tag), 1.0
        for param in params:
            if param.lower().startswith("q="):
                try:
                    quality = float(param[2:])
                except ValueError:
                    quality = 0.0
        if language and 0 < quality <= 1:
            ranked.append((-quality, position, language))
    return min(ranked)[2] if ranked else None


def negotiate(request: Request) -> str:
    return (
        _supported(request.query_params.get("lang"))
        or _supported(request.cookies.get(LANG_COOKIE))
        or from_accept_language(request.headers.get("accept-language"))
        or DEFAULT_LANGUAGE
    )


def switch_links(request: Request, *, path: str | None = None) -> dict[str, str]:
    """Address of the current page in each language. Pass ``path`` when the page answers a POST."""
    query = [] if path else [(k, v) for k, v in parse_qsl(request.url.query, keep_blank_values=True) if k != "lang"]
    here = "/" + quote(path or request.url.path).lstrip("/")  # one slash: never an address on another host
    return {lang: f"{here}?{urlencode([*query, ('lang', lang)])}" for lang in LANGUAGES}


class LanguageMiddleware:
    """Keep a ``?lang=`` choice for the visitor's next pages, and tell caches which pages vary by language.

    The cookie is readable by scripts on purpose: the web app and the trip pages switch language without a reload.
    """

    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            return await self.app(scope, receive, send)
        request = Request(scope)
        chosen = _supported(request.query_params.get("lang"))
        secure = request.url.scheme == "https" or request.headers.get("x-forwarded-proto", "").lower() == "https"

        async def localized(message):
            if message["type"] == "http.response.start":
                headers = MutableHeaders(scope=message)
                page = headers.get("content-type", "").startswith("text/html")
                if page:
                    headers.add_vary_header("Accept-Language")
                    headers.add_vary_header("Cookie")
                if chosen and (page or 300 <= message["status"] < 400):
                    headers.append("set-cookie", f"{LANG_COOKIE}={chosen}; Max-Age={_COOKIE_MAX_AGE}; Path=/; "
                                                 f"SameSite=Lax{'; Secure' if secure else ''}")
            await send(message)

        await self.app(scope, receive, localized)
