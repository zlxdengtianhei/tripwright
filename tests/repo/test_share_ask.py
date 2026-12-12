"""A trip gets a public page only after the user's yes (the user, 2026-12-12: 默认不部署，在行程确认或网页回答完成后，
由 Agent 主动询问用户是否部署并告知风险). A real service on a fictional trip; the public repository is a local bare one."""
from __future__ import annotations

import subprocess
import time
from copy import deepcopy

import pytest

from repo_fixtures import BY_HAND, TRIP, Writer, git, new_repository, page_answer, plan, seeded
from tripwright.repo import layout
from tripwright.site.publish import connect


@pytest.fixture
def connected(tmp_path):
    """A saved fictional trip, then a public repository connected: what an existing deployment has after this change."""
    writer = Writer(new_repository(tmp_path / "trip"))
    seeded(writer)
    bare = tmp_path / "public.git"
    subprocess.run(["git", "init", "-q", "--bare", "-b", "main", str(bare)], check=True)
    connect(tmp_path / "data", str(bare))
    writer.service.committer.publisher.data_dir = tmp_path / "data"
    writer.service.committer.publisher.quiet = 0.05
    try:
        yield writer, bare
    finally:
        writer.service.committer.stop()
        writer.close()


def change(writer, key, title):
    content = deepcopy(writer.service.versions.current(writer.owner)["plan"])
    content["title"] = title
    opened = writer.turn("Change the fictional plan.", key)
    receipt = writer.commit(writer.propose(opened, key, plan=content), key, accept_unverified=True)
    writer.service.committer.flush()
    return receipt


def settle(writer, status, *, version=None, wait=8.0) -> dict:
    deadline = time.monotonic() + wait
    record = None
    while time.monotonic() < deadline:
        try:
            record = writer.store.get("share", writer.owner, TRIP)
            if record.get("status") == status and (version is None or record.get("plan_version") == version):
                return record
        except ValueError:
            pass
        time.sleep(0.05)
    raise AssertionError(f"no {status} record: {record}")


def pages(bare) -> list[str]:
    listed = subprocess.run(["git", "-C", str(bare), "ls-tree", "-r", "--name-only", "main"], capture_output=True, text=True, check=True)
    return [name for name in listed.stdout.split() if "/" in name]


def asked(turn) -> list[str]:
    return [question["id"] for question in turn["ask"]]


def test_a_first_plan_publishes_nothing_and_its_receipt_asks_once_with_what_goes_public(tmp_path):
    writer = Writer(new_repository(tmp_path / "trip"))
    bare = tmp_path / "public.git"
    subprocess.run(["git", "init", "-q", "--bare", "-b", "main", str(bare)], check=True)
    connect(tmp_path / "data", str(bare))
    writer.service.committer.publisher.data_dir = tmp_path / "data"
    writer.service.committer.publisher.quiet = 0.05
    try:
        first_plan_asks(writer, bare)
    finally:
        writer.service.committer.stop()
        writer.close()


def first_plan_asks(writer, bare):
    receipt = seeded(writer)  # the first plan of the trip, saved while a public repository is connected
    question = receipt["tell_user"]["share_page"]
    say = receipt["tell_user"]["say"]
    assert question["id"] == "share_page" and question["record"]["items"][0]["key"] == "share_page"
    for words in ("public GitHub repository", "addresses", "names of the people", "anyone", "without an answer nothing is published",
                  "card numbers"):
        assert words in say, words
    assert "the page is being updated" not in say  # no page is being updated: the user has not said yes
    settle(writer, "unconfirmed", version=receipt["id"])
    time.sleep(0.3)
    assert pages(bare) == []
    assert "share_page" not in asked(writer.turn("Anything else for tomorrow?", "after"))  # asked once
    assert not (writer.root / "trips" / TRIP / "share.yaml").exists()


def test_a_trip_saved_before_the_connection_is_asked_in_the_next_turn_once(connected):
    writer, bare = connected
    turn = writer.turn("What do we do tomorrow?", "ask")
    [question] = [entry for entry in turn["ask"] if entry["id"] == "share_page"]
    assert "public GitHub repository" in question["say"] and question["default"].startswith("The user did not answer")
    assert "user's own words" in question["then"]
    assert "share_page" not in asked(writer.turn("And the day after?", "again"))


def test_yes_publishes_the_plan_in_full_and_later_versions_update_it(connected):
    writer, bare = connected
    change(writer, "first", "Before the yes")
    page_answer(writer)
    record = settle(writer, "published")
    settings = layout.parse("share.yaml", (writer.root / "trips" / TRIP / "share.yaml").read_text())
    assert settings["publish"] is True and settings["path"] == record["path"]
    home = subprocess.run(["git", "-C", str(bare), "show", f"main:{record['path']}/index.html"], capture_output=True, text=True, check=True).stdout
    person = plan()["people"][0]["name"]
    assert "Before the yes" in home
    assert any(person in subprocess.run(["git", "-C", str(bare), "show", f"main:{name}"], capture_output=True, text=True).stdout
               for name in pages(bare))  # names as the plan has them
    receipt = change(writer, "second", "After the yes")
    assert "the page is being updated" in receipt["tell_user"]["say"] and "share_page" not in receipt["tell_user"]
    settle(writer, "published", version=receipt["id"])
    home = subprocess.run(["git", "-C", str(bare), "show", f"main:{record['path']}/index.html"], capture_output=True, text=True, check=True).stdout
    assert "After the yes" in home


def test_an_agents_own_inference_publishes_nothing(connected):
    writer, bare = connected
    page_answer(writer, basis="agent_inference")
    change(writer, "first", "Not the user's yes")
    settle(writer, "unconfirmed")
    time.sleep(0.3)
    assert pages(bare) == []


def test_no_leaves_it_unpublished_and_off_takes_a_page_down(connected):
    writer, bare = connected
    page_answer(writer, "no-1", "no")
    settle(writer, "declined")
    assert layout.parse("share.yaml", (writer.root / "trips" / TRIP / "share.yaml").read_text()) == {"publish": False}
    assert pages(bare) == []
    page_answer(writer, "yes-1", "on")
    settle(writer, "published")
    assert pages(bare)
    page_answer(writer, "off-1", "off")
    settle(writer, "off")
    assert pages(bare) == []


def test_a_page_from_before_stays_as_it_was_and_the_question_names_it(connected):
    writer, bare = connected
    # what an older deployment left: share.yaml with the page's path and no answer, and the page online
    folder = writer.root / "trips" / TRIP
    (folder / "share.yaml").write_text(layout.dump(dict(publish=True)), encoding="utf-8")
    git(writer.root, *BY_HAND, "add", "trips")
    git(writer.root, *BY_HAND, "commit", "-q", "-m", "an older deployment's page")
    writer.service.committer.flush()
    change(writer, "old", "The version online")
    online = settle(writer, "published")
    (folder / "share.yaml").write_text(layout.dump(dict(path=online["path"])), encoding="utf-8")
    git(writer.root, *BY_HAND, "commit", "-qam", "share.yaml as an older deployment wrote it")
    writer.service.committer.flush()
    writer.store.put("share", writer.owner, dict(writer.store.get("share", writer.owner, TRIP), asked=None))

    [question] = [entry for entry in writer.turn("Is the page still up?", "kept")["ask"] if entry["id"] == "share_page"]
    assert online["path"] in question["say"] and "not updated" in question["say"] and "stays as it was" in question["default"]
    receipt = change(writer, "new", "Not online until the user says so")
    record = settle(writer, "kept", version=receipt["id"])
    assert record["path"] == online["path"]
    home = subprocess.run(["git", "-C", str(bare), "show", f"main:{online['path']}/index.html"], capture_output=True, text=True, check=True).stdout
    assert "The version online" in home and "Not online until the user says so" not in home
