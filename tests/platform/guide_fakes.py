"""A Gemini that reads the pictures of ``guide_pictures``, and the site with a key for it."""
from __future__ import annotations

import asyncio
import io
import json
import threading
from base64 import b64decode

import httpx
import pytest
from guide_pictures import BAND, WIDTH, Colors, drawn
from PIL import Image

from tripwright.platform import model_router as routing
from tripwright.platform.guides import worker

REAL_CLIENT = httpx.AsyncClient


class Gemini:
    """aiplatform.googleapis.com as far as the site uses it. It names as finds the lines that begin with ``* ``, as
    ``* name / city / kind``. ``refuse`` holds statuses for the next requests, 0 for one that is answered; ``hold`` keeps
    requests waiting, from the start or after ``hold_after`` of them."""

    def __init__(self) -> None:
        self.colors = Colors()
        self.requests: list[dict] = []
        self.refuse: list[int] = []
        self.garbled: set[str] = set()  # a picture with this line gets an answer nobody can read
        self.extra: list[dict] = []  # finds it makes up
        self.hold = threading.Event()
        self.hold.set()
        self.hold_after = 0
        self.waiting = 0

    def draw(self, text: str, **options) -> bytes:
        return drawn(self.colors, text, **options)

    @property
    def pictures(self) -> int:
        return sum("inlineData" in part for request in self.requests for part in request["contents"][0]["parts"])

    async def __call__(self, request: httpx.Request) -> httpx.Response:
        asked = json.loads(request.content)
        if self.hold_after and len(self.requests) >= self.hold_after:
            self.hold_after = 0
            self.hold.clear()
        self.waiting += 1
        while not self.hold.is_set():
            await asyncio.sleep(0.01)
        self.waiting -= 1
        self.requests.append(asked)
        if self.refuse and (status := self.refuse.pop(0)):
            return httpx.Response(status, json={"error": {"message": "Resource exhausted"}})
        parts = asked["contents"][0]["parts"]
        text = self._read(b64decode(parts[0]["inlineData"]["data"])) if "inlineData" in parts[0] else json.loads(parts[0]["text"])["material"]
        finds = []
        for line in text.split("\n"):
            if line.startswith("* "):
                name, city, kind = line[2:].split(" / ")
                finds.append({"name": name, "city": city, "kind": kind, "quote": line})
        seen = {"sharpness": "too blurred" if text == "blurred" else "sharp", "text": text} if "inlineData" in parts[0] else {}
        answer = json.dumps({**seen, "finds": finds + self.extra}, ensure_ascii=False)
        if any(line in text for line in self.garbled):
            answer = answer[:20]
        return httpx.Response(200, json={
            "candidates": [{"content": {"parts": [{"text": answer}]}, "finishReason": "STOP"}],
            "usageMetadata": {"promptTokenCount": 1500, "candidatesTokenCount": 300}})

    def _read(self, jpeg: bytes) -> str:
        image = Image.open(io.BytesIO(jpeg)).convert("RGB")
        band = BAND * image.width / WIDTH
        rows = [self.colors.read(image.getpixel((image.width // 2, row))) for row in range(int(band / 8), image.height, max(1, int(band / 4)))]
        lines = [line for number, line in enumerate(rows) if number == 0 or line != rows[number - 1]]
        return "\n".join(lines).strip("\n")


def install(monkeypatch, fake: Gemini) -> Gemini:
    """The site with a key for Gemini. Other requests to a model go where they went before."""
    before = routing.httpx.AsyncClient

    async def answer(request: httpx.Request) -> httpx.Response:
        if request.url.host == "aiplatform.googleapis.com":
            return await fake(request)
        async with before() as other:
            return await other.request(request.method, request.url, content=request.content)

    monkeypatch.setenv("TRIPWRIGHT_VERTEX_API_KEY", "test-key-of-the-site")
    monkeypatch.setattr(routing.httpx, "AsyncClient", lambda **_: REAL_CLIENT(transport=httpx.MockTransport(answer)))
    for name, seconds in {"LOOK_EVERY_S": 0.02, "PAUSE_S": 0.05, "LONGEST_PAUSE_S": 0.2, "NO_MONEY_S": 0.2}.items():
        monkeypatch.setattr(worker, name, seconds)
    monkeypatch.setitem(routing.ModelRouter.__init__.__kwdefaults__, "circuit_breaker_seconds", 0.1)
    return fake


@pytest.fixture
def gemini(monkeypatch):
    return install(monkeypatch, Gemini())
