"""Call a vendor whose secret is part of the address, as Telegram and WeChat require, without the secret leaking."""
from __future__ import annotations

import json
import urllib.error
import urllib.request
from typing import Any


class VendorUnavailable(RuntimeError):
    pass


def call(address: str, body: dict[str, Any] | None = None) -> dict[str, Any]:
    """POST ``body`` as JSON, or GET without one, and return the JSON answer, a refusal included.

    Uses urllib because httpx writes every address to the log. Neither the error nor its cause names the address.
    """
    request = urllib.request.Request(address, data=None if body is None else json.dumps(body).encode(),
                                     headers={"Content-Type": "application/json", "User-Agent": "tripwright"})
    try:
        try:
            with urllib.request.urlopen(request, timeout=10) as response:
                raw = response.read(65536)
        except urllib.error.HTTPError as refusal:
            raw = refusal.read(65536)
        answer = json.loads(raw)
    except (OSError, ValueError) as exc:
        raise VendorUnavailable(type(exc).__name__) from None
    if not isinstance(answer, dict):
        raise VendorUnavailable("unexpected answer")
    return answer
