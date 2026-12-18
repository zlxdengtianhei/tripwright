"""`share connect` publishes once every existing trip the user said yes to and lists the others: one line per trip,
safe failures, exit codes.

All people, places and numbers are invented; the public repository is a local bare repository.
"""
from __future__ import annotations

import fcntl
import json
import subprocess
import threading
from copy import deepcopy
from pathlib import Path

import pytest

from test_share import GIT, public, remote_files, sample_plan, share_settings, trip_repo  # noqa: F401 (public is a fixture)
from tripwright.cli import main
from tripwright.repo import layout
from tripwright.site import publish as publish_module
from tripwright.site import share as share_module
from tripwright.site.publish import publish
from tripwright.storage import Store

OFF_TRIP = "2030-08-second"


def bare_public(tmp_path: Path) -> Path:
    bare = tmp_path / "public.git"
    subprocess.run(["git", "init", "-q", "--bare", "-b", "main", str(bare)], check=True)
    return bare


def mirror(data: Path, *plans: dict) -> Path:
    """The trip repository the service would open: <data>/tenants/personal/mirror."""
    root = data / "tenants" / "personal" / "mirror"
    for item in plans:
        trip_repo(root, item)
    return root


def settings_path(repo: Path, trip: str) -> str:
    return layout.parse("share.yaml", (repo / "trips" / trip / "share.yaml").read_text(encoding="utf-8"))["path"]


def record(mirror_root: Path, trip: str) -> dict:
    store = Store(mirror_root / ".tripwright/state.sqlite")
    try:
        return store.get("share", "local", trip)
    finally:
        store.close()


def test_connect_publishes_every_existing_trip_and_skips_the_one_turned_off(tmp_path, capsys, monkeypatch):
    data = tmp_path / "data"
    monkeypatch.setenv("TRIPWRIGHT_DATA_DIR", str(data))
    bare = bare_public(tmp_path)
    first = sample_plan()
    second = sample_plan()
    second["id"] = OFF_TRIP
    root = mirror(data, first, second)
    share_settings(root, OFF_TRIP, off=True)

    assert main(["share", "connect", str(bare)]) == 0

    out = capsys.readouterr().out
    path = settings_path(root, first["id"])
    assert f"{first['id']}: published — {path}" in out
    assert f"{OFF_TRIP}: public page is off (off: true in trips/{OFF_TRIP}/share.yaml)" in out
    assert "1 published, 1 off, 0 without the user's yes, 0 not published." in out
    assert "Connected on main." in out and "only after the user says yes" in out
    files = remote_files(bare)
    assert f"{path}/index.html" in files and f"{path}/2030-07-14.html" in files
    assert {name.split("/")[0] for name in files} == {path, "robots.txt", ".nojekyll", "index.html"}
    assert record(root, first["id"])["status"] == "published"
    assert record(root, OFF_TRIP)["status"] == "off" and record(root, OFF_TRIP).get("url") is None


def test_connect_again_retries_and_prints_the_page_addresses_again(tmp_path, capsys, monkeypatch):
    data = tmp_path / "data"
    monkeypatch.setenv("TRIPWRIGHT_DATA_DIR", str(data))
    bare = bare_public(tmp_path)
    root = mirror(data, sample_plan())
    assert main(["share", "connect", str(bare)]) == 0
    path = settings_path(root, "2030-07-fiktiv")
    capsys.readouterr()

    assert main(["share", "connect", str(bare)]) == 0

    out = capsys.readouterr().out
    assert f"2030-07-fiktiv: published — {path}" in out and "1 published, 0 off, 0 without the user's yes, 0 not published." in out
    assert f"{path}/index.html" in remote_files(bare)


def test_connect_reports_scan_categories_without_values_and_keeps_the_connection(tmp_path, capsys, monkeypatch):
    data = tmp_path / "data"
    monkeypatch.setenv("TRIPWRIGHT_DATA_DIR", str(data))
    bare = bare_public(tmp_path)
    leaking = sample_plan()
    leaking["days"][1]["notes"] = "机场见，订单号 FX20300714A"
    root = mirror(data, leaking)

    assert main(["share", "connect", str(bare)]) == 2

    out = capsys.readouterr().out
    line = next(item for item in out.splitlines() if "2030-07-fiktiv" in item)
    assert line == ("2030-07-fiktiv: not published — the privacy scan found booking reference in 1 file(s); "
                    "see tripwright share status")
    assert "FX20300714A" not in out
    assert "0 published, 0 off, 0 without the user's yes, 1 not published." in out
    assert (data / "share.json").is_file()
    assert record(root, "2030-07-fiktiv")["blocked"] == {"booking reference": ["2030-07-15.html"]}
    assert not any(name.count("/") and name.endswith("index.html") for name in remote_files(bare))


def test_connect_reports_a_public_push_failure_and_keeps_the_connection(tmp_path, capsys, monkeypatch):
    data = tmp_path / "data"
    monkeypatch.setenv("TRIPWRIGHT_DATA_DIR", str(data))
    bare = bare_public(tmp_path)
    # The hook lets the connection's own minimal push through and rejects only a trip page.
    hook = bare / "hooks" / "pre-receive"
    hook.write_text('#!/bin/sh\nwhile read old new ref; do\n  if git ls-tree -r --name-only "$new" | grep -q "/index.html"; then\n'
                    '    exit 1\n  fi\ndone\nexit 0\n', encoding="utf-8")
    hook.chmod(0o755)
    root = mirror(data, sample_plan())

    assert main(["share", "connect", str(bare)]) == 2

    out = capsys.readouterr().out
    line = next(item for item in out.splitlines() if "2030-07-fiktiv" in item)
    assert line == ("2030-07-fiktiv: not published — git push failed; check the public repository and its write access; "
                    "fix it and run this command again")
    assert "0 published, 0 off, 0 without the user's yes, 1 not published." in out and (data / "share.json").is_file()


def test_connect_without_any_trip_says_the_agent_asks_after_the_first_plan(tmp_path, capsys, monkeypatch):
    data = tmp_path / "data"
    monkeypatch.setenv("TRIPWRIGHT_DATA_DIR", str(data))
    bare = bare_public(tmp_path)

    assert main(["share", "connect", str(bare)]) == 0

    out = capsys.readouterr().out
    assert "No trips yet; the agent asks whether a trip gets a page after its first plan is saved." in out
    assert "0 published, 0 off, 0 without the user's yes, 0 not published." in out


def test_connect_names_a_trip_without_a_committed_plan_and_does_not_count_it_failed(tmp_path, capsys, monkeypatch):
    data = tmp_path / "data"
    monkeypatch.setenv("TRIPWRIGHT_DATA_DIR", str(data))
    bare = bare_public(tmp_path)
    root = mirror(data, sample_plan())
    folder = root / "trips" / "2030-09-empty"
    folder.mkdir(parents=True)
    (folder / "trip.yaml").write_text(layout.dump(dict(id="2030-09-empty")), encoding="utf-8")
    subprocess.run([*GIT, "-C", str(root), "add", "-A"], check=True)
    subprocess.run([*GIT, "-C", str(root), "commit", "-q", "-m", "trip without a plan"], check=True)

    assert main(["share", "connect", str(bare)]) == 0

    out = capsys.readouterr().out
    assert "2030-09-empty: no committed plan yet; the agent asks about a page after its first plan" in out
    assert "1 published, 0 off, 0 without the user's yes, 0 not published." in out


def test_connect_counts_a_trip_with_its_own_repository_as_not_published(tmp_path, capsys, monkeypatch):
    data = tmp_path / "data"
    monkeypatch.setenv("TRIPWRIGHT_DATA_DIR", str(data))
    bare = bare_public(tmp_path)
    root = mirror(data, sample_plan())
    share_settings(root, "2030-07-fiktiv", repository="git@example.invalid:someone/elsewhere.git")

    assert main(["share", "connect", str(bare)]) == 2
    out = capsys.readouterr().out
    assert "2030-07-fiktiv: not published" in out and "0 published, 0 off, 0 without the user's yes, 1 not published." in out
    assert directories(bare) == set()


# --- the cross-process lock -------------------------------------------------------------------


def race_publish(repo: Path, data: Path, trip: str) -> list[Exception]:
    """Two threads with their own Store connections publish the same trip at the same moment
    (a barrier in load_trip lines them up)."""
    gate = threading.Barrier(2, timeout=60)
    original = share_module.load_trip

    def together(root, *, trip=None, rev=None):
        gate.wait()
        return original(root, trip=trip, rev=rev)

    share_module.load_trip = together
    stores = [Store(repo / ".tripwright/state.sqlite") for _ in range(2)]
    failures: list[Exception] = []
    threads = []
    try:
        for store in stores:
            def attempt(store=store):
                try:
                    publish(repo, trip=trip, data_dir=data, store=store)
                except Exception as error:
                    failures.append(error)
            threads.append(threading.Thread(target=attempt))
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join()
    finally:
        share_module.load_trip = original
        for store in stores:
            store.close()
    return failures


def directories(bare: Path) -> set[str]:
    return {name.split("/")[0] for name in remote_files(bare)} - {"robots.txt", ".nojekyll", "index.html"}


def history_is_linear(bare: Path) -> bool:
    parents = subprocess.run(["git", "-C", str(bare), "log", "--format=%P", "main"], capture_output=True, text=True)
    return all(len(line.split()) <= 1 for line in parents.stdout.splitlines())


def test_two_threads_publishing_one_trip_at_the_same_time_both_succeed(tmp_path, public):
    bare, data = public
    repo = trip_repo(tmp_path / "trip", sample_plan())

    assert race_publish(repo, data, "2030-07-fiktiv") == []

    path = settings_path(repo, "2030-07-fiktiv")
    files = remote_files(bare)
    assert directories(bare) == {path} and f"{path}/index.html" in files and f"{path}/2030-07-14.html" in files
    assert history_is_linear(bare)


def test_publish_lock_timeout_is_recorded_and_shown_by_share_status(tmp_path, public, monkeypatch, capsys):
    bare, data = public
    repo = trip_repo(tmp_path / "trip", sample_plan())
    locked = threading.Event()
    release = threading.Event()
    monkeypatch.setattr(publish_module, "_PUBLISH_LOCK_TIMEOUT", 0.1)

    def hold_lock():
        with (data / "share" / "publish.lock").open("a+") as handle:
            fcntl.flock(handle, fcntl.LOCK_EX)
            locked.set()
            release.wait(5)
            fcntl.flock(handle, fcntl.LOCK_UN)

    holder = threading.Thread(target=hold_lock)
    holder.start()
    assert locked.wait(5)
    try:
        with pytest.raises(publish_module.PublishError) as raised:
            publish(repo, data_dir=data)
    finally:
        release.set()
        holder.join(5)
    message = "Another publish has held the public repository for 0.1 seconds; try again later"  # the timeout in force, not a fixed 120
    assert str(raised.value) == message
    assert record(repo, "2030-07-fiktiv")["status"] == "error"

    assert main(["--repo", str(repo), "share", "status"]) == 0
    shown = json.loads(capsys.readouterr().out)
    assert [(item["status"], item["error"]) for item in shown] == [("error", message)]


def test_connect_waits_for_the_publish_lock_before_replacing_the_public_clone(tmp_path, monkeypatch):
    data = tmp_path / "data"
    monkeypatch.setenv("TRIPWRIGHT_DATA_DIR", str(data))
    bare = bare_public(tmp_path)
    stage = data / "share" / ".connect-public"
    pushed = threading.Event()
    swapped = threading.Event()
    original_run = publish_module.run
    original_rename = Path.rename

    def watch_push(command, *, cwd=None, env=None):
        result = original_run(command, cwd=cwd, env=env)
        if command[:2] == ["git", "push"] and cwd == stage:
            pushed.set()
        return result

    def watch_swap(self, target):
        if self == stage:
            swapped.set()
        return original_rename(self, target)

    monkeypatch.setattr(publish_module, "run", watch_push)
    monkeypatch.setattr(Path, "rename", watch_swap)
    failures: list[Exception] = []

    def connect():
        try:
            publish_module.connect(data, str(bare))
        except Exception as error:
            failures.append(error)

    with publish_module._publish_lock(data):
        worker = threading.Thread(target=connect)
        worker.start()
        assert pushed.wait(5)
        assert not swapped.wait(0.2)
    worker.join(5)
    assert not worker.is_alive() and failures == [] and swapped.is_set()


def test_connect_publishes_nothing_without_the_users_yes_and_keeps_an_older_page_as_it_was(tmp_path, capsys, monkeypatch):
    """A trip without an answer is listed, not published; a trip that had a page before the rule (share.yaml with a
    path and no publish) keeps that page online as it was, without the newer version."""
    data = tmp_path / "data"
    monkeypatch.setenv("TRIPWRIGHT_DATA_DIR", str(data))
    bare = bare_public(tmp_path)
    root = data / "tenants" / "personal" / "mirror"
    older = sample_plan()
    older["id"] = OFF_TRIP
    trip_repo(root, older)
    assert main(["share", "connect", str(bare)]) == 0
    path = settings_path(root, OFF_TRIP)
    share_settings(root, OFF_TRIP, replace=True, path=path)  # what an older deployment left in share.yaml
    changed = deepcopy(older)
    changed["days"][0]["title"] = "不该上线的新版"
    trip_repo(root, changed)
    waiting = sample_plan()
    trip_repo(root, waiting, agreed=False)
    capsys.readouterr()

    assert main(["share", "connect", str(bare)]) == 0

    out = capsys.readouterr().out
    assert (f"{waiting['id']}: not published — waiting for the user's yes (the agent asks once; "
            f"or publish: true in trips/{waiting['id']}/share.yaml)") in out
    assert f"{OFF_TRIP}: page kept as it was, not updated — {path}" in out
    assert "0 published, 0 off, 2 without the user's yes, 0 not published." in out
    files = remote_files(bare)
    assert {name.split("/")[0] for name in files} == {path, "robots.txt", ".nojekyll", "index.html"}
    assert "不该上线的新版" not in files[f"{path}/2030-07-14.html"]
    assert record(root, waiting["id"])["status"] == "unconfirmed" and record(root, OFF_TRIP)["status"] == "kept"
