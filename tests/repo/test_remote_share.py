"""Remote settings edits go through the ordinary publication and consent checks."""
from queue import Queue

import pytest

from repo_fixtures import BY_HAND, TRIP, Writer, bare, clone, git, new_repository, page_answer, plan, seeded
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


def _other_trip(editor, trip):
    (editor / "tripwright.yaml").write_text(f"format: 1\ncurrent_trip: {trip}\ntimezone: null\n", encoding="utf-8")
    for rel, content in layout.plan_files(plan(trip), trip).items():
        target = editor / layout.trip_folder(trip) / rel
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(content, encoding="utf-8")


def _push_all(editor, message):
    git(editor, "add", "-A")
    git(editor, *BY_HAND, "commit", "-qm", message)
    git(editor, "push", "-q")


def _service(tmp_path, name):
    remote = bare(tmp_path / f"{name}-source.git")
    writer = Writer(new_repository(tmp_path / f"{name}-service", remote=remote))
    return remote, writer, writer.service.committer


def _wire(committer, tmp_path, name):
    public = bare(tmp_path / f"{name}-public.git")
    committer.publisher.data_dir = tmp_path / f"{name}-data"
    committer.publisher.quiet = 0.05
    sharing.connect(committer.publisher.data_dir, str(public))
    return public


def test_other_writer_decline_with_old_ledger_yes_stays_declined_and_unpushed(tmp_path, published):
    """B1a: the store belongs to the committer's active trip, not to another writer's tripwright.yaml."""
    remote, writer, committer = _service(tmp_path, "b1a")
    try:
        seeded(writer)
        page_answer(writer, key="old-yes", value="on")
        public = _wire(committer, tmp_path, "b1a")
        before = git(public, "show-ref")
        editor = clone(remote, tmp_path / "b1a-editor")
        trip_b = "2030-09-island"
        _other_trip(editor, trip_b)
        share = editor / layout.trip_folder(TRIP) / "share.yaml"
        share.write_text(layout.dump(dict(publish=False)), encoding="utf-8")
        _push_all(editor, "Decline TRIP on remote while editor is on trip_b")

        committer.sync()
        assert published.get(timeout=8)["status"] == "declined"

        turn = writer.turn("Minor title edit.", "t-edit")
        updated = plan(days=1)
        updated["title"] = "Updated"
        draft = writer.propose(turn, "p-edit", plan=updated)
        writer.commit(draft, "c-edit", accept_unverified=True)
        committer.flush()
        assert published.get(timeout=8)["status"] == "declined"
        assert git(public, "show-ref") == before
    finally:
        committer.stop()
        writer.close()


def test_private_trip_pending_checks_never_leak_to_another_published_trip(tmp_path, published):
    """B1b: a remote publish for trip B must not render the private active trip A's pending_checks."""
    remote, writer, committer = _service(tmp_path, "b1b")
    try:
        seeded(writer)
        public = _wire(committer, tmp_path, "b1b")
        plan_a = writer.service.versions.current(writer.owner)["plan"]
        turn = writer.turn("Private check on Trip A.", "a-chk", speaker=plan_a["people"][0]["id"])
        event_id = writer.store.all("events", writer.owner)[-1]["id"]
        draft = writer.propose(turn, "a-chk-p", changes=dict(pending_checks=[dict(
            question="PRIVATE_TRIP_A_ONLY_MEDICAL_CHECK",
            due_at="2030-06-01T10:00:00+00:00",
            responsible=plan_a["people"][0]["id"],
            consequence="Need prescription",
            alternative="Skip hike",
            subject=["*"],
            resolver="user",
            urgency="now",
            source=dict(event=event_id, basis="user_explicit"),
        )]))
        writer.commit(draft, "a-chk-c", accept_unverified=True)
        committer.flush()
        published.get(timeout=8)

        editor = clone(remote, tmp_path / "b1b-editor")
        trip_b = "2030-09-island"
        _other_trip(editor, trip_b)
        share = editor / layout.trip_folder(trip_b) / "share.yaml"
        share.write_text(layout.dump(dict(publish=True, path="trip-b", intro="Public Trip B")), encoding="utf-8")
        _push_all(editor, "Publish Trip B from editor")

        committer.sync()
        result = published.get(timeout=8)
        assert result["status"] == "published" and result["trip"] == trip_b
        html_b = git(public, "show", "main:trip-b/index.html")
        assert "PRIVATE_TRIP_A_ONLY_MEDICAL_CHECK" not in html_b
    finally:
        committer.stop()
        writer.close()


def test_old_no_answer_on_trip_a_cannot_corrupt_trip_b_remote_publish(tmp_path, published):
    """B1c: the ledger answer for trip A must not overwrite trip B's remote publish:true."""
    remote, writer, committer = _service(tmp_path, "b1c")
    try:
        seeded(writer)
        public = _wire(committer, tmp_path, "b1c")
        page_answer(writer, key="a-no", value="no")
        published.get(timeout=8)

        editor = clone(remote, tmp_path / "b1c-editor")
        trip_b = "2030-09-island"
        _other_trip(editor, trip_b)
        share = editor / layout.trip_folder(trip_b) / "share.yaml"
        share.write_text(layout.dump(dict(publish=True, path="trip-b", intro="Public Trip B")), encoding="utf-8")
        _push_all(editor, "Publish Trip B from editor")

        committer.sync()
        result = published.get(timeout=8)
        assert result["status"] == "published" and result["trip"] == trip_b
        assert sharing.choice(writer.repository, trip_b).get("publish") is True
        assert git(public, "show", "main:trip-b/index.html")
    finally:
        committer.stop()
        writer.close()


def test_remote_hand_edit_wins_over_unprocessed_old_no_answer(tmp_path, published):
    """B1d: a remote hand edit to publish:true stands over an unanswered ledger no and consumes its id."""
    remote, writer, committer = _service(tmp_path, "b1d")
    try:
        seeded(writer)
        page_answer(writer, key="old-no", value="no")
        public = _wire(committer, tmp_path, "b1d")
        editor = clone(remote, tmp_path / "b1d-editor")

        share = editor / layout.trip_folder(TRIP) / "share.yaml"
        share.write_text(layout.dump(dict(publish=True, path="hand-yes", intro="Enabled on GitHub")), encoding="utf-8")
        _push_all(editor, "Hand-enable publish:true on remote")

        committer.sync()
        result = published.get(timeout=8)
        assert result["status"] == "published" and result["path"] == "hand-yes"
        assert sharing.choice(writer.repository, TRIP)["publish"] is True
        given = sharing.answer(committer.store, writer.owner)
        assert committer.store.get("share", writer.owner, TRIP)["answer"] == given["id"]
        assert git(public, "show", "main:hand-yes/index.html")
    finally:
        committer.stop()
        writer.close()


def test_same_round_new_answer_beats_pending_remote_share_sync(tmp_path, published, monkeypatch):
    """B1e: a new share_page answer in the same flush outranks a previously queued remote share.yaml sync."""
    remote, writer, committer = _service(tmp_path, "b1e")
    try:
        seeded(writer)
        public = _wire(committer, tmp_path, "b1e")
        committer.service.turn(committer.owner, "Pending note.", "before-sync")
        editor = clone(remote, tmp_path / "b1e-editor")
        edit(editor, TRIP, dict(publish=False))

        push = committer.repo.git.push
        monkeypatch.setattr(committer.repo.git, "push", lambda *args: "unreachable")
        outcome = committer.sync()
        assert outcome["share_changed"] == [TRIP]
        assert outcome["flush"]["pushed"] == "unreachable"
        monkeypatch.setattr(committer.repo.git, "push", push)

        page_answer(writer, key="new-yes", value="on")
        result = published.get(timeout=8)
        assert result["status"] == "published"
        assert sharing.choice(writer.repository, TRIP).get("publish") is True
        assert git(public, "show-ref")
    finally:
        committer.stop()
        writer.close()
