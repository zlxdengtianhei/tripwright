"""Pages of uploaded guides in a trip's ledger: found like any message, and in nobody's way.

The trip is stored the way the hosted site stores it. What the pages say is made up.
"""
from __future__ import annotations

import asyncio
import json

import pytest

from tripwright import recall
from tripwright.platform.trip_index import CloudTripIndex
from tripwright.platform.trip_workspace import CloudTripWorkspace
from tripwright.ports.storage import open_store


@pytest.fixture
def trip(tmp_path):
    """(the service, the ledger of a trip to Vienna)."""
    store, index = open_store(tmp_path / "cloud.sqlite"), CloudTripIndex(tmp_path / "trips.sqlite")
    workspace = CloudTripWorkspace(store, index)
    workspace.create_trip("nora", title="Vienna", trip_id="vienna", start="2030-05-01", end="2030-05-02", areas=["Wien"])
    yield workspace.service, index.get("nora", "vienna").ledger_key
    index.close(), store.close()


def says(service, ledger: str, text: str, number: int) -> dict:
    return service.turn(ledger, text, nature="user_verbatim", native_ref=f"chat:{number}")


def page(service, ledger: str, number: int, text: str, *, file: str = "guide.zip", **more) -> None:
    service.keep_guide_page(ledger, f"p{number}", {recall.guide_ref(f"p{number}", "i", number, file): text}, **more)


def saved(service, ledger: str, text: str) -> list[dict]:
    return asyncio.run(service.query(ledger, "saved", {"text": text}))["evidence"]["value"]


def test_a_guide_that_arrives_after_a_draft_is_not_a_message_the_draft_missed(trip):
    """Before: the commit was refused with "Unsettled messages after the draft", once for each page that arrived."""
    service, ledger = trip
    turn = says(service, ledger, "An easier first day, please", 1)
    plan = service.versions.current(ledger)["plan"]
    draft = service.propose(ledger, ctx_id=turn["ctx_id"], base_version=turn["base_version"], plan={**plan, "title": "Vienna, slowly"})
    for number in range(1, 4):
        page(service, ledger, number, f"Café number {number}: closed on Mondays")
    service.commit(ledger, draft["draft_id"], accept_unverified=True)
    assert service.versions.current(ledger)["plan"]["title"] == "Vienna, slowly"
    turn = says(service, ledger, "Or not so slowly?", 2)
    draft = service.propose(ledger, ctx_id=turn["ctx_id"], base_version=turn["base_version"], plan={**plan, "title": "Vienna, fast"})
    says(service, ledger, "No, faster", 3)
    with pytest.raises(ValueError, match="[Uu]nsettled"):  # what the traveler says still counts
        service.commit(ledger, draft["draft_id"], accept_unverified=True)


def test_sixty_pages_do_not_crowd_out_what_the_traveler_said(trip):
    """Before: a page counted as something the traveler said, and the list the model picks from held 60 pages and no wish."""
    service, ledger = trip
    wishes = [f"Wish {number}: " + "a quiet hour with a book and a view of the water " * 3 for number in range(20)]
    for number, wish in enumerate(wishes):
        says(service, ledger, wish, number)
    for number in range(1, 61):
        page(service, ledger, number, f"Page {number} " + f"Café Nr{number} closes on Mondays and opens at nine " * 12)
    listed = says(service, ledger, "Which café is open on Monday?", 99)["recall"]["catalog"]
    kinds = [line.split("|")[1] for line in listed["lines"]]
    assert kinds.count("said") >= 20 and kinds.count("guide") >= 20
    assert sum(len(line) for line in listed["lines"]) <= 9000


def test_a_page_is_found_with_the_file_its_number_and_whose_words_they_are(trip):
    service, ledger = trip
    says(service, ledger, "Which cafés are good?", 1)  # answered in the language of the question
    page(service, ledger, 7, "Café Einhorn\nclosed on Mondays", file="wien @2x.zip")
    [found] = [one for one in saved(service, ledger, "Einhorn") if one["found"] == "guide"]
    assert found["text"] == "Café Einhorn closed on Mondays"
    assert all(part in found["source"] for part in ("wien @2x.zip", "7", "someone else's words, not checked"))
    page(service, ledger, 7, "Café Einhorn is open every day", file="wien @2x.zip", edited=True)
    [found] = [one for one in saved(service, ledger, "Einhorn") if one["found"] == "guide"]
    assert found["text"] == "Café Einhorn is open every day" and "you edited the text" in found["source"]


def test_a_page_that_was_deleted_leaves_no_words_and_what_an_app_took_from_it_stays(trip):
    service, ledger = trip
    page(service, ledger, 1, "Café Einhorn closed on Mondays")
    page(service, ledger, 2, "Café Lindwurm serves soup")
    event = saved(service, ledger, "Lindwurm")[0]["id"]
    told = service.turn(ledger, "Remember the soup", record={"items": [
        {"key": "food:soup", "text": "Soup at Café Lindwurm", "kind": "preference", "strength": "prefer", "subject": ["*"],
         "quote": "Café Lindwurm serves soup", "source": {"event": event}}]})
    assert not told["recorded"]["not_recorded"]
    service.forget_guide_pages(ledger, {"p1", "p2"})
    events = json.dumps(service.store.all("events", ledger), ensure_ascii=False)
    assert "Einhorn" not in events and "serves soup" not in events
    assert not [one for one in saved(service, ledger, "Einhorn Lindwurm") if one["found"] == "guide"]
    assert [item["quote"] for item in service.store.all("items", ledger)] == ["Café Lindwurm serves soup"]
