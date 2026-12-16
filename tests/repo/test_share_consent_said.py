"""A recorded answer about the public page that does not count is said where the host and the operator look (a real
host, 2026-12-16: the user said yes to a public page, the host recorded share_page=on without the turn's speaker, the
yes did not count, nothing was published, and neither the turn's receipt nor `share connect` said why; the host found
it by reading the code). share_page counts only from the user's own words with a speaker of the trip (publish.answer),
the same rule save_mode has, so the same not-in-effect check now holds for both. A real service on a fictional trip;
the public repository is a local bare one."""
from __future__ import annotations

import subprocess

import pytest

from repo_fixtures import Writer, new_repository, seeded
from test_share_ask import change, pages, settle
from tripwright.site import publish as share_publish

WORDS = "Yes, put this trip on a public page"


@pytest.fixture
def connected(tmp_path):
    writer = Writer(new_repository(tmp_path / "trip"))
    seeded(writer)
    bare = tmp_path / "public.git"
    subprocess.run(["git", "init", "-q", "--bare", "-b", "main", str(bare)], check=True)
    share_publish.connect(tmp_path / "data", str(bare))
    writer.service.committer.publisher.data_dir = tmp_path / "data"
    writer.service.committer.publisher.quiet = 0.05
    try:
        yield writer, bare, tmp_path / "data"
    finally:
        writer.service.committer.stop()
        writer.close()


def answer(writer, key, *, value="on", speaker="from-plan", basis="user_explicit"):
    if speaker == "from-plan":
        speaker = writer.service.versions.current(writer.owner)["plan"]["people"][0]["id"]
    turn = writer.turn(WORDS + ".", key, speaker=speaker, record=dict(items=[dict(
        kind="setting", key="share_page", value=value, subject=["*"], strength="prefer", quote=WORDS, text=WORDS,
        source={"event": "this", "basis": basis})]))
    writer.service.committer.flush()
    return turn


def not_in_effect(turn) -> list[dict]:
    return [entry for entry in turn["recorded"].get("not_in_effect", []) if entry["key"] == "share_page"]


def test_a_yes_without_the_speaker_is_said_in_the_turn_receipt_with_how_to_record_it_again(connected):
    writer, bare, _ = connected
    change(writer, "first", "Before the yes")
    turn = answer(writer, "yes-no-speaker", speaker=None)
    [entry] = not_in_effect(turn)
    assert "no speaker who is a person of the trip" in entry["why"]
    assert "share_page" in entry["how"] and "with the turn's speaker" in entry["how"]
    settle(writer, "unconfirmed")
    assert pages(bare) == []


def test_a_yes_from_the_agents_own_inference_is_said_in_the_turn_receipt(connected):
    writer, _, _ = connected
    change(writer, "first", "Before the yes")
    [entry] = not_in_effect(answer(writer, "yes-inferred", basis="agent_inference"))
    assert "agent's inference" in entry["why"]


def test_a_share_page_value_the_service_cannot_read_is_said(connected):
    writer, _, _ = connected
    change(writer, "first", "Before the yes")
    [entry] = not_in_effect(answer(writer, "yes-maybe", value="maybe"))
    assert "on, no or off" in entry["why"]


def test_a_yes_with_the_speaker_says_nothing_and_publishes(connected):
    writer, bare, _ = connected
    change(writer, "first", "Before the yes")
    assert not_in_effect(answer(writer, "yes-ok")) == []
    settle(writer, "published")
    assert pages(bare)


def test_share_connect_names_a_recorded_yes_that_does_not_count_and_why(connected):
    """The operator's `share connect` lists a trip without the user's yes; when a yes was recorded but does not count,
    the outcome carries it with why, instead of only "waiting for the user's yes"."""
    writer, _, data = connected
    change(writer, "first", "Before the yes")
    answer(writer, "yes-no-speaker", speaker=None)
    settle(writer, "unconfirmed")
    [outcome] = share_publish.republish(writer.root, data_dir=data, owner=writer.owner, store=writer.store)
    assert outcome["status"] == "unconfirmed"
    [uncounted] = outcome["uncounted"]
    assert uncounted["key"] == "share_page" and "no speaker who is a person of the trip" in uncounted["why"]


def test_share_connect_without_any_recorded_answer_carries_no_uncounted_list(connected):
    writer, _, data = connected
    change(writer, "first", "Before the yes")
    [outcome] = share_publish.republish(writer.root, data_dir=data, owner=writer.owner, store=writer.store)
    assert outcome["status"] == "unconfirmed" and "uncounted" not in outcome


def test_the_share_connect_command_prints_why_a_recorded_answer_does_not_count(tmp_path, capsys, monkeypatch):
    """What the operator reads: the answer's id, why it does not count and how to record it again, in place of
    "waiting for the user's yes"; the trip still counts among those without the user's yes."""
    from tripwright.cli import main

    data = tmp_path / "data"
    (data / "tenants" / "personal" / "mirror" / ".git").mkdir(parents=True)
    monkeypatch.setenv("TRIPWRIGHT_DATA_DIR", str(data))
    monkeypatch.setattr(share_publish, "connect", lambda *arguments, **named: "Connected.")
    monkeypatch.setattr(share_publish, "republish", lambda *arguments, **named: [dict(
        trip="trip-2027-07-example", status="unconfirmed", url=None,
        uncounted=[dict(id="I-1", key="share_page", why="the message it cites has no speaker", how="Record it again.")])])
    assert main(["share", "connect", "git@example.invalid:pages.git"]) == 0
    out = capsys.readouterr().out
    assert ("trip-2027-07-example: not published — the recorded answer I-1 does not count: "
            "the message it cites has no speaker. Record it again.") in out
    assert "waiting for the user's yes" not in out and "1 without the user's yes" in out


def test_a_trip_that_is_not_the_current_one_carries_no_uncounted_list(connected, monkeypatch):
    """The ledger's answers are the current trip's; `share connect` goes over every trip, so another trip must not
    show the current trip's answer as its own."""
    writer, _, data = connected
    change(writer, "first", "Before the yes")
    answer(writer, "yes-no-speaker", speaker=None)
    settle(writer, "unconfirmed")
    monkeypatch.setattr(share_publish, "_current_trip", lambda *arguments, **named: "trip-2027-08-another")
    [outcome] = share_publish.republish(writer.root, data_dir=data, owner=writer.owner, store=writer.store)
    assert outcome["status"] == "unconfirmed" and "uncounted" not in outcome
