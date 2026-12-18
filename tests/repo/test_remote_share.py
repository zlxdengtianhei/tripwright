"""Remote settings edits go through the ordinary publication and consent checks."""
from queue import Queue

import pytest

from repo_fixtures import BY_HAND, TRIP, Writer, bare, clone, git, new_repository, plan, seeded
from tripwright.repo import layout
from tripwright.site import publish as sharing


@pytest.fixture
def connected(tmp_path):
    remote = bare(tmp_path / "source.git")
    writer = Writer(new_repository(tmp_path / "service", remote=remote))
    committer = writer.service.committer
    try:
        seeded(writer)
        editor = clone(remote, tmp_path / "editor")
        public = bare(tmp_path / "public.git")
        committer.publisher.data_dir = tmp_path / "data"
        committer.publisher.quiet = 0.05
        sharing.connect(committer.publisher.data_dir, str(public))
        yield committer, editor, public
    finally:
        committer.stop()
        writer.close()


def edit(editor, trip, settings):
    path = editor / layout.trip_folder(trip) / "share.yaml"
    path.parent.mkdir(parents=True, exist_ok=True)
    if settings is None:
        path.unlink()
    else:
        path.write_text(layout.dump(settings), encoding="utf-8")
    git(editor, "add", "trips")
    git(editor, *BY_HAND, "commit", "-qm", "Change sharing")
    git(editor, "push", "-q")
    return git(editor, "rev-parse", "HEAD").strip()


@pytest.fixture
def published(monkeypatch):
    done = Queue()
    publish = sharing.publish

    def observe(*args, **kwargs):
        result = publish(*args, **kwargs)
        done.put(result)
        return result

    monkeypatch.setattr(sharing, "publish", observe)
    return done


def test_settings_alone_update_and_remove_a_page(connected, published):
    committer, editor, public = connected
    settings = dict(publish=True, path="sample")
    edit(editor, TRIP, settings)
    assert committer.sync()["flush"]["committed"] == []
    assert published.get(timeout=8)["status"] == "published"

    link = dict(slug="guide", title_zh="指南", title_en="Guide", href="../guide/")
    rev = edit(editor, TRIP, dict(settings, intro="Fresh introduction", theme="atlas", extra_links=[link]))
    assert committer.sync()["flush"]["committed"] == []
    assert published.get(timeout=8)["status"] == "published"
    assert committer.repo.git.rev("HEAD") == rev
    html = git(public, "show", "main:sample/index.html")
    assert "Fresh introduction" in html and "../guide/" in html

    edit(editor, TRIP, dict(off=True))
    committer.sync()
    assert published.get(timeout=8)["status"] == "off"
    assert not git(public, "ls-tree", "main", "sample")


def test_no_consent_or_deleted_settings_never_push(connected, published):
    committer, editor, public = connected
    before = git(public, "show-ref")
    for settings, status in [(dict(intro="Only a draft"), "unconfirmed"),
                             (dict(publish=False), "declined"), (dict(path="sample"), "kept"),
                             (None, "unconfirmed")]:
        edit(editor, TRIP, settings)
        committer.sync()
        assert published.get(timeout=8)["status"] == status
        assert git(public, "show-ref") == before


def test_other_trip_gets_its_own_path_without_switching_or_rescheduling(connected, published, monkeypatch):
    committer, editor, public = connected
    other = "another"
    for path, content in layout.plan_files(plan(other), other).items():
        target = editor / layout.trip_folder(other) / path
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(content, encoding="utf-8")
    edit(editor, TRIP, dict(publish=True, path="original"))
    committer.sync()
    assert published.get(timeout=8)["status"] == "published"
    original = git(public, "rev-parse", "main:original")

    edit(editor, other, dict(publish=True))
    assert committer.sync()["share_changed"] == [other]
    result = published.get(timeout=8)
    assert result["trip"] == other and result["status"] == "published"
    assert git(public, "show", f"main:{result['path']}/index.html")
    assert git(public, "rev-parse", "main:original") == original
    assert committer.head_record()["trip"] == TRIP
    head = committer.repo.git.rev("HEAD")
    monkeypatch.setattr(committer.publisher, "schedule", lambda *a, **k: pytest.fail("repeat publish"))
    committer.sync()
    assert committer.repo.git.rev("HEAD") == head


def test_sync_waits_for_replayed_writes_to_land(connected, monkeypatch):
    committer, editor, _ = connected
    calls = []
    monkeypatch.setattr(committer.publisher, "schedule", lambda rev, *, trip=None: calls.append((trip, rev)))
    committer.service.turn(committer.owner, "Pending note.", "before-sync")
    old = edit(editor, TRIP, dict(publish=True, path="sample"))
    push = committer.repo.git.push
    monkeypatch.setattr(committer.repo.git, "push", lambda *args: "unreachable")
    assert committer.sync()["flush"]["pushed"] == "unreachable"
    assert not calls
    monkeypatch.setattr(committer.repo.git, "push", push)
    assert committer.flush()["pushed"] == "ok"
    head = committer.repo.git.rev("HEAD")
    assert head != old
    assert calls == [(TRIP, head)]


def test_remote_decline_takes_precedence_over_an_old_ledger_yes(connected, published, monkeypatch):
    committer, editor, public = connected
    before = git(public, "show-ref")
    monkeypatch.setattr(sharing, "answer", lambda *a, **k: dict(id="old", choice=dict(publish=True)))
    edit(editor, TRIP, dict(publish=False))
    committer.sync()
    assert published.get(timeout=8)["status"] == "declined"
    committer.publisher.schedule(committer.repo.git.rev("HEAD"))
    assert published.get(timeout=8)["status"] == "declined"
    assert git(public, "show-ref") == before


def test_empty_trip_and_nested_settings_are_ignored(connected, monkeypatch):
    committer, editor, _ = connected
    monkeypatch.setattr(committer.publisher, "schedule", lambda *a, **k: pytest.fail("no plan"))
    nested = editor / layout.trip_folder(TRIP) / "archive"
    nested.mkdir()
    (nested / "share.yaml").write_text("publish: true")
    edit(editor, "empty", dict(publish=True))
    committer.sync()


def test_worker_coalesces_by_trip_and_continues_after_failure(connected, monkeypatch):
    committer, _, _ = connected
    calls = Queue()

    def publish(root, *, trip, rev, **kwargs):
        calls.put((trip, rev))
        if trip == "broken":
            raise ValueError("unavailable")

    monkeypatch.setattr(sharing, "publish", publish)
    worker = committer.publisher
    worker.schedule("first", trip="broken")
    worker.schedule("old", trip="another")
    worker.schedule("latest", trip="another")
    worker.schedule("default")
    assert worker.revision == "default"
    assert [calls.get(timeout=5) for _ in range(3)] == [
        ("broken", "first"), ("another", "latest"), (None, "default")]
    assert worker.revision is None
