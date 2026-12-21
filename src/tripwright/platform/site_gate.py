"""Outer ASGI boundary for a private preview, independent of application auth."""
from __future__ import annotations

import base64
import hmac
import html
import math
import os
import re
import secrets
import stat
import time
from collections import OrderedDict
from pathlib import Path
from urllib.parse import parse_qs, unquote

from starlette.datastructures import MutableHeaders
from starlette.requests import Request
from starlette.responses import HTMLResponse, JSONResponse, RedirectResponse
from starlette.types import ASGIApp, Receive, Scope, Send

_COOKIE = "tw_site_gate"
_TTL = 86400
_WINDOW = 900
_LIMIT = 8
_UNLOCK = "/_gate/unlock"


def read_site_passcode(path: Path) -> str:
    try:
        with os.fdopen(os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK), "rb") as stream:
            mode = os.fstat(stream.fileno()).st_mode
            if stat.S_ISREG(mode) and stat.S_IMODE(mode) == 0o600:
                value = stream.read(4097).strip().decode()
                if value and len(value.encode()) <= 4096:
                    return value
    except (OSError, UnicodeError):
        pass
    raise ValueError("Expected a non-empty regular 0600 site passcode file")


def _safe_next(value: str) -> str:
    check = value
    for _ in range(5):
        if (not check.startswith("/") or check.startswith("//")
                or re.search(r"[\x00-\x1f\x7f\\]|[a-z][a-z0-9+.-]*:", check, re.I)):
            return "/"
        decoded = unquote(check)
        if decoded == check:
            return value
        check = decoded
    return "/"


def _form(target: str, status: int) -> HTMLResponse:
    return HTMLResponse(f"""<!doctype html><html lang="zh-CN"><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>TripWright 私有预览</title>
<style>body{{margin:0;background:#f5f3ee;color:#1f3a52;font:16px/1.55 system-ui}}
main{{margin:14vh auto;padding:24px;max-width:380px}}h1{{font-size:24px}}
form{{background:white;padding:24px;border:1px solid #ddd7cc;border-radius:10px}}
input,button{{width:100%;padding:12px;box-sizing:border-box;font:inherit;border:1px solid #ddd7cc;
border-radius:10px;margin-top:12px}}button{{background:#1f3a52;color:white;cursor:pointer}}</style>
<main><h1>TripWright 私有预览</h1><form action="{_UNLOCK}" method="post">
<label>请输入访问口令<input required autofocus type="password" name="passcode" autocomplete="current-password"></label>
<input type="hidden" name="next" value="{html.escape(_safe_next(target))}">
<button>解锁预览</button></form></main></html>""", status, headers={
        "Content-Security-Policy": "default-src 'none'; style-src 'unsafe-inline'; form-action 'self'; frame-ancestors 'none'"
    })


def _credentials(request: Request) -> list[bytes]:
    values = []
    if "x-tripwright-site-passcode" in request.headers:
        values.append(request.headers["x-tripwright-site-passcode"].encode("latin1"))
    scheme, _, encoded = request.headers.get("authorization", "").partition(" ")
    if scheme.lower() == "basic":
        try:
            values.append(base64.b64decode(encoded, validate=True).partition(b":")[2])
        except ValueError:
            values.append(b"")
    return values


class SitePasscodeGateMiddleware:
    def __init__(self, app: ASGIApp, *, passcode_file: Path | None = None,
                 passcode: str | None = None, signing_secret: str | bytes | None = None):
        self.app = app
        if passcode_file is not None:
            passcode = read_site_passcode(passcode_file)
        if not passcode or not passcode.strip():
            raise ValueError("A site passcode is required")
        self._password = passcode.encode()
        secret = signing_secret or secrets.token_bytes(32)
        self._key = hmac.digest(secret.encode() if isinstance(secret, str) else secret,
                                b"tripwright/site/v1\0" + self._password, "sha256")
        self._failures: OrderedDict[str, list[float]] = OrderedDict()

    def _sign(self, payload: str) -> str:
        return hmac.digest(self._key, payload.encode(), "sha256").hex()

    def _valid(self, cookie: str) -> bool:
        if not re.fullmatch(r"[0-9]{1,12}\.[0-9a-f]{32}\.[0-9a-f]{64}", cookie):
            return False
        payload, signature = cookie.rsplit(".", 1)
        return (hmac.compare_digest(self._sign(payload), signature)
                and int(payload.split(".")[0]) > time.time())

    async def __call__(self, scope: Scope, receive: Receive, send: Send):
        if scope["type"] == "lifespan":
            return await self.app(scope, receive, send)
        if scope["type"] != "http":
            return await send({"type": "websocket.close", "code": 1008})

        async def private(message):
            if message["type"] == "http.response.start":
                headers = MutableHeaders(scope=message)
                headers["Cache-Control"] = "private, no-store"
                headers["X-Robots-Tag"] = "noindex, nofollow"
                headers["Referrer-Policy"] = "no-referrer"
            await send(message)

        request = Request(scope, receive)
        path, method = scope["path"], scope["method"]
        if path == "/healthz" and method == "GET":
            return await self.app(scope, receive, private)
        secure = scope["scheme"] == "https" or request.headers.get("x-forwarded-proto", "").lower() == "https"
        if path == "/_gate/logout" and method == "POST":
            response = RedirectResponse(_UNLOCK, 303)
            response.delete_cookie(_COOKIE, path="/", secure=secure, httponly=True, samesite="lax")
            return await response(scope, receive, private)
        if path == _UNLOCK and method == "GET":
            return await _form(request.query_params.get("next", "/"), 200)(scope, receive, private)

        unlock = path == _UNLOCK and method == "POST"
        ip = (request.headers.get("cf-connecting-ip") or
              request.headers.get("x-forwarded-for", "").split(",")[0] or
              (request.client.host if request.client else "unknown")).strip()
        values = _credentials(request)
        target = "/"
        if unlock:
            data = bytearray()
            async for chunk in request.stream():
                if len(data) + len(chunk) > 16384:
                    return await JSONResponse({"error": "too_large"}, 413)(scope, receive, private)
                data.extend(chunk)
            fields = parse_qs(data.decode(errors="replace"))
            values = [fields.get("passcode", [""])[0].encode()]
            target = _safe_next(fields.get("next", ["/"])[0])

        now = time.monotonic()
        failures = [stamp for stamp in self._failures.get(ip, []) if stamp > now - _WINDOW]
        valid = not unlock and self._valid(request.cookies.get(_COOKIE, ""))
        if not valid and len(failures) < _LIMIT and values:
            valid = any(hmac.compare_digest(value, self._password) for value in values)
            if not valid:
                failures.append(now)
                self._failures[ip] = failures
                self._failures.move_to_end(ip)
                if len(self._failures) > 10000:
                    self._failures.popitem(last=False)
        if valid:
            self._failures.pop(ip, None)
            if unlock:
                payload = f"{int(time.time()) + _TTL}.{secrets.token_hex(16)}"
                response = RedirectResponse(target, 303)
                response.set_cookie(_COOKIE, f"{payload}.{self._sign(payload)}", max_age=_TTL,
                                    path="/", secure=secure, httponly=True, samesite="lax")
                return await response(scope, receive, private)
            # Never forward site credentials to application handlers. Preserve Bearer auth.
            headers = MutableHeaders(raw=list(scope["headers"]))
            del headers["x-tripwright-site-passcode"]
            if headers.get("authorization", "").lower().startswith("basic "):
                del headers["authorization"]
            return await self.app(dict(scope, headers=headers.raw), receive, private)

        if len(failures) >= _LIMIT:
            retry = math.ceil(failures[0] + _WINDOW - now)
            response = JSONResponse({"error": "rate_limited"}, 429, headers={"Retry-After": str(retry)})
        elif (method not in ("GET", "HEAD") or "application/json" in request.headers.get("accept", "").lower()
              or path.startswith(("/api/", "/mcp", "/oauth/", "/admin/"))):
            response = JSONResponse({"error": "site_passcode_required"}, 401)
        else:
            response = _form(path, 401)
        await response(scope, receive, private)
