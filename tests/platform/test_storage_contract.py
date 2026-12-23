"""The storage contract from both sides: the core calls only what `StoragePort` declares, and each backend answers
those calls alike. PostgreSQL runs when TRIPWRIGHT_TEST_STORE_DSN names a disposable database."""
from __future__ import annotations

import os
from contextlib import closing
from copy import deepcopy
from uuid import uuid4

import pytest

from tripwright.backends.postgres import PostgresStore
from tripwright.demo import example
from tripwright.genui.bridge import handle_commit, handle_propose, handle_state, handle_turn
from tripwright.ports.storage import StoragePort, open_store
from tripwright.service import Tripwright
from tripwright.storage import Erased, Store

DSN = os.getenv("TRIPWRIGHT_TEST_STORE_DSN")
postgres = pytest.param("postgres", marks=pytest.mark.skipif(not DSN, reason="TRIPWRIGHT_TEST_STORE_DSN is not set"))


class DeclaredOnly:
    """A store with nothing but what the port declares: a call the core adds without declaring it fails here."""

    def __init__(self, store):
        self._store = store

    def __getattr__(self, name):
        if not hasattr(StoragePort, name):
            raise AttributeError(f"StoragePort does not declare {name!r}")
        return getattr(self._store, name)


@pytest.fixture(params=["sqlite", postgres])
def store(request, tmp_path):
    with closing(open_store(DSN if request.param == "postgres" else tmp_path / "trip.sqlite")) as opened:
        yield opened


@pytest.fixture
def owner():
    return uuid4().hex


def page(slug: str, body: str) -> dict:
    return dict(slug=slug, kind="topic", title="Climbing halls", summary="Halls near the stay",
                blocks=[dict(type="markdown_note", title="Halls", body=body)])


def test_a_trip_is_planned_saved_and_taken_back_with_declared_methods_only(store, owner):
    assert isinstance(store, StoragePort)
    service = Tripwright(DeclaredOnly(store))
    try:
        plan = deepcopy(example()["trip"])
        plan["bookings"] = []
        assert any(block.get("place") for day in plan["days"] for option in day["plans"] for track in option["tracks"] for block in track["blocks"])
        turn = handle_turn(service, owner, "Plan the fictional trip.", "one")
        draft = handle_propose(service, owner, ctx_id=turn["ctx_id"], base_version=0, plan=plan, idempotency_key="one")
        assert draft["checks"]["unverified"]  # opening hours were looked for
        first = handle_commit(service, owner, draft["draft_id"], "one", accept_unverified=True)
        turn = handle_turn(service, owner, "Make a page about the climbing halls.", "two")
        day = dict(deepcopy(first["plan"]["days"][0]), title="Climbing day")
        draft = handle_propose(service, owner, ctx_id=turn["ctx_id"], base_version=1, days=[day], idempotency_key="two",
                               canvases=[page("climbing", "Three halls")])
        assert handle_commit(service, owner, draft["draft_id"], "two", accept_unverified=True)["number"] == 2
        assert [entry["slug"] for entry in handle_state(service, owner, "canvases")["canvases"]] == ["climbing"]
        turn = handle_turn(service, owner, "Take that back.", "three")
        assert handle_propose(service, owner, ctx_id=turn["ctx_id"], restore_version=1, idempotency_key="three")["version"] == 3
        assert service.versions.current(owner)["plan"]["days"][0]["title"] == first["plan"]["days"][0]["title"]
    finally:
        service.jobs.stop()


def test_web_evidence_filters_alike_and_keeps_insertion_order(store, owner):
    bound = dict(id="W-3", kind="web", type="opening_hours", date="2030-06-11", place_id="hall", binding=dict(block_id="b1"))
    rows = [bound, dict(bound, id="W-1", type="fare", binding=None), dict(bound, id="W-2", date=None),
            {key: value for key, value in bound.items() if key != "place_id"} | dict(id="W-0")]
    unbound = dict(bound, id="W-4", place_id="cafe", binding=None)
    rows.append(unbound)
    for row in [*rows, dict(bound, id="T-1", kind="transit")]:
        store.put("evidence", owner, row, insert=True)
    store.put("evidence", owner + "-other", bound, insert=True)
    found = lambda **filters: [row["id"] for row in store.web_evidence(owner, **filters)]
    assert store.web_evidence(owner) == rows
    assert found(web_type="fare") == ["W-1"]
    assert found(date=None) == ["W-2"] and found(place_id=None) == ["W-0"]
    assert found(date="2030-06-11", place_id="hall") == ["W-3", "W-1"]
    assert found(bound_types=("opening_hours", "ticket_rules")) == ["W-3", "W-2", "W-0"] and found(bound_types=()) == []


def test_the_highest_number_wins_whatever_the_order_of_writing(store, owner):
    assert store.highest("versions", owner, "number") is None
    for number in (9, 10, 2):  # a rebuild from Git writes older versions after newer ones; 10 is more than 9
        store.put("versions", owner, dict(id=f"V-{number}", number=number, plan=dict(title=str(number))), insert=True)
    store.put("versions", owner + "-else", dict(id="V-99", number=99), insert=True)
    assert store.highest("versions", owner, "number")["id"] == "V-10"
    with pytest.raises(ValueError, match="Unknown storage field"):
        store.highest("versions", owner, "number;drop")


def test_changes_moves_with_writes_from_here_and_elsewhere_and_not_without(tmp_path, store, owner):
    record = dict(id="I-1", created_at="2030-01-01T00:00:00+00:00")
    with closing(open_store(DSN if store.backend_name == "postgres" else tmp_path / "trip.sqlite")) as other:
        before = store.changes()
        assert store.changes() == before or store.backend_name == "postgres"  # another database of the server may write
        other.put("items", owner, record)
        after = store.changes()
        assert after != before
        store.put("items", owner, record)
        assert store.changes() != after


@pytest.mark.skipif(not DSN, reason="TRIPWRIGHT_TEST_STORE_DSN is not set")
def test_changes_needs_no_right_to_read_the_log_position():
    import psycopg

    role = "reader_" + uuid4().hex[:8]
    with psycopg.connect(DSN, autocommit=True) as admin:
        admin.execute(f"CREATE ROLE {role} NOINHERIT")
        admin.execute("REVOKE EXECUTE ON FUNCTION pg_current_wal_insert_lsn() FROM PUBLIC")
        try:
            with closing(PostgresStore(DSN, read_only=True, connect_kwargs=dict(options=f"-c role={role}"))) as limited:
                with pytest.raises(psycopg.errors.InsufficientPrivilege):
                    limited._execute("SELECT pg_current_wal_insert_lsn()")
                assert limited.changes()[0] == 0
        finally:
            admin.execute("GRANT EXECUTE ON FUNCTION pg_current_wal_insert_lsn() TO PUBLIC")
            admin.execute(f"DROP ROLE {role}")


@pytest.mark.parametrize("opens", [Store, open_store])
def test_an_export_made_before_pages_were_part_of_it_still_imports(tmp_path, opens):
    with closing(Store(tmp_path / "old.sqlite")) as source:
        source.put("events", "alice", dict(id="E-1"), insert=True)
        exported = source.export("alice", tmp_path / "export")
    (exported / "ledger" / "canvases.jsonl").unlink()
    with closing(opens(tmp_path / "new.sqlite")) as target:
        target.import_directory("alice", exported)
        assert target.all("events", "alice") == [dict(id="E-1")] and target.all("canvases", "alice") == []


def test_a_site_with_accounts_refuses_a_database_that_would_hold_only_the_trips(tmp_path, monkeypatch):
    """Accounts and trip ownership are local files; with the trips elsewhere, a new instance would lose who owns them."""
    from tripwright.platform.cloud_server import build_staging_app_from_env

    for name in ("WORKSPACE_TRIP_DIR", "SITE_PASSCODE", "SITE_PASSCODE_FILE", "DATABASE_URL_FILE", "PUBLIC_ORIGIN"):
        monkeypatch.delenv(f"TRIPWRIGHT_{name}", raising=False)
    monkeypatch.setenv("TRIPWRIGHT_DATA_DIR", str(tmp_path / "data"))
    monkeypatch.setenv("TRIPWRIGHT_UNIFIED_WORKSPACE", "1")
    monkeypatch.setenv("TRIPWRIGHT_DATABASE_URL", "postgresql://trips:fictional-password@db.invalid/trips")
    with pytest.raises(ValueError, match="Unset TRIPWRIGHT_DATABASE_URL and put TRIPWRIGHT_DATA_DIR on a persistent disk") as refused:
        build_staging_app_from_env()
    assert "fictional-password" not in str(refused.value)
    assert not list((tmp_path / "data").glob("*.sqlite"))
    monkeypatch.delenv("TRIPWRIGHT_DATABASE_URL")
    assert build_staging_app_from_env() is not None


def test_erasing_one_owner_leaves_the_others_and_takes_nothing_more_for_it(store, owner, tmp_path):
    other = uuid4().hex
    for who in (owner, other):
        store.put("events", who, {"id": "E-1", "text": "Said once"}, insert=True)  # messages are append-only for everybody else
        store.put("items", who, {"id": "I-1", "text": f"Asked for by {who}"})
        store.put("short_links", who, {"id": "S-1"})
    store.erase(owner)
    store.erase(owner)
    if store.backend_name == "sqlite":  # the text is not left in unused pages or in the write-ahead log either
        content = b"".join(path.read_bytes() for path in tmp_path.glob("trip.sqlite*"))
        assert other.encode() in content and owner.encode() not in content
    for table in ("events", "items", "short_links"):
        assert store.all(table, owner) == [] and len(store.all(table, other)) == 1
    with pytest.raises(Erased):
        store.put("items", owner, {"id": "I-2"})
    with pytest.raises(Erased):
        store.replace(owner, {"items": [{"id": "I-2"}]})
    store.put("items", other, {"id": "I-2"})
    with pytest.raises(Exception, match="append-only"), store.transaction():
        store.connection.execute("DELETE FROM events") if store.backend_name == "sqlite" else store._execute("DELETE FROM events")
