"""Keep a site whose public address is https off plain http, also behind a tunnel or proxy that accepts both."""
from __future__ import annotations

from starlette.datastructures import Headers, MutableHeaders
from starlette.responses import PlainTextResponse, RedirectResponse

# One month, and this host only: long enough to cover return visits, short enough to live with a mistake.
STRICT_TRANSPORT = "max-age=2592000"


class HttpsOnlyMiddleware:
    """Judged by what the proxy says the visitor used. A request without that header, such as a health check from
    inside the machine, passes."""

    def __init__(self, app, *, public_origin: str):
        self.app, self.origin = app, public_origin.rstrip("/")

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http":
            return await self.app(scope, receive, send)
        headers = Headers(scope=scope)
        used = headers.get("x-forwarded-proto", "").split(",")[0].strip().lower()
        if used == "http":
            if scope["method"] in ("GET", "HEAD") and "authorization" not in headers:
                query = scope.get("query_string", b"").decode("latin-1")
                path = scope.get("raw_path", scope["path"].encode()).decode("latin-1").split("?")[0]
                response = RedirectResponse(self.origin + path + (f"?{query}" if query else ""), 308)
            else:
                # No redirect: a client that silently follows it would go on sending its token in the clear.
                response = PlainTextResponse(f"Use {self.origin}\n", 403)
            return await response(scope, receive, send)

        async def strict(message):
            if used == "https" and message["type"] == "http.response.start":
                MutableHeaders(scope=message)["Strict-Transport-Security"] = STRICT_TRANSPORT
            await send(message)

        await self.app(scope, receive, strict)
