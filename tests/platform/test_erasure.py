"""Deleting a trip or an account removes it from every table of every database, and nothing of anybody else.

The tables are read from the database files, not from a list, so one that is added later and forgotten here is found.
Everything goes in through HTTP. People, trips and codes are made up.
"""
from __future__ import annotations

import json
import re
import shutil
import sqlite3
import threading
import time
from html import unescape
from pathlib import Path

import pytest
from guide_fakes import gemini  # noqa: F401  (a fixture)
from guide_pictures import zipped
from mail_fakes import FakeMailServer, certificate
from oauth_fakes import Browser, FakeTelegram, FakeVendor, configure, free_port, serve, telegram_launch
from test_connected_apps import App
from test_guides import announce, append, now_in, send, settled, until
from test_trip_changes import SWIM, answer, claude  # noqa: F401  (claude is a fixture)
from test_trip_space import ORIGIN, Traveler, boot, plan_of  # noqa: F401  (boot is a fixture)

from tripwright.platform.cloud_server import build_staging_app_from_env

SAID = "Feed the violet pelican"  # written into the trip that goes, everywhere a trip has text
OTHERS = "Greet the amber walrus"  # written into what has to stay
# Tables that never say whose row it is. A new table belongs in the test below or, with a reason, here.
NOBODYS = {
    "oauth_clients": "an app's own registration", "oauth_approved_clients": "ids of apps",
    "revoked_sessions": "random numbers of ended sessions", "oauth_connections": "an app's name under a random number",
    "email_codes": "digests of a mailbox and a network under a key that is not in the database, for a day",
    "allowance": "digests of a sign-in, a browser and a network under such a key: how much they had for free, for thirty days",
    "places": "names of places and cities with their position on the map, for every trip",
}


# --- what the databases hold -----------------------------------------------------------------------------------------


def tables(directory: Path) -> dict[tuple[str, str], list[tuple]]:
    """Every row of every table of every database in the directory."""
    found = {}
    for path in sorted(directory.glob("*.sqlite")):
        with sqlite3.connect(f"{path.as_uri()}?mode=ro", uri=True) as db:
            for (name,) in db.execute("SELECT name FROM sqlite_master WHERE type = 'table' AND name NOT LIKE 'sqlite_%'").fetchall():
                found[path.name, name] = db.execute(f'SELECT * FROM "{name}"').fetchall()
        db.close()
    return found


def holding(directory: Path, *words: str) -> set[str]:
    """The tables with one of these words in any column, and the files with one anywhere, unused pages included."""
    in_tables = {table for (_, table), rows in tables(directory).items()
                 if any(word in str(value) for row in rows for value in row for word in words)}
    in_files = {path.name.removesuffix("-wal") for path in directory.rglob("*") if path.is_file()
                and any(word.encode() in path.read_bytes() for word in words)}
    return in_tables | in_files


def rows_of(directory: Path, *words: str) -> dict:
    return {table: kept for table, rows in tables(directory).items()
            if (kept := [row for row in rows if any(word in str(value) for value in row for word in words)])}


def fill(directory: Path, ledger: str, text: str) -> None:
    """One record in each engine table the scenario did not reach, as the engine would store it."""
    with sqlite3.connect(directory / "cloud.sqlite") as db:
        for (name,) in db.execute("SELECT name FROM sqlite_master WHERE type = 'table'").fetchall():
            columns = [row[1] for row in db.execute(f'PRAGMA table_info("{name}")')]
            if columns == ["id", "owner", "payload"] and not db.execute(f'SELECT 1 FROM "{name}" WHERE owner = ?', (ledger,)).fetchone():
                db.execute(f'INSERT INTO "{name}" VALUES (?, ?, ?)', ("X-1", ledger, json.dumps(
                    {"id": "X-1", "text": text, "state": "done", "status": "done", "job_id": "J-1", "kind": "note", "created_at": ""})))
    db.close()
    if ledger.endswith(":first-trip"):
        return
    with sqlite3.connect(directory / "plans.sqlite") as db:  # the site plans only a trip that is there; this one got as far as a draft
        db.execute("INSERT INTO runs (id, ledger, lang, browser, network, state, step, error, brought, asked_at, changed_at, deadline) "
                   "VALUES (?, ?, 'en', '', '', 'stopped', 'check', '', ?, ?, ?, 0)",
                   (f"X-{ledger}", ledger, json.dumps({"plan": text}), time.time(), time.time()))
    db.close()


# --- people ----------------------------------------------------------------------------------------------------------


class Person:
    """Someone with a browser and an AI app, over a real connection."""

    accounts = iter(range(900_000_001, 900_001_000))  # long: a short number turns up by chance in a hash or a time

    def __init__(self, base: str, vendor: FakeVendor, name: str) -> None:
        self.base, self.vendor, self.account = base, vendor, next(self.accounts)
        self.name, self.browser = name, Browser(base)
        self.sign_in()
        self.app = App(base).connect(self.browser)

    def sign_in(self) -> None:
        self.vendor.github_user = {"id": self.account, "login": self.name.lower(), "name": self.name}
        self.browser.sign_in()
        self.user_id = self.browser.get("/api/v1/auth/me").json()["user"]["user_id"]

    def call(self, tool: str, arguments: dict | None = None, chat: str = "one") -> dict:
        response = self.app.http.post(
            "/mcp", headers={"Authorization": f"Bearer {self.app.access}", "Accept": "application/json, text/event-stream"},
            json={"jsonrpc": "2.0", "id": 1, "method": "tools/call",
                  "params": {"name": tool, "arguments": arguments or {}, "_meta": {"openai/session": chat}}})
        assert response.status_code == 200, response.text
        return response.json()["result"]

    def plan(self, trip_id: str, text: str) -> None:
        """A trip made by talking: a message, a request, a saved plan and one more draft."""
        def tool(name: str, arguments: dict) -> dict:
            result = self.call(name, arguments, chat=trip_id)
            assert not result.get("isError"), result
            return result["structuredContent"]

        turn = tool("turn", {"trip": trip_id, "text": text, "record": {"items": [
            {"text": text, "kind": "preference", "strength": "preference", "scope": "trip", "quote": text}]}})
        plan = plan_of(trip_id, trip_id.title(), text=text)
        draft = tool("propose", {"ctx_id": turn["ctx_id"], "base_version": turn["base_version"], "plan": plan})
        tool("commit", {"draft_id": draft["draft_id"], "accept_unverified": True})
        turn = tool("turn", {"text": f"{text}, please"})
        tool("propose", {"ctx_id": turn["ctx_id"], "base_version": turn["base_version"], "plan": plan_of(trip_id, trip_id.title(), text=f"{text} twice")})
        guide = f"/api/v1/trips/{trip_id}/guides"
        assert self.browser.post(guide + "/text", json={"text": f"{text}, says the guide"}).status_code == 201
        until(lambda: self.browser.get(guide).json()["files"][-1]["state"] == "done", every=0.3)
        for _ in range(2):  # one reply waits, one is approved
            reply = self.browser.post(f"/api/v1/copy-bridge/{trip_id}/import", json={"raw_text": f"- {text}"})
            assert reply.status_code == 201, reply.text
        assert self.browser.post(f"/api/v1/copy-bridge/{trip_id}/pending/{reply.json()['import_id']}/review",
                                 json={"decision": "approve"}).status_code == 200

    def trips(self) -> set[str]:
        return {trip["trip_id"] for trip in self.browser.get("/api/v1/trips").json()["trips"]}

    def delete_trip(self, trip_id: str):
        return press(self.browser, f"/trips/{trip_id}/delete")

    def delete_account(self, words: str = "delete my account"):
        return press(self.browser, "/account/delete", words=words)


def press(browser, address: str, **typed):
    """Open the page that asks, and press its button."""
    page = browser.get(address)
    assert page.status_code == 200, page.text
    fields = {unescape(name): unescape(value) for name, value in re.findall(r'type="hidden" name="([^"]+)" value="([^"]*)"', page.text)}
    return browser.post(address, data={**fields, **typed})


@pytest.fixture
def mails(tmp_path, monkeypatch):
    cert = certificate(tmp_path)
    server = FakeMailServer(cert)
    with server.running() as port:
        server.install(monkeypatch, port, cert)
        yield server


@pytest.fixture
def site(tmp_path, monkeypatch, claude, gemini, mails):  # noqa: F811
    """(address, data directory, outside world, the running app)."""
    vendor, telegram, directory, port = FakeVendor(), FakeTelegram(), tmp_path / "site", free_port()
    with serve(vendor.app, free_port()) as at, serve(telegram.app, free_port()) as bot:
        vendor.install(monkeypatch, at)
        telegram.install(monkeypatch, bot)
        configure(monkeypatch, directory, f"http://127.0.0.1:{port}")
        app = build_staging_app_from_env()
        with serve(app, port) as base:
            yield base, directory, vendor, app


def ledger_of(site, person: Person, trip_id: str) -> str:
    return site[3].state.trip_workspace.index.get(person.user_id, trip_id).ledger_key


# --- a trip ----------------------------------------------------------------------------------------------------------


def test_a_deleted_trip_is_in_no_table_and_no_file_and_the_others_are_untouched(site, claude):  # noqa: F811
    base, directory, vendor, _ = site
    nora, omar = Person(base, vendor, "Nora"), Person(base, vendor, "Omar")
    nora.plan("sea", SAID)
    nora.plan("hills", OTHERS)
    omar.plan("sea", OTHERS)
    claude.script = [answer(SWIM, say=SAID)]
    assert nora.browser.post("/api/v1/trips/sea/changes", json={"sentence": SAID}).status_code == 200
    ledger = ledger_of(site, nora, "sea")
    fill(directory, ledger, SAID)
    before = holding(directory, SAID, ledger)
    assert {"events", "versions", "items", "drafts", "canvases", "evidence", "copy_bridge_imports", "cloud_user_trips",
            "conversation_trips", "cloud.sqlite", "files", "pages", "guides.sqlite"} <= before
    of_omar = omar.browser.get("/api/v1/trips/sea").json()
    kept = {who: rows_of(directory, *who) for who in ((omar.user_id, ledger_of(site, omar, "sea")), (ledger_of(site, nora, "hills"),))}

    page = nora.browser.get("/trips/sea/delete").text
    assert "Sea" in page and "Recently deleted" in page and "/trips/sea/delete" in nora.browser.get("/trips/sea").text
    assert nora.browser.post("/trips/sea/delete", data={}).status_code == 409  # not from the page that asks
    assert holding(directory, SAID, ledger) == before

    done = nora.delete_trip("sea")
    assert done.url.path == "/" and "The trip was deleted" in done.text and nora.trips() == {"hills"}
    assert holding(directory, SAID, ledger) == before  # soft-deleted: still there to restore
    purged = nora.browser.post("/trips/sea/purge", headers={"Origin": base}, follow_redirects=False)
    assert purged.status_code == 303 and holding(directory, SAID, ledger) == set()
    for who, rows in kept.items():
        after = rows_of(directory, *who)
        for (file, table), old in rows.items():
            if table not in ("cloud_user_trips", "usage_days"):  # which trip was used last, and how often the site was
                assert after[file, table] == old, table
        assert after.keys() == rows.keys()
    assert omar.trips() == {"sea"} and omar.browser.get("/api/v1/trips/sea").json() == of_omar

    # The AI app finds what it would find if the trip had never been.
    assert nora.browser.get("/trips/sea").status_code == nora.browser.get("/api/v1/trips/sea").status_code == 404
    assert "sea" not in {trip["id"] for trip in nora.call("state", {"view": "trips"}, chat="new")["structuredContent"]["trips"]}
    anew = nora.call("turn", {"trip": "sea", "text": "To the sea"}, chat="sea")["structuredContent"]
    assert anew["base_version"] == 0 and SAID not in json.dumps(anew)


@pytest.mark.parametrize("what", ["page", "file", "trip", "account"])
def test_an_uploaded_guide_goes_with_its_page_its_file_its_trip_and_its_account(boot, tmp_path, gemini, what):  # noqa: F811
    directory = tmp_path / "site"
    with boot() as client:
        nora = Traveler(client, "nora")
        for trip, text in (("hills", OTHERS), ("sea", SAID)):
            nora.make(trip)
            file = send(nora, gemini.draw(text), f"{text}.png", trip=trip)
        page = settled(nora)["pages"][0]
        assert (page["state"], page["error"], page["text"]) == ("done", None, SAID)
        assert {"files", "pages", "events", "guides.sqlite", "cloud.sqlite"} <= holding(directory, SAID)
        if what in ("trip", "account"):  # also what is under way: a file half here, and pages the model is reading
            append(nora, announce(nora, 100, f"{SAID}.zip").headers["location"], SAID.encode(), 0)
            gemini.hold.clear()
            send(nora, zipped({f"{number}.png": gemini.draw(f"{SAID} {number}") for number in range(30)}))
            until(lambda: gemini.waiting == 4 and len(now_in(nora)["pages"]) > 6)
        if what == "page":
            assert nora.browser.delete(f"/api/v1/guides/pages/{page['id']}").status_code == 204
        elif what == "file":
            assert nora.browser.delete(f"/api/v1/guides/files/{file}").status_code == 204
        elif what == "trip":
            assert "The trip was deleted" in press(nora.browser, "/trips/sea/delete").text
            assert nora.browser.post("/trips/sea/purge").status_code == 200
        else:
            assert "tries again" not in press(nora.browser, "/account/delete", words="delete my account").text
        gemini.hold.set()
        time.sleep(0.5)  # what was under way has ended
        if what in ("page", "file"):
            # deleting the last page of a finished file also removes its empty file row
            assert {table for _, table in rows_of(directory, SAID)} == set()  # its name is SAID
        else:
            assert holding(directory, SAID) == set()
        left = [path for path in (directory / "guides").rglob("*") if path.is_file()]
        assert len(left) == (0 if what == "account" else 1), left
        assert (holding(directory, OTHERS) == set()) == (what == "account")


def test_a_new_trip_of_the_same_name_is_not_the_one_an_old_page_deletes(boot):  # noqa: F811
    with boot() as client:
        nora = Traveler(client, "nora")
        nora.make("sea")
        old = nora.browser.get("/trips/sea/delete").text
        press(nora.browser, "/trips/sea/delete")
        conflict = nora.browser.post("/api/v1/trips", json={"title": "Sea", "trip_id": "sea", "start": "2030-05-01",
                                                           "end": "2030-05-02", "areas": ["Example Bay"]})
        assert conflict.status_code == 409 and conflict.json()["error"] == "trip_in_trash"
        assert nora.browser.post("/trips/sea/purge").status_code == 200
        nora.make("sea", requirements=[OTHERS])
        fields = dict(re.findall(r'type="hidden" name="([^"]+)" value="([^"]*)"', old))
        again = nora.browser.post("/trips/sea/delete", data=fields)
        assert again.status_code == 409 and "another trip has taken this name" in unescape(again.text)
        assert OTHERS in nora.requests_of("sea")


def test_the_first_trip_can_be_deleted_and_started_again_also_after_a_restart(boot, tmp_path):  # noqa: F811
    for round_ in range(2):
        with boot() as client:
            nora = Traveler(client, "nora")
            for text in (SAID, OTHERS):
                nora.save(nora.call("turn", {"text": text}), plan_of("sea", "Sea", text=text))
                if text == SAID:
                    assert press(nora.browser, "/trips/sea/delete").status_code == 200
                    assert nora.browser.post("/trips/sea/purge").status_code == 200
                    assert holding(tmp_path / "site", SAID) == set(), round_
            assert nora.trips().keys() == {"sea"} and OTHERS in json.dumps(nora.call("state", {"view": "plan"}))
            assert press(nora.browser, "/trips/sea/delete").status_code == 200
            assert nora.browser.post("/trips/sea/purge").status_code == 200


@pytest.mark.parametrize("what", ["trip", "account"])
def test_a_deletion_that_could_not_be_completed_is_not_called_complete_and_is_tried_again(boot, tmp_path, monkeypatch, what):  # noqa: F811
    monkeypatch.setattr("tripwright.platform.erasure.HOUR_S", 0.2)
    with boot() as client:
        nora = Traveler(client, "nora")
        nora.save(nora.call("turn", {"text": SAID}), plan_of("sea", "Sea", text=SAID))
        store, disk_is_full = client.app.state.trip_workspace.store, threading.Event()
        disk_is_full.set()
        erase = store.erase

        def failing(owner):
            if disk_is_full.is_set():
                raise OSError(SAID)
            return erase(owner)

        monkeypatch.setattr(store, "erase", failing)
        if what == "trip":
            assert press(nora.browser, "/trips/sea/delete").status_code == 200
            told = nora.browser.post("/trips/sea/purge")
            assert told.status_code == 200
        else:
            told = press(nora.browser, "/account/delete", words="delete my account")
            assert told.status_code == 200
        assert "tries again every hour until all is gone" in told.text
        if what == "trip":
            assert "The trip was deleted" not in told.text and nora.trips().keys() == set()
        assert holding(tmp_path / "site", SAID)
        disk_is_full.clear()
        deadline = time.monotonic() + 20
        while holding(tmp_path / "site", SAID) and time.monotonic() < deadline:
            time.sleep(0.1)
        assert holding(tmp_path / "site", SAID) == set()


def test_a_trip_that_cannot_be_cleared_does_not_keep_the_next_one_waiting(boot, tmp_path, monkeypatch):  # noqa: F811
    with boot() as client:
        nora = Traveler(client, "nora")
        for name, text in (("sea", SAID), ("hills", OTHERS)):
            nora.make(name, requirements=[text])
        state = client.app.state
        store, stuck = state.trip_workspace.store, state.trip_workspace.index.get(nora.user_id, "sea").ledger_key
        erase = store.erase

        def failing(owner):
            if owner == stuck:
                raise OSError(SAID)
            return erase(owner)

        monkeypatch.setattr(store, "erase", failing)
        assert press(nora.browser, "/trips/sea/delete").status_code == 200
        assert "tries again every hour" in nora.browser.post("/trips/sea/purge").text
        assert press(nora.browser, "/trips/hills/delete").status_code == 200
        assert "deleted for good" in nora.browser.post("/trips/hills/purge").text
        assert holding(tmp_path / "site", SAID) and holding(tmp_path / "site", OTHERS) == set()
        monkeypatch.setattr(store, "erase", erase)
        state.erasure.expire()
        assert holding(tmp_path / "site", SAID) == set()


@pytest.mark.parametrize("broken", ["the list of trips", "the trips themselves", "the list of accounts"])
def test_an_account_that_cannot_be_cleared_does_not_keep_other_people_waiting(boot, tmp_path, monkeypatch, broken):  # noqa: F811
    with boot() as client:
        nora, omar = Traveler(client, "nora"), Traveler(client, "omar")
        nora.make("sea", requirements=[SAID])
        for name in ("sea", "hills"):
            omar.make(name, requirements=[OTHERS])
        state = client.app.state
        where, name = {"the list of trips": (state.trip_workspace.index, "erase_users"),
                       "the trips themselves": (state.trip_workspace.store, "erase"),
                       "the list of accounts": (state.cloud_auth, "finish_erasing")}[broken]
        of_nora = (nora.user_id, state.trip_workspace.index.get(nora.user_id, "sea").ledger_key)
        real = getattr(where, name)

        def failing(what):
            if any(one in what for one in of_nora):
                raise OSError(SAID)
            return real(what)

        monkeypatch.setattr(where, name, failing)
        words = {"words": "delete my account"}
        assert "tries again every hour" in press(nora.browser, "/account/delete", **words).text
        assert "The trip was deleted" in press(omar.browser, "/trips/sea/delete").text
        assert "tries again every hour" not in press(omar.browser, "/account/delete", **words).text
        assert holding(tmp_path / "site", OTHERS, omar.user_id) == set() != holding(tmp_path / "site", nora.user_id)
        monkeypatch.setattr(where, name, real)
        state.erasure.expire()
        assert holding(tmp_path / "site", SAID, nora.user_id) == set()


@pytest.mark.parametrize("what", ["trip", "account"])
def test_a_deletion_whose_rest_cannot_be_looked_up_is_not_called_complete(boot, tmp_path, monkeypatch, what):  # noqa: F811
    with boot() as client:
        nora = Traveler(client, "nora")
        nora.make("sea", requirements=[SAID])
        state = client.app.state

        def unreadable():
            raise sqlite3.OperationalError(SAID)

        with monkeypatch.context() as patch:
            for where, name in ((state.cloud_auth, "erased_accounts"), (state.trip_workspace.index, "erased")):
                real, calls = getattr(where, name), []  # the list of trips is read once in the deletion itself
                patch.setattr(where, name, lambda real=real, calls=calls, name=name: (
                    real() if name == "erased" and not calls.append(1) and len(calls) == 1 else unreadable()))
            if what == "trip":
                assert press(nora.browser, "/trips/sea/delete").status_code == 200
                told = nora.browser.post("/trips/sea/purge")
                assert told.status_code == 200
            else:
                told = press(nora.browser, "/account/delete", words="delete my account")
                assert told.status_code == 200
        assert "tries again every hour until all is gone" in told.text
        state.erasure.expire()
        assert holding(tmp_path / "site", SAID) == set()


def test_the_server_waits_for_the_round_under_way_before_it_closes_the_databases(boot, monkeypatch):  # noqa: F811
    monkeypatch.setattr("tripwright.platform.erasure.HOUR_S", 0.05)
    begun, read = threading.Event(), []
    with boot() as client:
        erasure = client.app.state.erasure

        def slow():
            begun.set()
            time.sleep(0.5)
            read.append(erasure.auth.erased_accounts())

        erasure.on_expire[:] = [slow]
        assert begun.wait(20)
    assert read and read[-1] == []


def test_one_store_that_cannot_be_tidied_does_not_keep_the_others_from_it(boot):  # noqa: F811
    with boot() as client:
        erasure, tidied = client.app.state.erasure, []

        def broken():
            raise OSError(SAID)

        erasure.on_expire[:] = [broken, lambda: tidied.append(1)]
        erasure.expire()
        assert tidied == [1]


# --- an account ------------------------------------------------------------------------------------------------------


def test_a_deleted_account_is_in_no_table_and_no_file_with_everything_joined_into_it(site, claude, mails):  # noqa: F811
    base, directory, vendor, app = site
    nora, omar = Person(base, vendor, "Violetta"), Person(base, vendor, "Omar")
    omar.plan("sea", OTHERS)
    number, phone = 77123456, Browser(base)
    phone.post("/api/v1/auth/telegram", json={"init_data": telegram_launch(number, "Violetta Phone")})
    joined = phone.get("/api/v1/auth/me").json()["user"]["user_id"]
    assert phone.post("/trips/new", data={"title": "Lake", "start": "2030-05-01", "end": "2030-05-02", "requirements": SAID}).status_code == 200
    from_phone = App(base, "Phone App").connect(phone)
    nora.plan("sea", SAID)
    # Nora typed in a code of Omar's that he never confirmed, joined her two accounts, and has one more code waiting.
    omars = "".join(re.search(r'class="code">(\w{4}) (\w{4})<', omar.browser.post("/auth/link/new", data={"to": "telegram"}).text).groups())
    phone.post("/auth/link", data={"code": omars, "act": "claim"})
    code = "".join(re.search(r'class="code">(\w{4}) (\w{4})<', nora.browser.post("/auth/link/new", data={"to": "telegram"}).text).groups())
    phone.post("/auth/link", data={"code": code, "act": "claim"})
    nora.browser.post("/auth/link", data={"code": code, "act": "confirm"})
    nora.browser.post("/auth/link/new", data={"to": "wechat"})
    assert len(nora.trips()) == 2 and "sea" in nora.trips()
    claude.script = [answer(SWIM, say=SAID)]
    assert nora.browser.post("/api/v1/trips/sea/changes", json={"sentence": SAID}).status_code == 200
    address, adding = "wilhelmina@harbour.example", {"link": "1", "next": "/account"}
    nora.browser.post("/auth/email", data={"email": address, **adding})
    assert address in nora.browser.post("/auth/email/code", data={"code": mails.code_for(address), **adding}).text
    waiting = nora.app.approved_by(nora.browser)  # allowed, and not yet collected by the app
    own_token = app.state.cloud_auth.issue_access_token(nora.user_id, provider="telegram")
    ledger = ledger_of(site, nora, "sea")
    fill(directory, ledger, SAID)
    fill(directory, f"{nora.user_id}:first-trip", SAID)  # a lookup before the first message

    traces = (SAID, nora.user_id, joined, str(nora.account), str(number), "Violetta", "wilhelmina")
    before = holding(directory, *traces)
    nobodys = {path for path in {path for path, _ in tables(directory)} if {name for file, name in tables(directory) if file == path} <= NOBODYS.keys()}
    assert {path.name for path in directory.glob("*.sqlite")} - nobodys == before & {path.name for path in directory.iterdir()}
    unreached = {table for _, table in tables(directory)} - before - NOBODYS.keys() - {"auth_erased_users", "erased_trips"}
    assert not unreached, f"no row of the account in {unreached}: fill it here, or say in NOBODYS why it names nobody"
    kept = rows_of(directory, omar.user_id, OTHERS)

    page = nora.browser.get("/account/delete").text
    assert all(name in page for name in ("Sea", "Lake", "GitHub", "Email", "Telegram", "Chat App", "Phone App", "cannot be undone"))
    assert "/account/delete" in nora.browser.get("/account").text
    assert "/account/delete" not in nora.browser.get("/").text
    assert nora.delete_account("yes").status_code == 409 and len(nora.trips()) == 2

    done = nora.delete_account(" Delete my  account")
    assert done.url.path == "/account/deleted" and "Your account was deleted" in done.text
    assert holding(directory, *traces) == set()
    after = rows_of(directory, omar.user_id, OTHERS)
    code_of_omar = after["identities.sqlite", "auth_link_codes"][0]
    assert code_of_omar[:5] == kept["identities.sqlite", "auth_link_codes"][0][:5] and code_of_omar[5:] == (None, None)
    for key in ("identities.sqlite", "auth_link_codes"), ("usage.sqlite", "usage_days"):
        after.pop(key), kept.pop(key)
    assert after == kept

    # Neither browser, no app and no token opens anything any more.
    assert nora.browser.get("/api/v1/auth/me").status_code == phone.get("/api/v1/auth/me").status_code == 401
    assert nora.app.reads() == from_phone.reads() == nora.app.reads(own_token) == 401
    assert nora.app.refreshed().status_code == from_phone.refreshed().status_code == nora.app.redeem(waiting).status_code == 400
    assert omar.app.reads() == 200 and omar.app.refreshed().status_code == 200

    # The same people are strangers now, and to each other.
    gone = nora.user_id
    nora.sign_in()
    phone.post("/api/v1/auth/telegram", json={"init_data": telegram_launch(number, "Violetta Phone")})
    assert len({gone, joined, nora.user_id, phone.get("/api/v1/auth/me").json()["user"]["user_id"]}) == 4
    assert nora.trips() == set() == {trip["trip_id"] for trip in phone.get("/api/v1/trips").json()["trips"]}


def test_what_an_account_spent_goes_with_it_also_when_the_model_was_switched_off_since(boot, tmp_path, monkeypatch, claude):  # noqa: F811
    with boot() as client:
        nora = Traveler(client, "nora")
        nora.save(nora.call("turn", {"text": SAID}), plan_of("sea", "Sea"))
        claude.script = [answer(SWIM)]
        assert nora.browser.post("/api/v1/trips/sea/changes", json={"sentence": "Swim after the walk"}).status_code == 200
        assert "spend.sqlite" in holding(tmp_path / "site", nora.user_id)
    monkeypatch.delenv("TRIPWRIGHT_ANTHROPIC_API_KEY")
    with boot() as client:
        press(Traveler(client, "nora").browser, "/account/delete", words="delete my account")
        assert holding(tmp_path / "site", nora.user_id) == set()


# --- only one's own --------------------------------------------------------------------------------------------------


def test_nobody_else_can_delete(site):
    base, _, vendor, _ = site
    nora, omar = Person(base, vendor, "Nora"), Person(base, vendor, "Omar")
    nora.plan("sea", SAID)
    trip = dict(re.findall(r'type="hidden" name="([^"]+)" value="([^"]*)"', nora.browser.get("/trips/sea/delete").text))
    account = {"account": nora.user_id, "words": "delete my account"}
    html = {"Accept": "text/html"}

    assert omar.browser.get("/trips/sea/delete").status_code == omar.browser.post("/trips/sea/delete", data=trip).status_code == 404
    assert omar.browser.post("/account/delete", data=account).status_code == 409  # a page of hers, his session
    stranger = Browser(base)
    for address, fields in (("/trips/sea/delete", trip), ("/account/delete", account)):
        assert stranger.post(address, data=fields).url.path == "/auth/login"
        for origin in ({"Origin": "https://evil.example"}, {"Origin": "null"}, {"Origin": base, "Sec-Fetch-Site": "cross-site"}):
            assert nora.browser.post(address, data=fields, headers={**html, **origin}).status_code == 403
        silent = nora.browser.build_request("POST", address, data=fields)
        silent.headers["Origin"] = ""
        assert nora.browser.send(silent).status_code == 403
        for browser in (nora.app.http, nora.browser):  # an app with its token, also with her cookies beside it
            refused = browser.post(address, data=fields, headers={"Authorization": f"Bearer {nora.app.access}"})
            assert refused.status_code == 403 and refused.json()["error"] == "account_session_required"
        nora.browser.get(address)  # a link that is merely opened
    assert "delete" not in json.dumps([tool["name"] for tool in nora.app.http.post(
        "/mcp", headers={"Authorization": f"Bearer {nora.app.access}", "Accept": "application/json, text/event-stream"},
        json={"jsonrpc": "2.0", "id": 1, "method": "tools/list", "params": {}}).json()["result"]["tools"]])
    assert nora.trips() == {"sea"} and nora.app.reads() == 200


# --- what is still running -------------------------------------------------------------------------------------------


@pytest.mark.parametrize("what", ["trip", "account"])
def test_work_under_way_writes_nothing_back(boot, tmp_path, claude, what):  # noqa: F811
    with boot() as client:
        nora = Traveler(client, "nora")
        nora.save(nora.call("turn", {"text": SAID}), plan_of("sea", "Sea", text=SAID))
        workspace, auth = client.app.state.trip_workspace, client.app.state.cloud_auth
        record = workspace.index.get(nora.user_id, "sea")
        at_work, go_on = threading.Event(), threading.Event()

        def lookup(owner: str, payload: dict) -> dict:
            at_work.set()
            assert go_on.wait(20)
            workspace.store.put("evidence", owner, {"id": "E-late", "text": SAID})
            return {"text": SAID}

        def model() -> dict:
            if what == "trip":
                press(nora.browser, "/trips/sea/delete")
                nora.browser.post("/trips/sea/purge")
            else:
                press(nora.browser, "/account/delete", words="delete my account")
            return answer(SWIM, say=SAID)

        workspace.service.jobs.handlers["slow"] = lookup
        workspace.service.jobs.enqueue(record.ledger_key, "slow", {"text": SAID}, 1, "k")
        assert at_work.wait(20)
        claude.script = [model]
        asked = nora.browser.post("/api/v1/trips/sea/changes", json={"sentence": SAID})  # deleted while the model answers
        assert asked.status_code == 404, asked.text
        go_on.set()
        deadline = time.monotonic() + 20
        while workspace.service.jobs.active and time.monotonic() < deadline:
            time.sleep(0.05)
        time.sleep(0.5)

        workspace.index.settle(nora.user_id, "late", record)  # a tool call that had already found its trip
        with pytest.raises(ValueError, match="deleted"):
            workspace.service.turn(record.ledger_key, SAID)
        words = [SAID, record.ledger_key]
        if what == "account":
            words.append(nora.user_id)
            with pytest.raises(ValueError, match="deleted"):
                workspace.index.open(nora.user_id, "late")
            assert auth.get_user(nora.user_id) is None
        assert holding(tmp_path / "site", *words) == set()


# --- the power goes out ----------------------------------------------------------------------------------------------


class PowerCut(sqlite3.OperationalError):
    pass


class Power:
    """Counts the statements that write, and fails from the chosen one on, as if the machine had stopped there."""

    def __init__(self) -> None:
        self.left: int | None = None
        self.used = 0

    def spend(self, sql: str) -> None:
        if self.left is not None and sql.split(None, 1)[0].upper() not in ("SELECT",):
            if self.used >= self.left:
                raise PowerCut("no power")
            self.used += 1


def powered(power: Power, opened: list) -> object:
    class Cursor(sqlite3.Cursor):
        def execute(self, sql, *args):
            power.spend(sql)
            return super().execute(sql, *args)

        def executemany(self, sql, *args):
            power.spend(sql)
            return super().executemany(sql, *args)

    class Connection(sqlite3.Connection):
        def cursor(self, factory=Cursor):
            return super().cursor(factory)

        def execute(self, sql, *args):
            return self.cursor().execute(sql, *args)

        def executemany(self, sql, *args):
            return self.cursor().executemany(sql, *args)

        def commit(self):
            power.spend("COMMIT")
            super().commit()

    real = sqlite3.connect

    def connect(*args, **kwargs):
        opened.append(real(*args, **{**kwargs, "factory": Connection}))
        return opened[-1]

    return connect


@pytest.mark.parametrize("what", ["trip", "account"])
def test_a_power_cut_at_any_statement_leaves_all_or_nothing(boot, tmp_path, monkeypatch, gemini, what):  # noqa: F811
    monkeypatch.setenv("TRIPWRIGHT_PLANNER", "0")  # no place-finder thread while the test closes every database abruptly
    ready = tmp_path / "site"
    with boot() as client:
        nora, omar = Traveler(client, "violetta"), Traveler(client, "omar")
        for who, text in ((nora, SAID), (omar, OTHERS)):
            who.save(who.call("turn", {"text": text}), plan_of("sea", "Sea", text=text))
            who.make("hills", requirements=[text])
            assert who.browser.post("/api/v1/copy-bridge/sea/import", json={"raw_text": f"- {text}"}).status_code == 201
            send(who, gemini.draw(text), f"{text}.png"), settled(who)
        ledger = client.app.state.trip_workspace.index.get(nora.user_id, "sea").ledger_key
        if what == "trip":
            assert press(nora.browser, "/trips/sea/delete").status_code == 200  # soft-delete first; purge is the physical erase
        cookies = dict(nora.browser.cookies)
    monkeypatch.setenv("TRIPWRIGHT_GUIDES", "0")  # nothing may be using a database when its connection is cut
    untouched = tables(ready)
    of_omar = rows_of(ready, omar.user_id, OTHERS)
    words = [ledger] if what == "trip" else [SAID, nora.user_id, "violetta", "Violetta"]
    address, typed = ("/trips/sea/purge", {}) if what == "trip" else ("/account/delete", {"words": "delete my account"})
    step, outcomes = 0, []
    while True:
        directory = tmp_path / f"{what}-{step}"
        shutil.copytree(ready, directory)
        monkeypatch.setenv("TRIPWRIGHT_DATA_DIR", str(directory))
        power, opened = Power(), []
        with monkeypatch.context() as patch:
            patch.setattr(sqlite3, "connect", powered(power, opened))
            client = boot()
            client.__enter__()
            try:
                client.app.state.trip_workspace.service.jobs.stop()  # its own writes would move the count
                client.cookies.update(cookies)
                if what == "trip":
                    fields = {}
                else:
                    page = client.get(address, headers={"Origin": ORIGIN})
                    fields = dict(re.findall(r'type="hidden" name="([^"]+)" value="([^"]*)"', page.text))
                power.left = step
                try:
                    client.post(address, data={**fields, **typed}, headers={"Origin": ORIGIN}, follow_redirects=False)
                except PowerCut:
                    pass
                complete = power.used < step
            finally:
                for connection in opened:
                    sqlite3.Connection.close(connection)
                try:
                    client.__exit__(None, None, None)
                except Exception:
                    pass
        with boot() as client:  # the machine is back
            client.cookies.update(cookies)
            account = client.get("/api/v1/auth/me").status_code
            left = {trip["trip_id"] for trip in client.get("/api/v1/trips").json()["trips"]} if account == 200 else set()
        now, still = tables(directory), holding(directory, *words)
        if what == "trip":
            if still:
                assert {key: rows for key, rows in now.items() if key[1] != "usage_days"} == {
                    key: rows for key, rows in untouched.items() if key[1] != "usage_days"}, step
            assert not now["trips_index.sqlite", "erased_trips"], step
            # sea was already soft-deleted: after a purge power cut it never comes back in the active list
            assert account == 200 and left == {"hills"}, step
            assert rows_of(directory, omar.user_id, OTHERS) == of_omar, step
            assert not now["identities.sqlite", "auth_erased_users"]
        elif still:
            assert account == 200 and left == {"sea", "hills"}, (step, still)
            assert {key: rows for key, rows in now.items() if key[1] != "usage_days"} == {
                key: rows for key, rows in untouched.items() if key[1] != "usage_days"}, step
            assert not now["trips_index.sqlite", "erased_trips"] and not now["identities.sqlite", "auth_erased_users"]
        else:
            assert (account, left) == (401, set()), step
            assert rows_of(directory, omar.user_id, OTHERS) == of_omar, step
            assert not now["trips_index.sqlite", "erased_trips"] and not now["identities.sqlite", "auth_erased_users"]
        outcomes.append(bool(still))
        shutil.rmtree(directory)
        if complete:
            break
        step += 1
    print(what, "statements:", step, "of which left everything:", sum(outcomes))
    assert outcomes[0] and not outcomes[-1] and outcomes == sorted(outcomes, reverse=True)
