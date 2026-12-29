"""A traveler's trips on the hosted site stay apart, stay complete, and keep what was said on earlier ones.

Everything goes in through HTTP, as a browser and an AI app would. People, trips and places are made up.
"""
from __future__ import annotations

import asyncio
import itertools
import json
import re
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from html import unescape
from urllib.parse import unquote

import pytest
from oauth_fakes import Browser, FakeVendor, free_port, serve
from starlette.testclient import TestClient
from test_oauth_server import configure, connect_ai_app

from tripwright.platform.pages import trips as trip_pages
from tripwright.platform.cloud_server import build_staging_app_from_env
from tripwright.platform.typed_requests import strength
from tripwright.platform.usage import AI_APP, UsageLog
from tripwright.providers.base import Place, Sourced

ORIGIN = "http://127.0.0.1:18791"


@pytest.fixture
def boot(tmp_path, monkeypatch):
    """Start the site on the same data directory, as often as a test likes."""
    shell = tmp_path / "shell"
    shell.mkdir()
    (shell / "index.html").write_text("<title>Interactive view</title>")
    for name in ("WORKSPACE_TRIP_DIR", "SITE_PASSCODE_FILE", "SITE_PASSCODE", "DATABASE_URL"):
        monkeypatch.delenv(f"TRIPWRIGHT_{name}", raising=False)
    for name, value in {"HOST": "127.0.0.1", "PUBLIC_ORIGIN": ORIGIN, "DATA_DIR": str(tmp_path / "site"), "UNIFIED_WORKSPACE": "1",
                        "ENABLE_LOCAL_TEST_AUTH": "1", "WEB_SHELL_DIST": str(shell)}.items():
        monkeypatch.setenv(f"TRIPWRIGHT_{name}", value)
    return lambda: TestClient(build_staging_app_from_env(), base_url=ORIGIN)


@pytest.fixture
def site(boot):
    with boot() as client:
        yield client


class Traveler:
    """One account: its browser, and its AI app."""

    def __init__(self, site: TestClient, name: str) -> None:
        self.browser = TestClient(site.app, base_url=ORIGIN, headers={"Origin": ORIGIN})
        started = self.browser.post("/auth/oauth/dev_local/start", data={"account_id": name, "display_name": name.title(), "next": "/"},
                                    follow_redirects=False)
        self.browser.get(started.headers["location"], follow_redirects=False)
        self.user_id = self.browser.get("/api/v1/auth/me").json()["user"]["user_id"]
        self.token = site.app.state.cloud_auth.issue_access_token(self.user_id, provider="dev_local", scopes=("trip:read", "trip:write"))
        self.numbers = itertools.count(1)

    def rpc(self, method: str, params: dict, *, session: str | None = None, address: str = "/mcp"):
        headers = {"Authorization": f"Bearer {self.token}", "Accept": "application/json, text/event-stream"}
        if session:
            headers["Mcp-Session-Id"] = session
        return self.browser.post(address, headers=headers, json={"jsonrpc": "2.0", "id": next(self.numbers), "method": method, "params": params})

    def ask(self, tool: str, arguments: dict | None = None, *, chat: str | None = None, **where) -> dict:
        """A tool call's whole result. ``chat`` is the conversation as ChatGPT names it."""
        params = {"name": tool, "arguments": arguments or {}, **({"_meta": {"openai/session": chat}} if chat else {})}
        response = self.rpc("tools/call", params, **where)
        assert response.status_code == 200, response.text
        return response.json()["result"]

    def call(self, tool: str, arguments: dict | None = None, **where) -> dict:
        result = self.ask(tool, arguments, **where)
        assert not result.get("isError"), result
        return result["structuredContent"]

    def refused(self, tool: str, arguments: dict, **where) -> str:
        result = self.ask(tool, arguments, **where)
        assert result.get("isError"), result
        return result["content"][0]["text"]

    def make(self, trip_id: str, **fields) -> dict:
        made = self.browser.post("/api/v1/trips", json={"title": trip_id.title(), "trip_id": trip_id, "start": "2030-05-01",
                                                        "end": "2030-05-02", "areas": ["Example Bay"], **fields})
        assert made.status_code == 201, made.text
        return made.json()

    def trips(self) -> dict[str, dict]:
        return {trip["trip_id"]: trip for trip in self.browser.get("/api/v1/trips").json()["trips"]}

    def requests_of(self, trip_id: str) -> dict[str, dict]:
        return {item["text"]: item for item in self.browser.get(f"/api/v1/trips/{trip_id}").json()["items"]}

    def save(self, turn: dict, plan: dict, **where) -> dict:
        draft = self.call("propose", {"ctx_id": turn["ctx_id"], "base_version": turn["base_version"], "plan": plan}, **where)
        return self.call("commit", {"draft_id": draft["draft_id"], "accept_unverified": True}, **where)

    def join(self, owner: Traveler):
        """This account becomes part of ``owner``'s: the owner shows a code, this one enters it, the owner agrees."""
        auth = self.browser.app.state.cloud_auth
        code = auth.issue_link_code(owner.user_id).code
        auth.claim_link_code(code, user_id=self.user_id, provider="dev_local")
        return owner.browser.post("/auth/link", data={"code": code, "act": "confirm"}, follow_redirects=False)


def plan_of(trip_id: str, title: str, *, day: str = "2030-06-01", text: str = "Walk along the beach") -> dict:
    block = {"id": "b1", "start": "10:00", "end": "11:00", "kind": "visit", "text": text}
    return {
        "id": trip_id, "title": title, "start": day, "end": day, "timezone": "Europe/Vienna", "areas": ["Example Bay"],
        "people": [{"id": "p1", "name": "Nora"}], "default_pace": "relaxed", "budgets": {}, "places": [], "bookings": [],
        "days": [{"date": day, "title": "Arrive", "area": "Example Bay", "notes": None, "anchors": [],
                  "plans": [{"id": "P1", "name": "Main", "note": None, "tracks": [{"subject": ["p1"], "blocks": [block]}]}]}],
    }


def current(nora: Traveler, **where) -> str:
    return nora.call("state", {}, **where)["plan"]["id"]


# --- a conversation stays on its trip --------------------------------------------------------------------------------


@pytest.mark.parametrize("chat", [None, "chat-1"])
def test_looking_at_another_trip_in_the_browser_does_not_move_the_conversation(site, chat):
    nora = Traveler(site, "nora")
    nora.make("lake"), nora.make("city")
    before = current(nora, chat=chat)
    other = {"lake": "city", "city": "lake"}[before]
    for page in (f"/trips/{other}", f"/app/?trip={other}", f"/api/v1/canvases?trip={other}"):
        assert nora.browser.get(page).status_code == 200
        assert current(nora, chat=chat) == before, page
    morning = {"text": "The first morning stays free"}
    if chat is None:  # an app that names no conversation says which trip it means
        assert "Nothing was recorded" in nora.refused("turn", morning)
        morning["trip"] = before
    assert nora.call("turn", morning, chat=chat)["current_summary"]["trip"] == before


def test_two_chats_of_an_app_that_names_no_chat_do_not_write_in_each_others_trip(site):
    """Claude on protocol 2026-07-28 sends no session ID: a message that names no trip could be about either."""
    nora = Traveler(site, "nora")
    nora.make("lake"), nora.make("city")
    before = {name: set(nora.requests_of(name)) for name in ("lake", "city")}
    said = {"text": "No museums on this trip please", "record": {"items": [lasting("No museums on this trip please", long_term=False)]}}
    nora.call("turn", {"text": "Plan the lake", "trip": "lake"})
    nora.call("turn", {"text": "Plan the city", "trip": "city"})
    refusal = nora.refused("turn", said)  # the first chat goes on, without naming its trip
    assert "Nothing was recorded" in refusal and "lake (Lake)" in refusal and "city (City)" in refusal
    assert {name: set(nora.requests_of(name)) for name in ("lake", "city")} == before
    turn = nora.call("turn", {**said, "trip": "lake"})
    assert turn["current_summary"]["trip"] == "lake"
    assert said["text"] in nora.requests_of("lake") and said["text"] not in nora.requests_of("city")


def test_an_account_with_one_trip_is_never_asked_which(site):
    nora = Traveler(site, "nora")
    nora.make("lake")
    assert nora.call("turn", {"text": "What is planned?"})["current_summary"]["trip"] == "lake"


def test_writing_on_the_website_does_not_move_a_conversation_either(site):
    nora = Traveler(site, "nora")
    nora.make("lake")
    assert nora.call("turn", {"text": "What is planned?"}, chat="chat-1")["current_summary"]["trip"] == "lake"
    nora.make("city")
    nora.browser.post("/api/v1/trips/city/ai-edit", json={"add_requirement": "Dinner at seven"})
    assert current(nora, chat="chat-1") == "lake"


def test_two_conversations_in_one_app_stay_on_their_own_trips(site):
    nora = Traveler(site, "nora")
    nora.make("lake"), nora.make("city")
    opened = [nora.rpc("initialize", {"protocolVersion": "2025-06-18", "capabilities": {}, "clientInfo": {"name": "t", "version": "1"}})
              for _ in range(2)]
    sessions = [response.headers["mcp-session-id"] for response in opened]
    assert sessions[0] != sessions[1]
    for ways in ([{"chat": "one"}, {"chat": "two"}], [{"session": session} for session in sessions]):
        nora.call("turn", {"text": "Plan the lake", "trip": "lake"}, **ways[0])
        nora.call("turn", {"text": "Plan the city", "trip": "city"}, **ways[1])
        assert [current(nora, **way) for way in ways] == ["lake", "city"]
        assert nora.call("turn", {"text": "Quiet evenings"}, **ways[0])["current_summary"]["trip"] == "lake"


def test_a_draft_is_saved_in_the_trip_it_was_made_for_even_after_the_app_moved_on(site):
    nora = Traveler(site, "nora")
    nora.make("lake"), nora.make("city")
    turn = nora.call("turn", {"text": "Add a swim", "trip": "lake"})
    nora.call("turn", {"text": "Now the city", "trip": "city"})
    day = nora.call("state", {"view": "day", "date": "2030-05-01"})["json"] | {"title": "Swim day"}
    draft = nora.call("propose", {"ctx_id": turn["ctx_id"], "base_version": turn["base_version"], "days": [day]})
    nora.call("turn", {"text": "Back to the city", "trip": "city"})
    nora.call("commit", {"draft_id": draft["draft_id"], "accept_unverified": True})
    assert {name: trip["version"] for name, trip in nora.trips().items()} == {"lake": 2, "city": 1}


def test_an_address_that_names_a_trip_opens_only_that_one(site):
    nora = Traveler(site, "nora")
    nora.make("lake"), nora.make("city")
    pinned = {"address": "/mcp?trip=lake"}
    assert current(nora, **pinned) == "lake"
    assert "only opens trip 'lake'" in nora.refused("turn", {"text": "The city", "trip": "city"}, **pinned)
    assert nora.rpc("tools/list", {}, address="/mcp?trip=nowhere").status_code == 404


# --- listing, switching and starting trips by talking ----------------------------------------------------------------


def test_trips_can_be_listed_switched_and_opened_in_the_conversation(site):
    nora = Traveler(site, "nora")
    nora.make("lake"), nora.make("city")
    listed = nora.call("state", {"view": "trips"})
    assert [trip["id"] for trip in listed["trips"]] == ["city", "lake"]
    assert {key: listed["trips"][1][key] for key in ("title", "start", "end")} == {"title": "Lake", "start": "2030-05-01", "end": "2030-05-02"}
    switched = nora.call("turn", {"text": "Let us look at the lake", "trip": "lake"})
    assert [trip["id"] for trip in switched["trips"] if trip["current"]] == ["lake"] and 'trip="lake"' in switched["this_trip"]
    assert current(nora) == "lake"

    turn = nora.call("turn", {"text": "And in June we go to the island", "new_trip": "island"})
    assert turn["base_version"] == 0 and turn["current_summary"]["trip"] == "island"
    assert "no saved plan yet" in nora.call("state")["next_step"]
    assert "No plan is saved yet" in nora.browser.get("/trips/island", headers={"Accept-Language": "en"}).text
    assert "plan.id must be the current trip 'island'" in nora.refused("propose", {"ctx_id": turn["ctx_id"], "plan": plan_of("other", "Other")})
    nora.save(turn, plan_of("island", "Island week"))
    assert nora.trips()["island"]["title"] == "Island week"


def test_the_first_sentence_of_a_new_account_starts_a_trip_named_by_its_plan(site):
    nora = Traveler(site, "nora")
    turn = nora.call("turn", {"text": "We go to the sea in June"})
    assert nora.trips() == {}  # listed once there is something to show
    assert "cannot be used" in nora.refused("propose", {"ctx_id": turn["ctx_id"], "plan": plan_of("am Meer", "Sea")})
    nora.save(turn, plan_of("sea-2030", "By the sea"))
    assert {name: trip["title"] for name, trip in nora.trips().items()} == {"sea-2030": "By the sea"}
    again = nora.call("turn", {"text": "What did I say?", "trip": "sea-2030"})
    assert again["base_version"] == 1 and [trip["id"] for trip in nora.call("state", {"view": "trips"})["trips"]] == ["sea-2030"]
    another = nora.call("turn", {"text": "And one more", "new_trip": "first-trip"})
    assert another["base_version"] == 0 and nora.trips()["sea-2030"]["version"] == 1


def test_a_refused_first_message_leaves_no_empty_trip_behind(site):
    nora = Traveler(site, "nora")
    nora.make("lake")
    assert "cannot be used" in nora.refused("turn", {"text": "A new one", "new_trip": "京都"})
    nora.refused("turn", {"text": " ", "new_trip": "city"})
    assert list(nora.trips()) == ["lake"] and current(nora) == "lake"


# --- what was said for good comes along ------------------------------------------------------------------------------


def lasting(text: str, **fields) -> dict:
    return {"kind": "constraint", "key": "food", "quote": text, "text": text, "subject": ["*"], "strength": "must", "long_term": True,
            "source": {"event": "this", "basis": "user_explicit"}, **fields}


def test_a_lasting_preference_comes_along_and_waits_for_an_answer(site):
    nora = Traveler(site, "nora")
    text = "I am allergic to peanuts"
    first = nora.call("turn", {"text": text, "record": {"items": [lasting(text)]}})
    nora.save(first, plan_of("sea", "Sea"))
    nora.call("turn", {"text": "One museum is enough", "record": {"items": [
        lasting("One museum is enough", key="museum", long_term=False, strength="prefer")]}})

    second = nora.call("turn", {"text": "Next, the island", "new_trip": "island"})
    waiting = {entry["text"]: entry for entry in second["memory"]["pending"]}
    assert waiting[text]["from_trip"] == "sea" and "One museum is enough" not in waiting
    assert "p1" in {entry["id"] for entry in waiting.values()}  # and the people of that trip
    third = nora.call("turn", {"text": "Yes, still", "trip": "island", "record": {"carry": [{"id": waiting[text]["id"], "status": "confirmed",
        "source": {"event": "this", "basis": "user_explicit"}}]}})
    assert text not in {entry["text"] for entry in (third.get("memory") or {}).get("pending", [])}


def test_the_website_brings_it_along_too_and_asks_on_the_page(site):
    nora = Traveler(site, "nora")
    nora.browser.post("/trips/new", data={"title": "Sea", "start": "2030-05-01", "end": "2030-05-02", "requirements": "花生过敏\n最好住海边"})
    nora.browser.post("/trips/new", data={"title": "Island", "start": "2030-06-01", "end": "2030-06-02"})
    island = next(name for name, trip in nora.trips().items() if trip["title"] == "Island")
    assert {text: item["carried"] for text, item in nora.requests_of(island).items()} == {"花生过敏": "pending"}
    page = nora.browser.get(f"/trips/{island}", headers={"Accept-Language": "zh"}).text
    assert "这趟还算数吗" in page
    item = re.search(r'name="item" value="([^"]+)"', page)[1]
    foreign = nora.browser.post(f"/trips/{island}/carried", data={"item": item, "keep": "no"}, headers={"Origin": "https://evil.example"})
    assert foreign.status_code == 403
    nora.browser.post(f"/trips/{island}/carried", data={"item": item, "keep": "yes"})
    assert nora.requests_of(island)["花生过敏"]["carried"] == "confirmed"
    assert "这趟还算数吗" not in nora.browser.get(f"/trips/{island}", headers={"Accept-Language": "zh"}).text
    nora.browser.post(f"/trips/{island}/carried", data={"item": item, "keep": "no"})
    assert nora.requests_of(island) == {}


@pytest.mark.parametrize("text, how", [
    ("任何餐厅都不能有花生", "forbid"), ("晚饭必须有素食", "must"), ("最好不要早起", "prefer"), ("花生过敏", "must"), ("特别想看海", "prefer"),
    ("有空的话去看展", "optional"), ("不一定要去博物馆", "prefer"), ("Never leave before 9:30", "forbid"), ("Dinner needs vegetarian options", "must"),
    ("Ideally no night trains", "prefer"), ("A room with a view", "prefer"),
])
def test_a_typed_request_is_as_strong_as_its_words(text, how):
    assert strength(text) == how


def test_typed_requests_keep_their_strength_and_a_repeated_one_is_one_request(site):
    nora = Traveler(site, "nora")
    nora.make("lake")
    for _ in range(2):
        nora.browser.post("/api/v1/trips/lake/ai-edit", json={"add_requirement": "任何餐厅都不能有花生"})
    items = [item for item in nora.browser.get("/api/v1/trips/lake").json()["items"]]
    assert [(item["text"], item["strength"], item["kind"]) for item in items] == [("任何餐厅都不能有花生", "forbid", "constraint")]


@pytest.mark.parametrize("want", ["两个人不超过 500 欧元，记住这个预算", "Dinner under 40 euros each, remember this", "以后每次都要靠窗的座位"])
def test_a_typed_request_is_recorded_whole_and_once_wherever_it_is_typed(site, want):
    """The engine picks "remember this" out of a message by itself; the amount before it must not get lost."""
    nora = Traveler(site, "nora")
    nora.make("lake")
    nora.browser.post("/api/v1/trips/lake/ai-edit", json={"add_requirement": want})
    nora.browser.post("/api/v1/trips", json={"trip_id": "hills", "title": "Hills", "start": "2030-06-01", "end": "2030-06-02", "requirements": [want]})
    for trip in ("lake", "hills"):
        assert [item["text"] for item in nora.browser.get(f"/api/v1/trips/{trip}").json()["items"]] == [want], trip


# --- checks after the answer, on real data ---------------------------------------------------------------------------


def test_checks_queued_by_a_proposal_are_carried_out_while_the_site_runs(boot):
    with boot() as site:
        nora = Traveler(site, "nora")
        turn = nora.call("turn", {"text": "To the sea"})
        draft = nora.call("propose", {"ctx_id": turn["ctx_id"], "plan": plan_of("sea", "Sea")})
        job = draft["job_id"]
        deadline = time.monotonic() + 30
        while (answer := nora.call("result", {"job_id": job}))["status"] in ("queued", "running"):
            assert time.monotonic() < deadline, answer
            time.sleep(0.1)
        assert answer["status"] == "completed", answer
        worker = site.app.state.trip_workspace.service.jobs.thread
        assert worker.is_alive()
    assert not worker.is_alive()


def test_lookups_use_real_sources_unless_the_operator_asks_for_the_demo(boot, monkeypatch):
    monkeypatch.delenv("TRIPWRIGHT_PROVIDERS")
    with boot() as site:
        assert site.app.state.trip_workspace.service.query_router.mode == "live"


def test_people_who_only_talk_to_an_ai_app_are_counted_too(site, tmp_path):
    for name in ("nora", "omar"):
        Traveler(site, name).call("state", {"view": "trips"})
    today = datetime.now(timezone.utc).date().isoformat()
    assert UsageLog(tmp_path / "site" / "usage.sqlite").people(today, today, AI_APP) == 2


# --- one person, two sign-ins ----------------------------------------------------------------------------------------


def test_joining_two_accounts_keeps_every_trip_and_renames_the_second_of_a_pair(site):
    nora, omar = Traveler(site, "nora"), Traveler(site, "omar")
    nora.make("lake", title="Nora's lake"), omar.make("lake", title="Omar's lake"), omar.make("city", title="Omar's city")
    draft_turn = omar.call("turn", {"text": "Sail on the lake", "trip": "lake"}, chat="omar-1")
    held = omar.browser.post("/api/v1/copy-bridge/lake/import", json={"raw_text": "Bring a warm jacket"}).json()["import_id"]
    joined = omar.join(nora)
    assert joined.status_code == 303, joined.text
    assert {name: trip["title"] for name, trip in nora.trips().items()} == {
        "lake": "Nora's lake", "lake-2": "Omar's lake", "city": "Omar's city"}

    assert current(omar, chat="omar-1") == "lake-2"  # the conversation is still on its trip
    day = omar.call("state", {"view": "day", "date": "2030-05-01"}, chat="omar-1")["json"] | {"title": "Sailing"}
    draft = omar.call("propose", {"ctx_id": draft_turn["ctx_id"], "days": [day]}, chat="omar-1")
    omar.call("commit", {"draft_id": draft["draft_id"], "accept_unverified": True}, chat="omar-1")
    detail = nora.browser.get("/api/v1/trips/lake-2").json()
    assert detail["plan"]["days"][0]["title"] == "Sailing" and len([c for c in detail["canvases"] if "schedule" in c["slug"]]) == 1
    waiting = nora.browser.get("/api/v1/copy-bridge/lake-2/pending").json()["pending"]
    assert [reply["import_id"] for reply in waiting] == [held]
    assert nora.browser.get("/api/v1/copy-bridge/lake/pending").json()["pending"] == []


def test_a_join_that_breaks_off_can_be_done_again(site, monkeypatch):
    nora, omar = Traveler(site, "nora"), Traveler(site, "omar")
    nora.make("lake", title="Nora's lake"), omar.make("lake", title="Omar's lake")
    index = site.app.state.trip_workspace.index
    with monkeypatch.context() as patch:
        patch.setattr(index, "move", lambda *_: (_ for _ in ()).throw(RuntimeError("disk full")))
        with pytest.raises(RuntimeError):
            omar.join(nora)
    assert [trip["title"] for trip in omar.trips().values()] == ["Omar's lake"]  # still there for the one who tries again
    assert omar.make("lake")["version"] == 1  # and goes on being used meanwhile
    assert omar.join(nora).status_code == 303
    assert {name: trip["title"] for name, trip in nora.trips().items()} == {"lake": "Nora's lake", "lake-2": "Omar's lake", "lake-3": "Lake"}
    assert {name: nora.browser.get(f"/api/v1/trips/{name}").json()["plan"]["id"] for name in nora.trips()} == {
        name: name for name in nora.trips()}


# --- nobody reads anybody else's -------------------------------------------------------------------------------------


def test_two_people_with_a_trip_of_the_same_name_never_see_each_others(site):
    nora, omar = Traveler(site, "nora"), Traveler(site, "omar")
    for who, secret in ((nora, "Nora proposes at the lighthouse"), (omar, "Omar hides a birthday cake")):
        who.make("lake", title=f"Lake of {who.browser.get('/api/v1/auth/me').json()['user']['display_name']}", initial_note=secret)
        turn = who.call("turn", {"text": secret, "trip": "lake", "record": {"items": [lasting(secret, key="secret")]}})
        who.drafted = turn["ctx_id"]
    for who, others in ((nora, "Omar hides"), (omar, "Nora proposes")):
        seen = [who.browser.get("/api/v1/trips/lake").text, who.browser.get("/trips/lake").text, who.browser.get("/").text]
        seen += [str(who.ask("state", {"view": view})) for view in ("plan", "ledger", "memory", "trips", "history")]
        seen.append(str(who.call("turn", {"text": "A new trip", "new_trip": "next"})))
        assert not [text for text in seen if others in text]
    omar.call("turn", {"text": "Back to the lake", "trip": "lake"})
    day = omar.call("state", {"view": "day", "date": "2030-05-01"})["json"]
    assert "Unknown" in omar.refused("propose", {"ctx_id": nora.drafted, "days": [day]})


def test_the_same_trip_made_twice_at_once_is_made_once(site):
    nora = Traveler(site, "nora")
    body = {"title": "Lake", "trip_id": "lake", "start": "2030-05-01", "end": "2030-05-02"}
    with ThreadPoolExecutor(8) as pool:
        answers = [answer.status_code for answer in pool.map(lambda _: nora.browser.post("/api/v1/trips", json=body), range(8))]
    assert sorted(answers) == [201] + [409] * 7
    assert nora.trips()["lake"]["version"] == 1


# --- another AI's reply ----------------------------------------------------------------------------------------------

REPLY = """---TRIPWRIGHT-REPLY-BEGIN---
{"summary": "Two ideas", "requirements": ["Never start before 9:30"], "todos": ["Is the lighthouse open on Mondays?"],
 "places": [{"name": "Example Lighthouse", "note": "best at dusk"}],
 "schedule_suggestions": [{"day": "2030-05-02", "change": "Move the boat trip to the afternoon"}]}
---TRIPWRIGHT-REPLY-END---"""


def test_approving_another_ais_reply_changes_the_trip(site):
    nora = Traveler(site, "nora")
    nora.make("lake")
    held = [nora.browser.post("/api/v1/copy-bridge/lake/import", json={"raw_text": text}).json()["import_id"] for text in (REPLY, "Bring boots")]
    review = f"/api/v1/copy-bridge/lake/pending/{held[0]}/review"
    assert nora.browser.post(review, json={"decision": "approve"}, headers={"Origin": "https://evil.example"}).status_code == 403
    applied = nora.browser.post(review, json={"decision": "approve"}).json()["applied"]
    detail = nora.browser.get("/api/v1/trips/lake").json()
    assert applied["version"] == detail["version"] and applied["left_to_plan"] == [
        {"summary": "Move the boat trip to the afternoon", "day": "2030-05-02"}]
    items = {item["text"]: item for item in detail["items"]}
    assert items["Never start before 9:30"]["strength"] == "forbid" and items["Example Lighthouse: best at dusk"]["kind"] == "goal"
    assert items["Move the boat trip to the afternoon"]["scope"]["start"] == "2030-05-02"
    assert [check["question"] for check in detail["pending_checks"]] == ["Is the lighthouse open on Mondays?"]
    assert "Never start before 9:30" in str(nora.call("turn", {"text": "What must hold?"})["records"])

    nora.browser.post(f"/api/v1/copy-bridge/lake/pending/{held[1]}/review", json={"decision": "reject"})
    assert "Bring boots" not in nora.requests_of("lake")
    assert nora.browser.get("/api/v1/copy-bridge/lake/pending").json()["pending"] == []


def test_a_reply_that_could_not_be_saved_stays_in_the_list(site, monkeypatch):
    nora = Traveler(site, "nora")
    nora.make("lake")
    held = nora.browser.post("/api/v1/copy-bridge/lake/import", json={"raw_text": REPLY}).json()["import_id"]
    review = f"/api/v1/copy-bridge/lake/pending/{held}/review"
    service = site.app.state.trip_workspace.service
    with monkeypatch.context() as patch:
        patch.setattr(service, "commit", lambda *_, **__: (_ for _ in ()).throw(ValueError("Commit refused: a booked item")))
        assert nora.browser.post(review, json={"decision": "approve"}).status_code == 422
    assert [reply["import_id"] for reply in nora.browser.get("/api/v1/copy-bridge/lake/pending").json()["pending"]] == [held]
    assert nora.browser.post(review, json={"decision": "approve"}).json()["applied"]["version"] == nora.trips()["lake"]["version"]


def test_there_is_one_set_of_reply_routes_and_it_is_limited(site):
    nora = Traveler(site, "nora")
    nora.make("lake")
    assert nora.browser.get("/api/v1/trips/lake/bridge/pending").status_code == 404
    answers = [nora.browser.get("/api/v1/copy-bridge/lake/pending").status_code for _ in range(61)]
    assert answers[0] == 200 and answers[-1] == 429


@pytest.mark.parametrize("path", ["/api/v1/copy-bridge/lake/export", "/api/v1/copy-bridge/lake/import",
                                  "/api/v1/trips", "/api/v1/trips/lake/ai-edit", "/trips/new", "/trips/lake/ai-edit"])
def test_another_site_cannot_write_with_the_browsers_session(site, path):
    nora = Traveler(site, "nora")
    nora.make("lake")
    assert nora.browser.post(path, json={}, headers={"Origin": "https://evil.example"}).status_code == 403


# --- the trip's own clock, and refusals people can read --------------------------------------------------------------


def test_a_new_trip_can_begin_with_something_it_must_have(site):
    """It has no plan yet that could fail to have it; adding the same request a moment later always worked."""
    nora = Traveler(site, "nora")
    nora.make("lake", requirements=["We must go bouldering once", "A room with a view"])
    wants = nora.requests_of("lake")
    assert {text: want["strength"] for text, want in wants.items()} == {"We must go bouldering once": "must", "A room with a view": "prefer"}
    assert [day["date"] for day in nora.browser.get("/api/v1/trips/lake").json()["plan"]["days"]] == ["2030-05-01", "2030-05-02"]


def test_a_new_trip_keeps_the_time_of_the_place_it_goes_to(site):
    class Atlas:
        async def search(self, text, limit=5, **_):
            known = {"京都": Place("京都市", 35.01, 135.77), "Lisbon": Place("Lisboa", 38.72, -9.14)}
            return Sourced(value=[known[text]] if text in known else [], source="atlas",
                           fetched_at=datetime.now(timezone.utc), valid_until=None)

    nora = Traveler(site, "nora")
    site.app.state.trip_workspace.service.query_router.geocode = Atlas()
    zones = {name: nora.make(name, areas=areas)["plan"]["timezone"]
             for name, areas in {"kyoto": ["京都"], "lisbon": ["Lisbon"], "far": ["Nowhere in Particular", "Lisbon"], "open": []}.items()}
    assert zones == {"kyoto": "Asia/Tokyo", "lisbon": "Europe/Lisbon", "far": "Europe/Lisbon", "open": "UTC"}
    assert "read as UTC for now" in nora.browser.get("/trips/open", headers={"Accept-Language": "en"}).text
    assert "read as UTC for now" not in nora.browser.get("/trips/kyoto", headers={"Accept-Language": "en"}).text


def test_a_time_that_is_taken_names_what_is_there_offers_others_and_keeps_the_words(site):
    nora = Traveler(site, "nora")
    nora.make("lake")
    line = {"day_date": "2030-05-02", "block_start": "14:00", "add_block_text": "Row <fast> on the lake"}
    assert nora.browser.post("/trips/lake/ai-edit", data=line).status_code == 200
    for lang, words in (("en", ("“Row &lt;fast&gt; on the lake” is already planned for 14:00–15:30. 12:30 or 15:30 would work.",)),
                        ("zh", ("14:00–15:30 已经有“Row &lt;fast&gt; on the lake”。改到 12:30、15:30 可以。",))):
        again = nora.browser.post("/trips/lake/ai-edit", data={**line, "block_start": "14:30", "add_block_text": "Coffee & cake"},
                                  headers={"Accept-Language": lang})
        assert again.status_code == 422
        for kept in (*words, 'value="14:30"', 'value="Coffee &amp; cake"', 'value="2030-05-02" selected', '<details class="edit-group" open>'):
            assert kept in again.text, kept
    refused = nora.browser.post("/api/v1/trips/lake/ai-edit", json=line, headers={"Accept-Language": "en"})
    assert refused.status_code == 422 and refused.json() == {
        "error": "time_taken", "when": "14:00–15:30", "what": "Row <fast> on the lake", "free": ["12:30", "15:30"],
        "detail": "Not saved: “Row <fast> on the lake” is already planned for 14:00–15:30. 12:30 or 15:30 would work."}
    assert nora.trips()["lake"]["version"] == 2


def test_a_line_without_a_time_takes_a_free_one_until_the_day_is_full(site):
    nora = Traveler(site, "nora")
    nora.make("lake")
    for number in range(40):
        added = nora.browser.post("/api/v1/trips/lake/ai-edit", json={"add_block_text": f"Stop {number}", "day_date": "2030-05-01"},
                                  headers={"Accept-Language": "en"})
        if added.status_code != 200:
            break
        blocks = added.json()["plan"]["days"][0]["plans"][0]["tracks"][0]["blocks"]
        assert all(before["end"] <= after["start"] for before, after in zip(blocks, blocks[1:]))
        if number == 1:
            assert [block["start"] for block in blocks] == ["14:00", "15:30"]
    assert number >= 8 and added.status_code == 422
    assert added.json() == {"error": "day_full", "detail": "Not saved: this day is full. Choose another day, or remove something first."}


def test_a_guessed_length_gives_way_to_what_follows(site):
    nora = Traveler(site, "nora")
    nora.make("lake")
    for start in ("15:00", "14:00"):
        added = nora.browser.post("/api/v1/trips/lake/ai-edit", json={"add_block_text": "Stop", "day_date": "2030-05-01", "block_start": start})
        assert added.status_code == 200, added.text
    blocks = added.json()["plan"]["days"][0]["plans"][0]["tracks"][0]["blocks"]
    assert [(block["start"], block["end"]) for block in blocks] == [("14:00", "15:00"), ("15:00", "16:30")]


def test_an_address_that_reads_as_an_amount_is_only_an_address(site, monkeypatch):
    nora = Traveler(site, "nora")
    monkeypatch.setattr("tripwright.platform.trip_workspace.secrets.token_hex", lambda size: "cad1a9d2"[:size * 2])
    made = nora.browser.post("/api/v1/trips", json={"title": "Lake", "start": "2030-05-01", "end": "2030-05-02"})
    assert made.status_code == 201 and made.json()["trip_id"] == "lake-cad1a9", made.text
    assert all(nora.browser.get(canvas["hosted_path"]).status_code == 200 for canvas in made.json()["canvases"])


def opens(nora: Traveler, trip_id: str) -> dict:
    """The trip opens everywhere it is shown, with both of its own pages; what the API says about it."""
    detail = nora.browser.get(f"/api/v1/trips/{trip_id}")
    assert nora.browser.get(f"/trips/{trip_id}").status_code == 200 and detail.status_code == 200
    listed = nora.browser.get(f"/api/v1/canvases?trip={trip_id}")
    assert listed.status_code == 200 and {canvas["slug"].rsplit("-", 1)[1] for canvas in listed.json()["canvases"]} == {"schedule", "evidence"}
    for canvas in listed.json()["canvases"]:
        assert nora.browser.get(canvas["hosted_path"]).status_code == 200, canvas["slug"]
        assert nora.browser.get(f"/api/v1/canvases/{canvas['slug']}?trip={trip_id}").status_code == 200, canvas["slug"]
    return detail.json()


TAKEN = ["Keep total budget under $500", "预算 500 欧元以内", "给朋友带2块巧克力", "120 EUR", "14:00 元大都遗址", "门禁码 4829", "Our door code is 4829",
         "Booking reference ABC1234", "<script>alert(1)</script> & \"quotes\"", "🏖️ \u202eright to left\u202c Ünïcödé", "{0} {name} %s \\", "x" * 1000]
REFUSED = ["Wi-Fi password: abc12345", "银行卡 4111 1111 1111 1111", "护照号 E12345678", "y" * 1001, "zero \x00 byte", "half \ud800 pair"]


@pytest.mark.parametrize("text", TAKEN + REFUSED, ids=lambda text: ascii(text[:24]))
def test_what_a_traveler_writes_is_kept_or_refused_and_the_trip_still_opens(site, text):
    nora, fine = Traveler(site, "nora"), text in TAKEN

    def sent(path: str, body: dict):
        return nora.browser.post(path, content=json.dumps(body), headers={"Content-Type": "application/json", "Accept-Language": "en"})

    # a new trip
    made = sent("/api/v1/trips", {"title": "Lake", "trip_id": "lake", "start": "2030-05-01", "end": "2030-05-02", "requirements": [text]})
    assert made.status_code == (201 if fine else 422), made.text
    assert list(nora.trips()) == (["lake"] if fine else [])
    if fine:
        assert text in [item["text"] for item in opens(nora, "lake")["items"]]
    else:
        assert made.json()["detail"].startswith("Not saved: ") and "something" not in made.json()["error"]
    # the forms of a trip
    nora.make("city")
    for field, extra in (("add_requirement", {}), ("add_block_text", {"day_date": "2030-05-01"})):
        before = nora.trips()["city"]["version"]
        saved = sent("/api/v1/trips/city/ai-edit", {field: text, **extra})
        assert saved.status_code == (200 if fine else 422), saved.text
        assert nora.trips()["city"]["version"] == before + fine
    city = opens(nora, "city")
    blocks = city["plan"]["days"][0]["plans"][0]["tracks"][0]["blocks"]
    assert [item["text"] for item in city["items"]] == ([text] if fine else []) and [block["text"] for block in blocks] == ([text] if fine else [])


@pytest.mark.parametrize("text", TAKEN + ["Wi-Fi password: abc12345", "护照号 E12345678", ":fare[nothing]"], ids=lambda text: ascii(text[:24]))
def test_what_an_ai_app_saves_never_keeps_the_trip_from_opening(site, text):
    nora = Traveler(site, "nora")
    turn = nora.call("turn", {"text": text, "record": {"items": [lasting(text)]}})
    nora.save(turn, plan_of("sea", text[:80], text=text))
    assert nora.browser.get("/").status_code == 200
    if text.startswith(":fare"):  # the page renderer refuses the token; the trip opens without that page
        assert nora.browser.get("/trips/sea").status_code == 200 and nora.browser.get("/api/v1/canvases?trip=sea").status_code == 200
    else:
        assert text in [item["text"] for item in opens(nora, "sea")["items"]]


@pytest.mark.parametrize("text", TAKEN[:6], ids=ascii)
def test_an_adopted_reply_never_keeps_the_trip_from_opening(site, text):
    nora = Traveler(site, "nora")
    nora.make("lake")
    held = nora.browser.post("/api/v1/copy-bridge/lake/import", json={"raw_text": text})
    if held.status_code == 422:  # a door code in another AI's reply is turned away before it waits for an answer
        assert "门禁码" in text and opens(nora, "lake")["items"] == []
        return
    answer = nora.browser.post(f"/api/v1/copy-bridge/lake/pending/{held.json()['import_id']}/review", json={"decision": "approve"})
    assert answer.status_code == 200, answer.text
    assert text in [item["text"] for item in opens(nora, "lake")["items"]]


def test_what_is_private_in_a_trip_is_not_copied_to_another_ai(site):
    nora = Traveler(site, "nora")
    nora.make("lake", requirements=["Our door code is 4829", "Booking reference ABC1234", "A room with a view"])
    copied = nora.browser.post("/api/v1/copy-bridge/lake/export", json={})
    copied = copied if copied.status_code == 200 else nora.browser.get("/api/v1/copy-bridge/lake/export")
    assert copied.status_code == 200 and "A room with a view" in copied.text
    assert "4829" not in copied.text and "ABC1234" not in copied.text


def test_a_page_that_cannot_be_made_is_left_out_and_noted_without_the_travelers_words(site, monkeypatch, caplog):
    nora = Traveler(site, "nora")
    nora.make("lake")
    from tripwright.platform import trip_workspace

    compile_page, render_pages = trip_workspace.compile_pagedoc, trip_workspace.render_canvas_pages

    def no_graph(doc, *args, **kwargs):
        if doc["kind"] == "graph":
            raise ValueError("cannot draw: Surprise party for Omar")
        return compile_page(doc, *args, **kwargs)

    with monkeypatch.context() as patch:
        patch.setattr(trip_workspace, "compile_pagedoc", no_graph)
        saved = nora.browser.post("/api/v1/trips/lake/ai-edit", json={"add_requirement": "Surprise party for Omar"})
        assert saved.status_code == 200 and [canvas["slug"] for canvas in saved.json()["canvases"]] == ["lake-schedule"]
        assert nora.browser.get("/trips/lake").status_code == nora.browser.get("/t/lake-schedule?trip=lake").status_code == 200
        assert nora.browser.get("/t/lake-evidence?trip=lake").status_code == 404

    def no_graph_page(pages, **kwargs):
        if any(page.kind == "graph" for page in pages):
            raise ValueError("cannot show: Surprise party for Omar")
        return render_pages(pages, **kwargs)

    with monkeypatch.context() as patch:
        patch.setattr(trip_workspace, "render_canvas_pages", no_graph_page)
        assert nora.browser.get("/t/lake-schedule?trip=lake").status_code == 200
        assert nora.browser.get("/t/lake-evidence?trip=lake").status_code == 404
    notes = [record.getMessage() for record in caplog.records if "page left out" in record.getMessage()]
    assert any("evidence of version V-" in note and "ValueError at test_trip_space.py" in note for note in notes)
    assert "Surprise" not in caplog.text


def test_a_change_that_is_refused_leaves_nothing_of_itself(site, monkeypatch):
    nora = Traveler(site, "nora")
    nora.make("lake")
    service = site.app.state.trip_workspace.service
    ledger = site.app.state.trip_workspace.index.get(nora.user_id, "lake").ledger_key
    before = {table: service.store.all(table, ledger) for table in ("events", "items", "versions", "drafts")}
    with monkeypatch.context() as patch:
        patch.setattr(service, "commit", lambda *_, **__: (_ for _ in ()).throw(ValueError("Commit refused: a booked item")))
        assert nora.browser.post("/api/v1/trips/lake/ai-edit", json={"add_requirement": "以后每次都要靠窗的座位"}).status_code == 422
    assert before == {table: service.store.all(table, ledger) for table in before}


def test_a_proposal_that_is_refused_does_not_name_the_trip(site):
    nora = Traveler(site, "nora")
    turn = nora.call("turn", {"text": "To the sea"})
    broken = plan_of("sea", "Sea") | {"days": [{"date": "not a day"}]}
    nora.refused("propose", {"ctx_id": turn["ctx_id"], "base_version": 0, "plan": broken})
    assert nora.trips() == {}
    draft = nora.call("propose", {"ctx_id": turn["ctx_id"], "base_version": 0, "plan": plan_of("sea-2030", "Sea")})
    assert nora.trips() == {}
    nora.call("commit", {"draft_id": draft["draft_id"], "accept_unverified": True})
    assert list(nora.trips()) == ["sea-2030"]


def test_a_hard_time_is_not_offered_for_removal(site):
    nora = Traveler(site, "nora")
    turn = nora.call("turn", {"text": "The ferry leaves at five"})
    plan = plan_of("sea", "Sea")
    plan["days"][0]["anchors"] = [{"id": "ferry", "time": "17:00", "text": "Ferry", "subject": ["p1"], "buffer_minutes": 20}]
    nora.save(turn, plan)
    page = nora.browser.get("/trips/sea").text
    assert "Ferry" in page and 'value="b1"' in page and 'value="ferry"' not in page


def map_links(page: str) -> list[tuple[str, str]]:
    return [(unescape(address), words) for address, words in
            re.findall(r'<a href="(https://www\.google\.com/maps[^"]+)" target="_blank" rel="noopener noreferrer">([^<]+)</a>', page)]


def test_a_stop_opens_in_a_map(site):
    nora = Traveler(site, "nora")
    plan = plan_of("sea", "Sea", text="Look at the market")
    plan["places"] = [{"id": name, "name": name.title(), "name_local": local, "area": "Example Bay", **more} for name, local, more in (
        ("pier", "Seebrücke & Co", {}), ("rock", "Fels", {"coords": [48.1, 16.25]}),
        ("market", "Naschmarkt", {}), ("anna", "Anna's", {}))]
    track = plan["days"][0]["plans"][0]["tracks"][0]["blocks"]
    track[0]["place"] = "market"
    track += [{"id": f"b{n}", "start": f"{10 + n}:00", "end": f"{10 + n}:30", "kind": kind, **more} for n, (kind, more) in enumerate((
        ("visit", {"place": "pier", "text": "Look at the boats"}), ("visit", {"place": "rock"}), ("flex", {"text": "Nap"}),
        ("meal", {"place": "anna", "text": "Dinner <b>at</b> Anna's (booked)"}),
        ("visit", {"text": "Flat, door code 4711"}),
        ("visit", {"text": "Swim"}), ("visit", {"text": "Dinner at no venue"}),
        ("visit", {"text": "乘坐缆车前往山顶观景台"})), 2)]
    assert trip_pages._in_maps(plan, plan["days"][0],
                               {"kind": "visit", "place": "Flat, door code 4711", "text": "Flat, door code 4711"}) == ()
    nora.save(nora.call("turn", {"text": "The sea"}), plan)
    search = "https://www.google.com/maps/search/?api=1&query="
    expected = [
        (search + "Naschmarkt", "Maps ↗"), (search + "Seebr%C3%BCcke%20%26%20Co", "Maps ↗"),
        (search + "48.1%2C16.25", "Maps ↗"), (search + "Anna%27s", "Maps ↗")]
    for address in ("/trips/sea", "/trips/sea/table", "/trips/sea/route"):
        found = map_links(nora.browser.get(address, headers={"Accept-Language": "en"}).text)
        assert found == expected, address
        assert not any(any(word in unquote(url) for word in ("Swim", "Dinner at no venue", "乘坐缆车", "4711", "Flat", "Nap"))
                       for url, _ in found), address


def test_the_example_links_its_real_places_only(site):
    expected = [
        "48.1851%2C16.3765",  # 1: Wien Hauptbahnhof
        "48.2085%2C16.3731",  # 2: Stephansplatz
        "48.2089%2C16.3709",  # 3: Wrenkh
        "48.184%2C16.3826",  # 4: Boulderbar Hauptbahnhof
        "48.2006%2C16.3728",  # 6: Musikverein
        "48.2038%2C16.3618",  # 7: Kunsthistorisches Museum
        "48.1987%2C16.3637",  # 8: Naschmarkt
        "48.1851%2C16.3765",  # 9: Wien Hauptbahnhof
    ]
    for address in ("/example?lang=zh", "/example/table?lang=zh", "/example/route?lang=zh"):
        links = map_links(site.get(address).text)
        assert len(links) == 8, address
        assert {words for _, words in links} == {"地图 ↗"}, address
        coords = [address.rsplit("=", 1)[1] for address, _ in links]
        assert coords == expected, address


def test_an_english_page_has_no_chinese_placeholder(site):
    nora = Traveler(site, "nora")
    nora.make("lake")
    made = nora.browser.post("/api/v1/trips/lake/ai-edit", headers={"Accept-Language": "en"}, json={
        "add_block_text": "Lunch for €20", "day_date": "2030-05-01"})
    assert made.status_code == 200, made.text
    for canvas in made.json()["canvases"]:
        page = nora.browser.get(canvas["hosted_path"], headers={"Accept-Language": "en"})
        assert page.status_code == 200 and "待核金额" not in page.text


def test_an_overlap_an_ai_app_proposes_is_explained_and_not_saved(site):
    nora = Traveler(site, "nora")
    nora.make("lake")
    nora.browser.post("/api/v1/trips/lake/ai-edit", json={"day_date": "2030-05-01", "block_start": "14:00", "add_block_text": "Row"})
    turn = nora.call("turn", {"text": "Coffee at 14:30"})
    day = nora.call("state", {"view": "day", "date": "2030-05-01"})["json"]
    day["plans"][0]["tracks"][0]["blocks"].append({"id": "c1", "start": "14:30", "end": "15:00", "kind": "visit", "text": "Coffee"})
    draft = nora.call("propose", {"ctx_id": turn["ctx_id"], "base_version": turn["base_version"], "days": [day]})
    assert draft["status"] == "rejected" and "-60.0 minutes available" in str(draft["checks"]["conflicts"])
    assert "Commit refused: chain:" in nora.refused("commit", {"draft_id": draft["draft_id"], "accept_unverified": True})
    assert nora.trips()["lake"]["version"] == 2


def test_changes_of_one_trip_wait_for_each_other(site):
    nora = Traveler(site, "nora")
    nora.make("lake")
    with ThreadPoolExecutor(6) as pool:
        answers = list(pool.map(lambda number: nora.browser.post("/api/v1/trips/lake/ai-edit", json={
            "add_block_text": f"Stop {number}", "day_date": "2030-05-01"}).status_code, range(6)))
    assert answers == [200] * 6 and nora.trips()["lake"]["version"] == 7


# --- all of it with the official MCP client --------------------------------------------------------------------------


def test_a_request_larger_than_the_transport_takes_is_refused_before_it_is_read(site):
    ann = Traveler(site, "ann")
    answer = ann.rpc("tools/call", {"name": "turn", "arguments": {"text": "x" * 1024 * 1024}})
    assert (answer.status_code, answer.json()) == (413, {"error": "request_too_large"})
    assert ann.trips() == {}


def test_a_new_account_plans_two_trips_by_talking_and_finds_them_after_a_restart(tmp_path, monkeypatch):
    vendor, port = FakeVendor(), free_port()
    text = "I am allergic to peanuts"

    async def ask(session, tool, **arguments):
        result = await session.call_tool(tool, arguments)
        assert not result.is_error, result
        return result.structured_content

    async def save(session, turn, plan):
        draft = await ask(session, "propose", ctx_id=turn["ctx_id"], base_version=0, plan=plan)
        await ask(session, "commit", draft_id=draft["draft_id"], accept_unverified=True)

    async def plan_two_trips(session):
        listed = await session.list_tools()
        size = len(json.dumps([tool.model_dump(mode="json", by_alias=True, exclude_none=True) for tool in listed.tools],
                              ensure_ascii=False, separators=(",", ":")).encode())
        assert size <= 20_000
        assert "no saved trip yet" in (await ask(session, "state"))["next_step"]
        first = await ask(session, "turn", text=text, record={"items": [lasting(text)]})
        await save(session, first, plan_of("sea", "By the sea"))
        second = await ask(session, "turn", text="Now the island", new_trip="island")
        assert text in {entry["text"] for entry in second["memory"]["pending"]}
        await save(session, second, plan_of("island", "Island week", day="2030-07-01"))
        browser = Browser(base)
        browser.sign_in()
        for name in ("sea", "island", "sea"):
            assert browser.get(f"/trips/{name}").status_code == 200
            assert (await ask(session, "state"))["plan"]["id"] == "island"
        return browser

    async def look_again(session):
        assert (await ask(session, "state"))["plan"]["id"] == "island"
        assert [trip["title"] for trip in (await ask(session, "state", view="trips"))["trips"]] == ["By the sea", "Island week"]
        return await ask(session, "turn", text="Where were we?")

    with serve(vendor.app, free_port()) as vendor_base:
        vendor.install(monkeypatch, vendor_base)
        configure(monkeypatch, tmp_path / "site", f"http://127.0.0.1:{port}")
        with serve(build_staging_app_from_env(), port) as base:
            _, tokens, browser = asyncio.run(connect_ai_app(base, "github", plan_two_trips))
        with serve(build_staging_app_from_env(), port) as base:
            _, _, turn = asyncio.run(connect_ai_app(base, "github", look_again, tokens=tokens))
            assert text in {entry["text"] for entry in turn["memory"]["pending"]}  # nobody has answered it yet
            assert [trip["trip_id"] for trip in browser.get("/api/v1/trips").json()["trips"]] == ["island", "sea"]


def test_no_page_can_be_framed_by_another_site(site):
    """Only Telegram's web client may show these pages in a frame. Every route is asked, so a page added later is covered too."""
    ann = Traveler(site, "ann")
    ann.make("harbour")
    stranger = TestClient(site.app, base_url=ORIGIN)
    known = {"trip_id": "harbour", "slug": "harbour-schedule", "provider": "github"}
    seen = set()
    for route in site.app.routes:
        if "GET" not in (getattr(route, "methods", None) or ()):
            continue
        path = re.sub(r"\{(\w+)(?::\w+)?\}", lambda name: known.get(name[1], "x"), route.path)
        for visitor in (ann.browser, stranger):
            page = visitor.get(path, headers={"Accept": "text/html"}, follow_redirects=False)
            if page.headers.get("content-type", "").startswith("text/html"):
                assert re.search(r"frame-ancestors ('none'|https://web\.telegram\.org)$", page.headers.get("content-security-policy", "")), path
                seen.add(path)
    assert {"/", "/auth/login", "/privacy", "/trips/harbour", "/t/harbour-schedule"} <= seen


def test_a_neighbouring_subdomain_cannot_act_for_a_signed_in_person(site):
    ann = Traveler(site, "ann")
    ann.make("harbour")
    del ann.browser.headers["Origin"]
    want = {"add_requirement": "Sent by another site"}
    for where in ("same-site", "cross-site", "none"):
        assert ann.browser.post("/trips/harbour/ai-edit", data=want, headers={"Sec-Fetch-Site": where}).status_code == 403
    assert ann.browser.post("/trips/harbour/ai-edit", data=want, headers={"Sec-Fetch-Site": "same-origin"}, follow_redirects=False).status_code == 303
