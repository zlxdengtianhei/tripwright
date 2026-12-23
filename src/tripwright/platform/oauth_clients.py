"""Which AI app is asking, and where may it receive the answer.

An app is known either by registration (RFC 7591) or by an https:// client_id that points at its own description
(https://datatracker.ietf.org/doc/html/draft-ietf-oauth-client-id-metadata-document-00).
"""
from __future__ import annotations

import json
import re
import threading
import time
from collections import OrderedDict
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from typing import Any
from urllib.parse import urlsplit

import httpx

from tripwright.platform.auth import AuthError, UnifiedAuthService, clean_client_name, validate_redirect_uri
from tripwright.providers.public_fetch import NO_ANSWER, Pinned, pin_public_address

_MAX_DOCUMENT_BYTES = 5 * 1024
_FETCH_DEADLINE_S = 8.0
_CACHE_MIN_S, _CACHE_DEFAULT_S, _CACHE_MAX_S = 300, 3600, 86400
_CACHE_ENTRIES = 256
# RFC 8252 section 7.3: a native app picks its loopback port at run time. Claude Code registers both spellings.
_LOOPBACK_URI = re.compile(r"http://(127\.0\.0\.1|\[::1\]|localhost)(?::\d{1,5})?(/.*)?", re.ASCII)


@dataclass(frozen=True)
class AppClient:
    display_name: str  # what to show when asking for permission
    redirect_uris: tuple[str, ...]
    own_name: str  # what it calls itself


def redirect_uri_allowed(requested: str, registered: Sequence[str]) -> bool:
    """Exact match, except that the port of a loopback address is ignored."""
    if requested in registered:
        return True
    wanted = _LOOPBACK_URI.fullmatch(requested)
    if wanted is None:
        return False
    return any(match and match.groups() == wanted.groups() for match in map(_LOOPBACK_URI.fullmatch, registered))


def fetch_client_document(url: str) -> tuple[Any, str]:
    """Return (JSON document, Cache-Control header). Raises ValueError on anything but a small public JSON answer."""
    deadline = time.monotonic() + _FETCH_DEADLINE_S
    for address in pin_public_address(httpx.URL(url)):
        try:
            return _read_document(address, deadline)
        except NO_ANSWER:
            if time.monotonic() > deadline:
                break
        except httpx.HTTPError:
            break
    raise ValueError("Client document is unavailable")


def _read_document(address: Pinned, deadline: float) -> tuple[Any, str]:
    headers = address.headers | {"Accept": "application/json", "Accept-Encoding": "identity"}
    body = bytearray()
    with (
        httpx.Client(timeout=4, trust_env=False, follow_redirects=False) as client,
        client.stream("GET", address.url, headers=headers, extensions=address.extensions) as response,
    ):
        if response.status_code != 200:
            raise ValueError("Client document is unavailable")
        for chunk in response.iter_raw():
            body += chunk
            if len(body) > _MAX_DOCUMENT_BYTES or time.monotonic() > deadline:
                raise ValueError("Client document is too large or too slow")
        return json.loads(body), response.headers.get("cache-control", "")


def _is_document_url(client_id: str) -> bool:
    try:
        parts = urlsplit(client_id)
        parts.port
    except ValueError:
        return False
    return (
        parts.scheme == "https"
        and bool(parts.hostname)
        and "@" not in parts.netloc
        and parts.path not in ("", "/")
        and not parts.fragment
        and not {".", ".."} & set(parts.path.split("/"))
        and re.fullmatch(r"[!-\[\]-~]+", client_id) is not None
    )


def _accepts_public_exchange(document: dict[str, Any]) -> bool:
    # ChatGPT lists every method it can use in the plural member and prefers a signed one in the singular member.
    offered = document.get("token_endpoint_auth_methods_supported")
    methods = offered if isinstance(offered, list) else [document.get("token_endpoint_auth_method", "none")]
    return "none" in methods


class ClientDirectory:
    def __init__(
        self,
        auth: UnifiedAuthService,
        *,
        fetch: Callable[[str], tuple[Any, str]] | None = None,
        clock: Callable[[], float] = time.time,
    ) -> None:
        self._auth = auth
        self._fetch = fetch or fetch_client_document
        self._clock = clock
        self._lock = threading.Lock()
        self._documents: OrderedDict[str, tuple[float, AppClient]] = OrderedDict()

    def resolve(self, client_id: str, redirect_uri: str) -> AppClient:
        """Return the app, or raise AuthError when it is unknown or does not own ``redirect_uri``. May block on a fetch."""
        registered = self._auth.get_registered_client(client_id)
        if registered is not None:
            client = AppClient(registered.client_name, registered.redirect_uris, registered.client_name)
        elif _is_document_url(client_id):
            client = self._from_document(client_id)
        else:
            raise AuthError("Unknown client_id", code="invalid_client", status_code=400)
        validate_redirect_uri(redirect_uri)
        if not redirect_uri_allowed(redirect_uri, client.redirect_uris):
            raise AuthError("redirect_uri is not registered for this client", code="invalid_redirect_uri", status_code=400)
        return client

    def _from_document(self, client_id: str) -> AppClient:
        with self._lock:
            cached = self._documents.get(client_id)
        if cached is not None and self._clock() < cached[0]:
            return cached[1]
        try:
            document, cache_control = self._fetch(client_id)
        except ValueError as exc:
            raise AuthError(f"Cannot read client_id: {exc}", code="invalid_client", status_code=400) from None
        redirect_uris = document.get("redirect_uris") if isinstance(document, dict) else None
        if (
            not isinstance(redirect_uris, list)
            or not redirect_uris
            or not all(isinstance(uri, str) for uri in redirect_uris)
            or document.get("client_id") != client_id
            or not isinstance(document.get("client_name"), str)
            or not _accepts_public_exchange(document)
        ):
            raise AuthError("The client_id document is not valid", code="invalid_client", status_code=400)
        # The document names itself, so show the host that served it: only that part is proven.
        client = AppClient(urlsplit(client_id).hostname or "", tuple(redirect_uris), clean_client_name(document["client_name"]))
        max_age = re.search(r"max-age=(\d{1,9})", cache_control)
        lifetime = min(max(int(max_age[1]) if max_age else _CACHE_DEFAULT_S, _CACHE_MIN_S), _CACHE_MAX_S)
        with self._lock:
            self._documents[client_id] = (self._clock() + lifetime, client)
            while len(self._documents) > _CACHE_ENTRIES:
                self._documents.popitem(last=False)
        return client
