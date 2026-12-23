"""Pages live in the trip repository like the rest of the trip: written in the commit of the version that made them,
read back from a new clone, taken back with that version, and never lost when the index is rebuilt."""
from __future__ import annotations

import json
from copy import deepcopy

import pytest

from repo_fixtures import BY_HAND, TRIP, Writer, bare, by_id, clone, git, new_repository, plan, seeded
from tripwright import canvases
from tripwright.genui.bridge import handle_commit, handle_propose, handle_state

FOLDER = f"trips/{TRIP}/pages"


def page(slug: str, body: str, **fields) -> dict:
    return dict(dict(slug=slug, kind="topic", title="Climbing halls", summary="Halls near the stay",
                     blocks=[dict(type="markdown_note", title="Halls", body=body)]), **fields)


def save(writer: Writer, key: str, *pages: dict, flush: bool = True, **arguments) -> dict:
    turn = writer.turn(f"Change the pages: {key}.", key)
    draft = handle_propose(writer.service, writer.owner, ctx_id=turn["ctx_id"], base_version=turn["base_version"],
                           idempotency_key=key, canvases=list(pages), **arguments)
    version = handle_commit(writer.service, writer.owner, draft["draft_id"], key, accept_unverified=True)
    if flush:
        writer.service.committer.flush()
    return version


def undo(writer: Writer, number: int, key: str) -> None:
    turn = writer.turn(f"Back to version {number}.", key)
    handle_propose(writer.service, writer.owner, ctx_id=turn["ctx_id"], restore_version=number, idempotency_key=key)
    writer.service.committer.flush()


def renamed(writer: Writer, title: str) -> dict:
    day = deepcopy(writer.service.versions.current(writer.owner)["plan"]["days"][0])
    return dict(day, title=title)


def shown(writer: Writer) -> dict[str, str]:
    """Slug → text of every page of the trip on show, as the host and the publisher read them."""
    rows = [row for row in canvases.live(writer.store.all("canvases", writer.owner)) if row["status"] == "active" and row["trip_id"] == TRIP]
    assert {entry["slug"] for entry in handle_state(writer.service, writer.owner, "canvases")["subpages"]} == {row["slug"] for row in rows}
    return {row["slug"]: next(body for body in ("One hall", "Two halls") if body in json.dumps(row["spec"])) for row in rows}


def saved_pages(writer: Writer) -> dict:
    return {row["id"]: row for row in writer.store.all("canvases", writer.owner) if canvases.kind_of(row) in ("live", "history")}


@pytest.fixture
def opened():
    writers = []

    def open_(root) -> Writer:
        writers.append(Writer(root))
        return writers[-1]

    yield open_
    for writer in writers:
        writer.close()


@pytest.fixture
def remote(tmp_path):
    return bare(tmp_path / "remote.git")


@pytest.fixture
def writer(tmp_path, remote, opened):
    first = opened(new_repository(tmp_path / "server", remote=remote))
    seeded(first)
    return first


def test_a_page_is_in_the_commit_of_its_version_and_in_a_new_clone(tmp_path, writer, remote, opened):
    save(writer, "halls", page("climbing", "One hall"), days=[renamed(writer, "Climbing day")])
    changed = git(remote, "show", "--format=%(trailers:key=Tripwright-Version,valueonly)", "--name-only", "main").split()
    assert changed[0] == writer.service.versions.current("local")["id"]
    day = writer.service.versions.current("local")["plan"]["days"][0]["date"]
    assert f"{FOLDER}/climbing/2.json" in changed and f"trips/{TRIP}/plan/days/{day}.yaml" in changed
    second = opened(clone(remote, tmp_path / "new-server"))
    assert shown(second) == {"climbing": "One hall"}
    assert saved_pages(second) == saved_pages(writer)


def test_the_page_is_there_when_the_commit_waits_for_git(writer, remote):
    writer.service.commit_wait = 5
    save(writer, "halls", page("climbing", "One hall"), flush=False)
    assert f"{FOLDER}/climbing/2.json" in git(remote, "ls-tree", "-r", "--name-only", "main").splitlines()


def test_undo_in_a_new_clone_brings_back_each_page_as_it_was(tmp_path, writer, remote, opened):
    save(writer, "one", page("climbing", "One hall"))
    save(writer, "two", page("climbing", "Two halls"), page("budget", "One hall"))
    save(writer, "gone", dict(slug="climbing", delete=True))
    second = opened(clone(remote, tmp_path / "new-server"))
    assert shown(second) == {"budget": "One hall"}
    undo(second, 3, "to-three")
    assert shown(second) == {"climbing": "Two halls", "budget": "One hall"}
    undo(second, 2, "to-two")
    assert shown(second) == {"climbing": "One hall"}
    undo(second, 1, "to-one")
    assert shown(second) == {}
    undo(second, 5, "forward")
    assert shown(second) == {"climbing": "Two halls", "budget": "One hall"}
    third = opened(clone(remote, tmp_path / "another-server"))
    assert shown(third) == shown(second) and saved_pages(third) == saved_pages(second)


def test_reverting_the_commit_in_git_takes_the_page_back(tmp_path, writer, remote, opened):
    save(writer, "one", page("climbing", "One hall"))
    save(writer, "two", page("climbing", "Two halls"), days=[renamed(writer, "Climbing day")])
    hand = clone(remote, tmp_path / "hand")
    git(hand, *BY_HAND, "revert", "--no-edit", "HEAD")
    git(hand, "push", "-q", "origin", "main")
    writer.service.committer.sync()
    fresh = opened(clone(remote, tmp_path / "new-server"))
    for current in (writer, fresh):
        assert shown(current) == {"climbing": "One hall"} and current.service.versions.current("local")["number"] == 2
        assert current.service.versions.current("local")["plan"]["days"][0]["title"] != "Climbing day"


def test_two_versions_in_one_push_each_carry_their_own_pages(writer, remote):
    save(writer, "one", page("climbing", "One hall"), flush=False)
    save(writer, "two", page("climbing", "Two halls"), page("budget", "One hall"), flush=False)
    writer.service.committer.flush()

    def held(rev: str) -> list[str]:
        return [path for path in git(remote, "ls-tree", "-r", "--name-only", rev).splitlines() if path.startswith(FOLDER)]

    assert held("main~1") == [f"{FOLDER}/climbing/2.json"]
    assert held("main") == [f"{FOLDER}/budget/3.json", f"{FOLDER}/climbing/2.json", f"{FOLDER}/climbing/3.json"]


def test_a_page_saved_while_another_copy_pushed_is_redone_on_the_new_head(tmp_path, writer, remote, opened):
    phone = opened(clone(remote, tmp_path / "phone"))
    save(phone, "budget", page("budget", "Two halls"))
    save(writer, "halls", page("climbing", "One hall"))
    assert shown(writer) == {"climbing": "One hall", "budget": "Two halls"}
    assert writer.service.versions.current("local")["number"] == 3
    phone.service.committer.sync()
    assert shown(phone) == shown(writer) and saved_pages(phone) == saved_pages(writer)


def test_a_page_does_not_stay_when_its_version_is_refused_on_the_new_head(tmp_path, writer, remote, opened):
    phone = opened(clone(remote, tmp_path / "phone"))
    save(phone, "title", days=[renamed(phone, "Phone title")])
    version = save(writer, "halls", page("climbing", "One hall"), days=[renamed(writer, "Climbing day")])
    assert writer.ops()[version["write"]["op_id"]]["state"] == "conflict"
    assert shown(writer) == {} and writer.service.versions.current("local")["number"] == 2


def only_in_the_database(writer: Writer) -> None:
    """Leave the pages as an older service did: rows of the database, no file."""
    git(writer.root, "rm", "-rq", FOLDER)
    git(writer.root, *BY_HAND, "commit", "-q", "--amend", "--no-edit")
    git(writer.root, "push", "-qf", "origin", "main")
    writer.service.committer.set_head(git(writer.root, "rev-parse", "HEAD").strip(), trip=TRIP)


@pytest.mark.parametrize("moved", [False, True])
def test_pages_an_older_service_kept_in_the_database_reach_the_repository(tmp_path, writer, remote, opened, moved):
    save(writer, "one", page("climbing", "One hall"))
    only_in_the_database(writer)
    before = saved_pages(writer)
    assert before and shown(opened(clone(remote, tmp_path / "without"))) == {}
    if moved:  # another copy pushed before the upgraded service started
        phone = opened(clone(remote, tmp_path / "phone"))
        save(phone, "budget", page("budget", "Two halls"))
        git(writer.root, "pull", "-q", "origin", "main")
    upgraded = opened(writer.root)
    upgraded.service.committer.flush()
    fresh = opened(clone(remote, tmp_path / "new-server"))
    assert shown(fresh) == shown(upgraded) == {"climbing": "One hall"} | ({"budget": "Two halls"} if moved else {})
    assert before.items() <= saved_pages(fresh).items()
    head = git(remote, "rev-parse", "main")
    opened(writer.root).service.committer.flush()
    assert git(remote, "rev-parse", "main") == head  # once is enough


def test_pages_of_another_trip_stay_in_the_index_and_can_be_undone_when_it_is_opened_again(writer):
    save(writer, "one", page("climbing", "One hall"))
    save(writer, "two", page("climbing", "Two halls"))
    kept = saved_pages(writer)
    writer.turn("Now another trip.", "other", new_trip="2030-09-lake")
    writer.service.committer.flush()
    assert saved_pages(writer) == kept  # its public page can be published again meanwhile
    assert handle_state(writer.service, "local", "canvases")["canvases"] == []
    writer.turn("Back to the first trip.", "back", trip=TRIP)
    writer.service.committer.flush()
    undo(writer, 2, "to-two")
    assert shown(writer) == {"climbing": "One hall"}


def test_a_page_proposed_with_the_first_plan_belongs_to_that_trip(tmp_path, remote, opened):
    from tripwright.repo import workspace

    first = opened(workspace.init(tmp_path / "server", remote=str(remote)).root)
    turn = first.turn("Create the fictional trip.", "seed")
    draft = handle_propose(first.service, "local", ctx_id=turn["ctx_id"], base_version=0, plan=plan(), idempotency_key="seed",
                           canvases=[page("climbing", "One hall")])
    handle_commit(first.service, "local", draft["draft_id"], "seed", accept_unverified=True)
    first.service.committer.flush()
    assert shown(first) == shown(opened(clone(remote, tmp_path / "new-server"))) == {"climbing": "One hall"}


def test_a_page_file_that_no_longer_parses_keeps_its_content_and_is_reported(writer):
    save(writer, "one", page("climbing", "One hall"))
    (writer.root / FOLDER / "climbing" / "2.json").write_text("{")
    git(writer.root, *BY_HAND, "commit", "-qam", "break the page")
    outcome = writer.service.committer.attach()
    assert shown(writer) == {"climbing": "One hall"}
    assert any(problem.startswith(f"{FOLDER}/climbing/2.json: ") for problem in outcome["problems"])


def rebuild(writer: Writer) -> None:
    writer.store.put("repo", "local", dict(writer.service.committer.head_record(), commit="0" * 40))
    assert writer.service.committer.attach()["rebuilt"]


def test_an_unsaved_proposal_survives_a_rebuilt_index(writer):
    turn = writer.turn("A page about halls.", "draft")
    draft = handle_propose(writer.service, "local", ctx_id=turn["ctx_id"], base_version=1, idempotency_key="draft",
                           canvases=[page("climbing", "One hall")])
    writer.service.committer.flush()
    rebuild(writer)
    handle_commit(writer.service, "local", draft["draft_id"], "draft", accept_unverified=True)
    assert shown(writer) == {"climbing": "One hall"}


def test_the_rebuilt_index_equals_the_one_the_files_came_from(writer):
    save(writer, "one", page("climbing", "One hall"), page("budget", "Two halls"))
    undo(writer, 1, "back")
    before = by_id(writer.tables())
    rebuild(writer)
    assert by_id(writer.tables()) == before
