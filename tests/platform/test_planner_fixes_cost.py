"""A normal seven-day trip with many Chinese guides fits its money and time caps."""
from __future__ import annotations

import json

import httpx
from guide_fakes import install
from plan_fakes import PlanningGemini, chart, planning  # noqa: F401
from test_guides import settled
from test_planner import Traveler, ended, left, press, rows, boot  # noqa: F401


class BudgetGemini(PlanningGemini):
    """Every model call reports 12,000 input and 9,000 output tokens, plan questions included."""

    def __init__(self) -> None:
        super().__init__()
        self.tokens = (12_000, 9_000)
        self.calls = 0

    async def __call__(self, request):
        self.calls += 1
        asked = json.loads(request.content)
        from plan_fakes import QUESTIONS

        if QUESTIONS.get(asked["systemInstruction"]["parts"][0]["text"]) is not None:
            return await super().__call__(request)
        material = json.loads(asked["contents"][0]["parts"][0]["text"])["material"]
        lines = material.split("\n")
        finds = []
        for number, line in enumerate(lines):
            if line.startswith("* "):
                name, city, kind = line[2:].split(" / ")
                quote = line + ("\n" + lines[number + 1] if number + 1 < len(lines) else "")
                finds.append({"name": name, "city": city, "kind": kind, "quote": quote})
        answer = json.dumps({"finds": finds}, ensure_ascii=False)
        return httpx.Response(200, json={
            "candidates": [{"content": {"parts": [{"text": answer}]}, "finishReason": "STOP"}],
            "usageMetadata": {"promptTokenCount": 12_000, "candidatesTokenCount": 9_000}})


def test_a_normal_seven_day_trip_with_fifty_five_chinese_guides_fits_its_caps(boot, planning, chart, monkeypatch, tmp_path):  # noqa: F811
    monkeypatch.setenv("TRIPWRIGHT_MODEL_DAILY_USD", "2")
    monkeypatch.setenv("TRIPWRIGHT_MODEL_DAILY_USD_ACCOUNT", "1")
    fake = install(monkeypatch, BudgetGemini())
    description = "这是一段介绍本地景点的中文攻略文字，说明开放时间、怎么去、大约需要多久以及附近有什么可以休息的地方，字数接近一百二十字。" * 2
    entries = [f"* 老磨坊{number} / Example Bay / sight\n{description[:118]}" for number in range(1, 56)]
    with boot() as client:
        who = Traveler(client, "nora")
        who.make("sea", start="2030-05-01", end="2030-05-07", requirements=["Something by the water"])
        for start in range(0, 55, 19):
            text = "\n".join(entries[start:start + 19])
            assert who.browser.post("/api/v1/trips/sea/guides/text", json={"text": text}).status_code == 201
        settled(who)
        press(who)
        result = ended(who)
        assert result["state"] == "done", (result, fake.asked)
        assert fake.calls == 6 and fake.asked == ["requests", "plan", "check"] and result["left"] == 0
        assert left(who)["plans_left"] == 0
        usd = rows(tmp_path / "site", "spend.sqlite", "SELECT coalesce(sum(amount), 0) FROM receipts WHERE run <> ''")[0][0]
        assert 0 < usd < 0.40
