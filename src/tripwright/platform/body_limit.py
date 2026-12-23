"""One limit on how much anyone may send, for every route, before a handler reads the request into memory."""
from __future__ import annotations

from starlette.datastructures import Headers
from starlette.exceptions import HTTPException
from starlette.responses import JSONResponse

MAX_BODY = 1024 * 1024  # what the MCP transport takes; no page or API of ours needs more


class BodyLimitMiddleware:
    def __init__(self, app, *, max_bytes: int = MAX_BODY):
        self.app, self.max_bytes = app, max_bytes

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http":
            return await self.app(scope, receive, send)
        declared = Headers(scope=scope).get("content-length", "")
        if declared.isdigit() and int(declared) > self.max_bytes:
            return await JSONResponse({"error": "request_too_large"}, 413, headers={"Connection": "close"})(scope, receive, send)
        read = 0

        async def counted():
            nonlocal read
            message = await receive()
            if message["type"] == "http.request":
                read += len(message.get("body", b""))
                if read > self.max_bytes:  # sent in pieces, without saying how much
                    raise HTTPException(413, "The request is too large")
            return message

        await self.app(scope, counted, send)
