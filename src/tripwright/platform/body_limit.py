"""One limit on how much anyone may send, for every route, before a handler reads the request into memory."""
from __future__ import annotations

from collections.abc import Mapping

from starlette.datastructures import Headers
from starlette.exceptions import HTTPException
from starlette.responses import JSONResponse

MAX_BODY = 1024 * 1024  # what the MCP transport takes; no page or API of ours needs more


class BodyLimitMiddleware:
    def __init__(self, app, *, max_bytes: int = MAX_BODY, larger: Mapping[tuple[str, str], int] | None = None):
        """``larger``: what a method may send to the addresses that begin so, where the handler writes it down as it comes."""
        self.app, self.max_bytes, self.larger = app, max_bytes, larger or {}

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http":
            return await self.app(scope, receive, send)
        limit = next((size for (method, begin), size in self.larger.items()
                      if scope["method"] == method and scope["path"].startswith(begin)), self.max_bytes)
        declared = Headers(scope=scope).get("content-length", "")
        if declared.isdigit() and int(declared) > limit:
            return await JSONResponse({"error": "request_too_large"}, 413, headers={"Connection": "close"})(scope, receive, send)
        read = 0

        async def counted():
            nonlocal read
            message = await receive()
            if message["type"] == "http.request":
                read += len(message.get("body", b""))
                if read > limit:  # sent in pieces, without saying how much
                    raise HTTPException(413, "The request is too large")
            return message

        await self.app(scope, counted, send)
