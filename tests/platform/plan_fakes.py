"""A Gemini that plans trips by a simple rule, and a map that knows the places it is told."""
from __future__ import annotations

import asyncio
import json

import httpx
import pytest
from guide_fakes import Gemini, install

from tripwright.platform.planner import asking, places, worker
from tripwright.providers.base import Place, ProviderUnavailable
from tripwright.query import synthetic

QUESTIONS = {asking.ORGANISE: "requests", asking.PLAN: "plan", asking.CHECK: "check"}


def stop(start: str, end: str, place: str = "", *, kind: str = "visit", city: str = "Example Bay", text: str = "", sources=(), requests=()) -> dict:
    return {"start": start, "end": end, "kind": kind, "place": place, "city": city, "text": text or f"See {place}", "why": "It was asked for",
            "sources": list(sources), "requests": list(requests)}


class PlanningGemini(Gemini):
    """It also reads guides, as ``Gemini`` does. ``asked`` names the questions about plans in order. ``plans`` are answers for
    the next questions for a plan, each a dict or a function of the message; after them it uses ``plan_of``."""

    def __init__(self) -> None:
        super().__init__()
        self.asked: list[str] = []
        self.seen: list[dict] = []
        self.needs = {"musts": [], "wishes": [], "people": [], "tickets": []}
        self.problems: list[str] = []
        self.plans: list = []
        self.lost = 0  # that many of the next answers never come
        self.busy: list[int] = []  # statuses for the next questions about plans
        self.holding = False  # every question about a plan waits
        self.hold_at: str | None = None  # or only this one
        self.held = 0
        self.tokens = (3_000, 1_500)

    async def __call__(self, request: httpx.Request) -> httpx.Response:
        asked = json.loads(request.content)
        question = QUESTIONS.get(asked["systemInstruction"]["parts"][0]["text"])
        if question is None:
            return await super().__call__(request)
        self.held += 1
        try:
            while self.holding or self.hold_at == question:
                await asyncio.sleep(0.01)
        finally:
            self.held -= 1
        body = json.loads(asked["contents"][0]["parts"][0]["text"])
        self.asked.append("fix" if "problems" in body and question == "plan" else question)
        self.seen.append(body)
        if self.busy and (status := self.busy.pop(0)):
            return httpx.Response(status, json={"error": {"message": "Resource exhausted"}})
        if self.lost:
            self.lost -= 1
            raise httpx.ReadTimeout("no answer")
        answer = {"requests": lambda: self.needs, "check": lambda: {"problems": self.problems}, "plan": lambda: self._plan(body)}[question]()
        into, out = self.tokens
        return httpx.Response(200, json={
            "candidates": [{"content": {"parts": [{"text": answer if isinstance(answer, str) else json.dumps(answer, ensure_ascii=False)}]}, "finishReason": "STOP"}],
            "usageMetadata": {"promptTokenCount": into, "candidatesTokenCount": out}})

    def _plan(self, body: dict):
        plan = self.plans.pop(0) if self.plans else self.plan_of
        return plan(body) if callable(plan) else plan

    @staticmethod
    def plan_of(body: dict) -> dict:
        """Two stops a day: the next thing from the guides or a walk, and a lunch somewhere new."""
        finds = [find for find in body["uploads"] if find["kind"] == "sight"]
        days = []
        for number, day in enumerate(body["trip"]["days"], 1):
            find = finds[number - 1] if number <= len(finds) else None
            days.append({"date": day["date"], "title": f"Day {number}", "stops": [
                stop("10:00", "12:00", find["name"] if find else f"Pier {number}", sources=[find["id"]] if find else [],
                     requests=[one["id"] for one in body["requests"][:1]]),
                stop("12:30", "13:30", f"Kitchen {number}", kind="meal")]})
        return {"days": days, "unchecked": ["Pier 1: opening hours"]}


class Map:
    """OpenStreetMap as far as the site uses it. ``known`` places are where they say, all others near the middle of the bay;
    ``nowhere`` it does not know."""

    def __init__(self) -> None:
        self.known: dict[str, tuple[float, float]] = {"Example Bay": (50.0, 10.0)}
        self.nowhere: set[str] = set()
        self.asked: list[str] = []
        self.down = False

    async def search(self, text: str, *, limit: int = 5):
        self.asked.append(text)
        if self.down:
            raise ProviderUnavailable("nominatim", "HTTP 503")
        name = text.split(",")[0].casefold()
        if name in {one.casefold() for one in self.nowhere}:
            return synthetic([])
        lat, lon = next((at for one, at in self.known.items() if one.casefold() == name), (50.001, 10.001))
        return synthetic([Place(text, lat, lon)])


@pytest.fixture
def planning(monkeypatch):
    fake = install(monkeypatch, PlanningGemini())
    for name, seconds in {"LOOK_EVERY_S": 0.02, "PAUSE_S": 0.02}.items():
        monkeypatch.setattr(worker, name, seconds)
    for name, seconds in {"LOOK_EVERY_S": 0.02, "PAUSE_S": 0.05, "LONGEST_PAUSE_S": 0.1, "APART_S": 0.0}.items():
        monkeypatch.setattr(places, name, seconds)
    return fake


@pytest.fixture
def chart(monkeypatch):
    fake = Map()
    monkeypatch.setattr("tripwright.query.DemoGeocode", lambda: fake)
    return fake
