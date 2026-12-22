"""Choose the interface language for one request.

Order: ?lang= in the address, then the visitor's saved choice (cookie), then the browser's
Accept-Language, then English. Every page that varies by language goes through ``negotiate``.
"""
from __future__ import annotations

from starlette.requests import Request

LANGUAGES = ("zh", "en")
DEFAULT_LANGUAGE = "en"
LANG_COOKIE = "tw_lang"
HTML_LANG = {"zh": "zh-CN", "en": "en"}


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
