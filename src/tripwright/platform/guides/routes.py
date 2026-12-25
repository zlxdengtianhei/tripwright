"""The addresses of the guides: files arrive over tus, the rest is JSON.

tus 1.0 (https://tus.io/protocols/resumable-upload) is the open protocol for uploads that go on where they broke off. Here
are its core, creation and termination; the page uses tus-js-client. How much has arrived is the size of the file on the
disk and is written down nowhere else, so what the browser is told is always what is there.
"""
from __future__ import annotations

import asyncio
import binascii
import re
from base64 import b64decode
from collections.abc import Awaitable, Callable
from functools import wraps
from typing import Any

from starlette.concurrency import run_in_threadpool
from starlette.requests import ClientDisconnect, Request
from starlette.responses import FileResponse, JSONResponse, Response
from starlette.routing import Route

from tripwright.platform import pages
from tripwright.platform.guides.library import Guides, refused
from tripwright.platform.guides.store import File
from tripwright.platform.locale import negotiate
from tripwright.platform.oauth_login import private_headers
from tripwright.platform.trip_workspace import WorkspaceError
from tripwright.storage import Erased

UPLOADS = "/api/v1/uploads/"
TUS = "1.0.0"
WRITE = 1024 * 1024  # bytes collected before they are written
SILENT_S = 60  # a connection that sends nothing for this long is dead, and must not keep the browser from going on

Answer = Callable[[Request], Awaitable[Response]]


def build_guide_routes(guides: Guides, *, limited: Callable[..., Answer], require_user: Callable[..., Any]) -> list[Route]:
    store = guides.store
    arriving: set[str] = set()  # uploads a request is writing to

    def for_owner(scope: str, *, tus: bool = False):
        """Find who asks, hand over, and say a refusal in the reader's language."""

        def wrap(action: Callable[[Request, str], Awaitable[Response]]) -> Answer:
            @wraps(action)
            async def handler(request: Request) -> Response:
                extra = {"Tus-Resumable": TUS} if tus else {}
                if tus and request.headers.get("tus-resumable") != TUS:
                    return Response(status_code=412, headers={**private_headers(), "Tus-Version": TUS})
                claims, refusal = require_user(request, required_scopes=(scope,))
                if refusal is not None:
                    refusal.headers.update(extra)
                    return refusal
                try:
                    answer = await action(request, claims.user_id)
                except (WorkspaceError, Erased, FileNotFoundError) as error:  # the last two: deleted while this was running
                    code, status = (error.code, error.status_code) if isinstance(error, WorkspaceError) else ("not_found", 404)
                    answer = JSONResponse({"error": code, "detail": pages.guide_error(negotiate(request), code) or str(error)}, status)
                for name, value in {**private_headers(), **extra}.items():
                    answer.headers.setdefault(name, value)
                return answer
            return handler
        return wrap

    # --- uploads ------------------------------------------------------------------------------------------------------------

    async def upload_options(_request: Request) -> Response:
        return Response(status_code=204, headers={"Tus-Resumable": TUS, "Tus-Version": TUS, "Tus-Extension": "creation,termination",
                                                  "Tus-Max-Size": str(guides.limits.file)})

    @for_owner("trip:write", tus=True)
    async def upload_create(request: Request, user_id: str) -> Response:
        size = _number(request, "upload-length")
        told = _metadata(request.headers.get("upload-metadata", ""))
        name = re.split(r"[/\\]", told.get("filename") or told.get("name") or "")[-1]
        file = await run_in_threadpool(guides.announce, user_id, request.path_params["trip_id"], name, size)
        return Response(status_code=201, headers={"Location": UPLOADS + file.id})

    @for_owner("trip:write", tus=True)
    async def upload_state(request: Request, user_id: str) -> Response:
        file = await run_in_threadpool(guides.file, user_id, request.path_params["file_id"])
        return Response(headers={"Upload-Offset": str(store.arrived(file)), "Upload-Length": str(file.size), "Cache-Control": "no-store"})

    @for_owner("trip:write", tus=True)
    async def upload_append(request: Request, user_id: str) -> Response:
        if request.headers.get("content-type") != "application/offset+octet-stream":
            return Response(status_code=415)
        file = await run_in_threadpool(guides.file, user_id, request.path_params["file_id"])
        if file.id in arriving:
            return Response(status_code=423)  # the browser asks again in a moment
        arriving.add(file.id)
        try:
            offset = store.arrived(file)
            if _number(request, "upload-offset") != offset:
                return Response(status_code=409, headers={"Upload-Offset": str(offset)})
            if file.state == "arriving":
                offset = await _append(request, file, offset)
                await run_in_threadpool(guides.complete if offset == file.size else store.change_file, file)
            return Response(status_code=204, headers={"Upload-Offset": str(offset)})
        finally:
            arriving.discard(file.id)

    async def _append(request: Request, file: File, offset: int) -> int:
        """What has come is written even when the connection breaks: that much less has to be sent again."""
        parts, chunks, gathered = request.stream(), [], 0
        with store.original(file).open("ab") as out:
            try:
                while True:
                    async with asyncio.timeout(SILENT_S):
                        part = await anext(parts, b"")
                    if offset + gathered + len(part) > file.size:
                        raise refused("file_too_large")
                    chunks.append(part)
                    gathered += len(part)
                    if gathered >= WRITE:
                        await run_in_threadpool(out.write, b"".join(chunks))
                        offset, gathered = offset + gathered, 0
                        chunks.clear()
                    if not part:
                        break
            except (ClientDisconnect, TimeoutError):
                pass
            if chunks:
                await run_in_threadpool(out.write, b"".join(chunks))
        return offset + gathered

    @for_owner("trip:write", tus=True)
    async def upload_delete(request: Request, user_id: str) -> Response:
        await run_in_threadpool(guides.delete_file, user_id, request.path_params["file_id"])
        return Response(status_code=204)

    # --- the page of the guides ------------------------------------------------------------------------------------------------

    @for_owner("trip:read")
    async def guide_list(request: Request, user_id: str) -> Response:
        view = request.query_params.get("view", "")
        return JSONResponse(await run_in_threadpool(guides.overview, user_id, request.path_params["trip_id"], view=view))

    @for_owner("trip:write")
    async def guide_text(request: Request, user_id: str) -> Response:
        said, trip_id = await _json(request), request.path_params["trip_id"]
        link, text = said.get("url"), said.get("text")
        if isinstance(link, str) and link.strip():
            file = await run_in_threadpool(guides.add_link, user_id, trip_id, link)
        elif isinstance(text, str) and text.strip():
            file = await run_in_threadpool(guides.add_text, user_id, trip_id, text)
        else:
            raise refused("empty")
        return JSONResponse({"file": file.id}, 201)

    @for_owner("trip:read")
    async def guide_picture(request: Request, user_id: str) -> Response:
        path = store.picture(await run_in_threadpool(guides.page, user_id, request.path_params["page_id"]))
        if not path.is_file():
            raise refused("not_found", 404)
        return FileResponse(path, media_type="image/jpeg", headers={"Cache-Control": "private, max-age=600"})  # no cache in between may keep it

    @for_owner("trip:write")
    async def guide_retry(request: Request, user_id: str) -> Response:
        return JSONResponse({"page": await run_in_threadpool(guides.retry, user_id, request.path_params["page_id"])})

    @for_owner("trip:write")
    async def guide_edit(request: Request, user_id: str) -> Response:
        text = (await _json(request)).get("text")
        if not isinstance(text, str):
            raise refused("empty")
        return JSONResponse({"page": await run_in_threadpool(guides.edit, user_id, request.path_params["page_id"], text)})

    @for_owner("trip:write")
    async def guide_page_delete(request: Request, user_id: str) -> Response:
        await run_in_threadpool(guides.delete_page, user_id, request.path_params["page_id"])
        return Response(status_code=204)

    @for_owner("trip:write")
    async def guide_file_delete(request: Request, user_id: str) -> Response:
        await run_in_threadpool(guides.delete_file, user_id, request.path_params["file_id"])
        return Response(status_code=204)

    trip, page = "/api/v1/trips/{trip_id:str}", "/api/v1/guides/pages/{page_id:str}"
    # A trip takes 300 files, and 500 MB are 63 requests: someone on a fast line sends all of it within minutes.
    return [
        Route(trip + "/uploads", upload_options, methods=["OPTIONS"]),
        Route(trip + "/uploads", limited(upload_create, 300), methods=["POST"]),
        Route(UPLOADS + "{file_id:str}", limited(upload_state, 300), methods=["HEAD"]),
        Route(UPLOADS + "{file_id:str}", limited(upload_append, 600), methods=["PATCH"]),
        Route(UPLOADS + "{file_id:str}", limited(upload_delete), methods=["DELETE"]),
        Route(UPLOADS + "{file_id:str}", upload_options, methods=["OPTIONS"]),
        Route(trip + "/guides", limited(guide_list, 120), methods=["GET"]),
        Route(trip + "/guides/text", limited(guide_text), methods=["POST"]),
        Route(page + "/image", limited(guide_picture, 900), methods=["GET"]),
        Route(page + "/retry", limited(guide_retry, 300), methods=["POST"]),
        Route(page, limited(guide_edit), methods=["PATCH"]),
        Route(page, limited(guide_page_delete, 300), methods=["DELETE"]),
        Route("/api/v1/guides/files/{file_id:str}", limited(guide_file_delete, 300), methods=["DELETE"]),
    ]


def _number(request: Request, header: str) -> int:
    value = request.headers.get(header, "")
    if not value.isascii() or not value.isdigit() or len(value) > 15:
        raise WorkspaceError(f"{header} must be a whole number", code="invalid_request", status_code=400)
    return int(value)


def _metadata(header: str) -> dict[str, str]:
    """tus: ``key base64,key base64``."""
    told = {}
    for pair in header.split(","):
        key, _, value = pair.strip().partition(" ")
        try:
            told[key] = b64decode(value, validate=True).decode()
        except (binascii.Error, UnicodeDecodeError):
            raise WorkspaceError("Upload-Metadata must be base64", code="invalid_request", status_code=400) from None
    return told


async def _json(request: Request) -> dict[str, Any]:
    try:
        said = await request.json()
    except (ValueError, RecursionError):
        said = None
    if not isinstance(said, dict):
        raise WorkspaceError("Send a JSON object", code="invalid_request", status_code=400)
    return said
