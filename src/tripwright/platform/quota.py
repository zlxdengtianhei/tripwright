"""How often one caller may ask, per minute.

The site's own pages and sign-in are counted by network address. AI apps are counted by the account they act for: ChatGPT
and Claude send many people's calls from the same few addresses, so a count by address would punish strangers for each other.
"""
from __future__ import annotations

import ipaddress

from starlette.concurrency import run_in_threadpool
from starlette.requests import Request
from starlette.responses import JSONResponse, Response

from tripwright.platform.valkey_limiter import RateLimiterPort

# Every message of an AI app, for one account. Notion allows 180 a minute for each person on its hosted MCP server
# (developers.notion.com/guides/mcp/overview); one question here can set several helpers looking things up at the same time.
APP_CALLS = 300
# An app exchanges one code when it connects, then refreshes once an hour. One address serving 36,000 connected people
# would reach this.
TOKEN_CALLS = 600


def caller_address(request: Request) -> str:
    """An IPv6 customer holds at least a /64 and can pick a new address in it for every request, so it counts as one."""
    host = request.client.host if request.client else "unknown"
    try:
        address = ipaddress.ip_address(host)
    except ValueError:
        return host
    return host if address.version == 4 else str(ipaddress.ip_network((address, 64), strict=False))


class Quota:
    def __init__(self, limiter: RateLimiterPort) -> None:
        self._limiter = limiter

    async def __call__(self, what: str, who: str, limit: int) -> Response | None:
        """The refusal to send, or None when the call may go on."""
        try:
            result = await run_in_threadpool(self._limiter.check_and_consume, f"{what}:{who}", limit=limit, window_seconds=60)
        except Exception:
            return JSONResponse({"error": "quota_unavailable"}, 503)
        if result.allowed:
            return None
        return JSONResponse({"error": "rate_limited"}, 429, headers={"Retry-After": str(result.reset_after_seconds)})
