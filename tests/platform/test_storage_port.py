from __future__ import annotations

import json
from copy import deepcopy

import pytest

from tripwright.backends.postgres import PostgresStore
from tripwright.backends.sqlite import SQLiteStore
from tripwright.demo import example
from tripwright.platform.db_migrate import (
    MigrationVerificationError,
    export_snapshot,
    import_snapshot,
    migrate_store,
)
from tripwright.platform.db_monitor import DatabaseMonitor, SwitchThresholds
from tripwright.ports.storage import ALL_TABLES, PLATFORM_TABLES, open_store
from tripwright.service import Tripwright
from tripwright.storage import encode


def record(record_id, **fields):
    return dict(id=record_id, created_at="2030-01-01T00:00:00+00:00", **fields)


def test_sqlite_store_port_methods_platform_tables_and_rollback_semantics(tmp_path):
    store = SQLiteStore(tmp_path / "port.sqlite3")
    assert store.backend_name == "sqlite"
    for table in PLATFORM_TABLES:
        store.put(table, "alice", record(f"{table}-1", state="ready", nested=dict(flag=True)), insert=True)
        assert store.get(table, "alice", f"{table}-1")["state"] == "ready"
        assert store.all(table, "alice")[0]["id"] == f"{table}-1"
        assert store.where(table, "alice", "state", ["ready"])
        assert store.where(table, "alice", "nested.flag", [True])
        assert store.latest(table, "alice")["id"] == f"{table}-1"
        assert store.owners(table) == ["alice"]

    before = store.changes()
    store.put("items", "alice", record("I-base", status="active"), insert=True)
    assert store.changes() != before
    with pytest.raises(ValueError, match="Unknown storage table"):
        store.all("not_a_table", "alice")

    with pytest.raises(RuntimeError, match="outer rollback"):
        with store.transaction():
            store.put("items", "alice", record("I-rollback"), insert=True)
            raise RuntimeError("outer rollback")
    assert not store.where("items", "alice", "id", ["I-rollback"])

    with store.transaction():
        store.put("items", "alice", record("I-kept"), insert=True)
        with pytest.raises(RuntimeError, match="attempt failed"):
            with store.attempt():
                store.put("items", "alice", record("I-attempt-rollback"), insert=True)
                raise RuntimeError("attempt failed")
    assert store.where("items", "alice", "id", ["I-kept"])
    assert not store.where("items", "alice", "id", ["I-attempt-rollback"])

    with store.preview():
        store.put("items", "alice", record("I-preview"), insert=True)
        assert store.where("items", "alice", "id", ["I-preview"])
    assert not store.where("items", "alice", "id", ["I-preview"])

    store.put("events", "alice", record("E-old"), insert=True)
    store.replace("alice", {
        "events": [record("E-new")],
        "items": [record("I-replacement", status="active")],
        "canvases": [record("C-replacement")],
    })
    assert [row["id"] for row in store.all("events", "alice")] == ["E-new"]
    assert [row["id"] for row in store.all("items", "alice")] == ["I-replacement"]
    assert [row["id"] for row in store.all("canvases", "alice")] == ["C-replacement"]
    with pytest.raises(ValueError, match="Events can only be appended"):
        store.put("events", "alice", record("E-new"))
    assert store.health_stats()["tables"]["canvases"]["rows"] == 1
    store.close()


def test_sqlite_store_directory_export_import_includes_platform_tables(tmp_path):
    store = SQLiteStore(tmp_path / "source.sqlite3")
    service = Tripwright(store)
    plan = deepcopy(example()["trip"])
    plan["days"] = [plan["days"][0]]
    plan["bookings"] = []
    turn = service.turn("alice", "创建示例行程。", "seed")
    draft = service.propose("alice", ctx_id=turn["ctx_id"], base_version=0, plan=plan, idempotency_key="seed")
    service.commit("alice", draft["draft_id"], "seed", accept_unverified=True)
    store.put("canvases", "alice", record("C-fiction", spec={"fixture": True}), insert=True)
    directory = store.export("alice", tmp_path / "export")
    assert (directory / "ledger" / "canvases.jsonl").exists()

    restored_store = SQLiteStore(tmp_path / "restored.sqlite3")
    restored_store.import_directory("alice", directory)
    assert restored_store.all("events", "alice") == store.all("events", "alice")
    assert restored_store.all("canvases", "alice") == store.all("canvases", "alice")
    with pytest.raises(ValueError, match="empty"):
        restored_store.import_directory("alice", directory)
    service.jobs.stop()
    store.close()
    restored_store.close()


class FakeCursor:
    def __init__(self, sql):
        self.sql = sql

    def fetchone(self):
        if "pg_current_snapshot" in self.sql:
            return ("20:20:",)
        if "pg_database_size" in self.sql:
            return (0,)
        if self.sql.startswith("SELECT count(*), COALESCE"):
            return (0, 0)
        if self.sql.startswith("SELECT count(DISTINCT owner)"):
            return (0,)
        return None

    def fetchall(self):
        return []


class FakeConnection:
    def __init__(self):
        self.log = []

    def execute(self, sql, params=()):
        self.log.append((sql, params))
        return FakeCursor(sql)

    def commit(self):
        self.log.append(("COMMIT", ()))

    def rollback(self):
        self.log.append(("ROLLBACK", ()))


class FakeCheckout:
    def __init__(self, connection):
        self.connection = connection

    def __enter__(self):
        return self.connection

    def __exit__(self, exc_type, exc, traceback):
        return False


class FakePool:
    instances = []

    def __init__(self, dsn, *, kwargs, min_size, max_size, **extra):
        self.dsn = dsn
        self.kwargs = kwargs
        self.min_size = min_size
        self.max_size = max_size
        self.extra = extra
        self.connection_instance = FakeConnection()
        self.closed = False
        FakePool.instances.append(self)

    def connection(self):
        return FakeCheckout(self.connection_instance)

    def get_stats(self):
        return {"pool_size": 2, "pool_available": 1, "pool_max": self.max_size}

    def close(self):
        self.closed = True


def postgres_fixture():
    FakePool.instances = []
    store = PostgresStore("postgresql://fixture.invalid/db", pool_factory=FakePool)
    return store, FakePool.instances[-1]


def statements(pool):
    return [sql for sql, _ in pool.connection_instance.log]


def test_postgres_pool_defaults_schema_and_standard_sql_are_offline_verifiable(monkeypatch):
    monkeypatch.delenv("TRIPWRIGHT_PG_POOL_MAX_SIZE", raising=False)
    store, pool = postgres_fixture()
    assert pool.kwargs["prepare_threshold"] is None
    assert pool.kwargs["autocommit"] is True
    assert pool.max_size == 8
    schema = "\n".join(statements(pool)).lower()
    for table in ALL_TABLES:
        assert f"create table if not exists {table}" in schema
    assert "jsonb" in schema
    assert "supabase" not in schema and "aiven" not in schema and "turso" not in schema
    assert "auth." not in schema and "rls" not in schema
    assert "pg_advisory" not in schema

    pool.connection_instance.log.clear()
    store.put("items", "alice", record("I-pg", status="active"))
    insert_sql, params = pool.connection_instance.log[-1]
    assert insert_sql.startswith("INSERT INTO items(owner,id,payload)")
    assert "ON CONFLICT (owner,id) DO UPDATE SET payload=excluded.payload" in insert_sql
    assert params[0:2] == ("alice", "I-pg")
    with pytest.raises(ValueError, match="Events can only be appended"):
        store.put("events", "alice", record("E-update"))
    store.close()
    assert pool.closed


def test_postgres_pool_max_size_can_come_from_environment(monkeypatch):
    monkeypatch.setenv("TRIPWRIGHT_PG_POOL_MAX_SIZE", "12")
    store, pool = postgres_fixture()
    assert pool.max_size == 12
    store.close()


def test_postgres_where_latest_replace_and_transaction_state_machine():
    store, pool = postgres_fixture()
    log = pool.connection_instance.log
    log.clear()

    store.where("jobs", "alice", "payload.state", ["queued", "running", 3, True])
    where_sql, where_params = log[-1]
    assert "payload->'payload'->'state'" in where_sql
    assert "%s::jsonb" in where_sql
    assert where_params == ("alice", encode("queued"), encode("running"), encode(3), encode(True))
    with pytest.raises(ValueError, match="Unknown storage field"):
        store.where("jobs", "alice", "state;drop", ["queued"])

    store.latest("contexts", "alice", field="first_text")
    latest_sql, _ = log[-1]
    assert "payload->>'first_text' IS NOT NULL" in latest_sql
    assert "ORDER BY payload->>'created_at' DESC NULLS LAST, seq DESC LIMIT 1" in latest_sql

    store.highest("versions", "alice", "number")
    assert "ORDER BY (payload->>'number')::numeric DESC NULLS LAST LIMIT 1" in log[-1][0]

    log.clear()
    with store.attempt():
        pass
    assert [sql for sql, _ in log] == [
        "BEGIN",
        "SELECT pg_advisory_xact_lock(%s)",
        "SAVEPOINT attempt",
        "RELEASE attempt",
        "COMMIT",
    ]

    log.clear()
    with pytest.raises(RuntimeError, match="fail inside"):
        with store.attempt():
            raise RuntimeError("fail inside")
    assert ("ROLLBACK TO attempt", ()) in log
    assert ("RELEASE attempt", ()) in log
    assert log[-1] == ("ROLLBACK", ())

    log.clear()
    with store.preview():
        pass
    assert ("SAVEPOINT preview_changes", ()) in log
    assert ("ROLLBACK TO preview_changes", ()) in log
    assert ("RELEASE preview_changes", ()) in log
    assert log[-1] == ("COMMIT", ())

    log.clear()
    store.replace("alice", {"events": [record("E-replaced")], "items": [record("I-replaced")]})
    sqls = [sql for sql, _ in log]
    assert sqls[0] == "BEGIN"
    assert "SET LOCAL tripwright.allow_event_replace = 'on'" in sqls
    assert "DELETE FROM events WHERE owner=%s" in sqls
    assert "INSERT INTO events(owner,id,payload) VALUES(%s,%s,%s)" in sqls
    assert sqls[-1] == "COMMIT"
    store.close()


class FakePostgresStore:
    def __init__(self):
        self.rows = {}
        self.backend_name = "postgres"
        self.closed = False

    def owners(self, table):
        return sorted({owner for candidate_table, owner in self.rows if candidate_table == table})

    def all(self, table, owner):
        return deepcopy(self.rows.get((table, owner), []))

    def replace(self, owner, tables):
        for table, records in tables.items():
            self.rows[(table, owner)] = deepcopy(records)

    def close(self):
        self.closed = True


def seed_store(store):
    store.put("events", "alice", record("E-fiction", received=dict(text="虚构消息")), insert=True)
    store.put("items", "alice", record("I-fiction", status="active", nested=dict(amount=1200)), insert=True)
    store.put("canvases", "alice", record("C-fiction", spec=dict(title="虚构画布")), insert=True)
    store.put("users", "alice", record("U-fiction", display_name="虚构用户"), insert=True)


def test_migrate_store_sqlite_to_sqlite_is_verified_and_idempotent():
    source = SQLiteStore(":memory:")
    destination = SQLiteStore(":memory:")
    seed_store(source)
    first = migrate_store(source, destination)
    assert first.verified and first.records_copied == 4
    assert destination.all("canvases", "alice") == source.all("canvases", "alice")
    snapshot_after_first = read_all(destination)
    second = migrate_store(source, destination)
    assert second.verified
    assert read_all(destination) == snapshot_after_first
    assert len(destination.all("events", "alice")) == 1
    source.close()
    destination.close()


def read_all(store):
    return {table: store.all(table, "alice") for table in ALL_TABLES}


def test_migrate_store_sqlite_fake_postgres_round_trip_and_snapshot(tmp_path):
    sqlite_source = SQLiteStore(":memory:")
    seed_store(sqlite_source)
    fake_pg = FakePostgresStore()
    report = migrate_store(sqlite_source, fake_pg)
    assert report.records_copied == 4
    assert fake_pg.all("users", "alice")[0]["display_name"] == "虚构用户"

    sqlite_roundtrip = SQLiteStore(":memory:")
    migrate_store(fake_pg, sqlite_roundtrip)
    assert read_all(sqlite_roundtrip) == read_all(sqlite_source)

    sqlite_source.put("items", "../x", record("I-unsafe-owner"), insert=True)
    snapshot = export_snapshot(sqlite_source, tmp_path / "snapshot")
    assert snapshot["records"] == 5
    assert all(path.name not in ("", ".", "..") for path in (snapshot["path"] / "owners").iterdir())
    snapshot_target = SQLiteStore(":memory:")
    imported = import_snapshot(snapshot_target, snapshot["path"])
    assert imported.records_copied == 5
    assert read_all(snapshot_target) == read_all(sqlite_source)
    assert snapshot_target.all("items", "../x")[0]["id"] == "I-unsafe-owner"
    sqlite_source.close()
    sqlite_roundtrip.close()
    snapshot_target.close()


def test_migrate_store_verification_detects_tampering():
    class TamperingDestination:
        def __init__(self):
            self.delegate = SQLiteStore(":memory:")

        def owners(self, table):
            return self.delegate.owners(table)

        def all(self, table, owner):
            return self.delegate.all(table, owner)

        def replace(self, owner, tables):
            self.delegate.replace(owner, tables)
            self.delegate.put("items", owner, record("tampered-row"), insert=True)

        def close(self):
            self.delegate.close()

    source = SQLiteStore(":memory:")
    seed_store(source)
    destination = TamperingDestination()
    with pytest.raises(MigrationVerificationError, match="items"):
        migrate_store(source, destination)
    source.close()
    destination.close()


class StatsStore:
    def __init__(self, stats):
        self.stats = stats

    def health_stats(self):
        return self.stats


def monitor_with(stats):
    return DatabaseMonitor(StatsStore(stats))


def test_database_monitor_healthy_capacity_pool_and_p95_thresholds():
    healthy = monitor_with({
        "backend": "postgres", "active_connections": 1, "pool_max_size": 8,
        "database_bytes": 10 * 1024 * 1024, "unique_owners": 2, "tables": {},
    })
    healthy.record("get", 20)
    assert healthy.evaluate().status == "healthy"

    overloaded = monitor_with({
        "backend": "postgres", "active_connections": 6, "pool_max_size": 8,
        "database_bytes": 10 * 1024 * 1024, "unique_owners": 2, "tables": {},
    })
    overloaded.record("get", 20)
    overloaded_report = overloaded.evaluate()
    assert overloaded_report.status == "switch_recommended"
    assert any("connection pool" in reason for reason in overloaded_report.reasons)
    assert overloaded_report.recommended_targets

    capacity = monitor_with({
        "backend": "postgres", "active_connections": 1, "pool_max_size": 8,
        "database_bytes": int(500 * 1024 * 1024 * 0.76), "unique_owners": 2, "tables": {},
    })
    capacity.record("get", 20)
    capacity_report = capacity.evaluate()
    assert capacity_report.status == "switch_recommended"
    assert any("database size" in reason for reason in capacity_report.reasons)

    slow = monitor_with({
        "backend": "postgres", "active_connections": 1, "pool_max_size": 8,
        "database_bytes": 10 * 1024 * 1024, "unique_owners": 2, "tables": {},
    })
    slow.record("get", 600)
    slow_report = slow.evaluate()
    assert slow_report.status == "switch_recommended"
    assert any("p95 latency" in reason for reason in slow_report.reasons)


def test_database_monitor_idle_watch_and_wrapped_operation_counts(tmp_path):
    store = SQLiteStore(tmp_path / "monitor.sqlite3")
    store.put("items", "alice", record("I-monitor"), insert=True)
    now = [1_000_000.0]
    monitor = DatabaseMonitor(store, clock=lambda: now[0])
    assert monitor.get("items", "alice", "I-monitor")["id"] == "I-monitor"
    assert monitor.operation_counts["read"] == 1
    now[0] += 8 * 86400
    report = monitor.evaluate()
    assert report.status == "watch"
    assert any("keepalive" in reason for reason in report.reasons)
    store.close()


def test_open_store_sqlite_paths_never_import_psycopg(monkeypatch, tmp_path):
    real_import = __import__

    def guarded_import(name, *args, **kwargs):
        if name.startswith("psycopg"):
            raise AssertionError("psycopg must not be imported for SQLite")
        return real_import(name, *args, **kwargs)

    monkeypatch.setattr("builtins.__import__", guarded_import)
    memory_store = open_store(":memory:")
    memory_store.put("items", "alice", record("I-memory"), insert=True)
    assert memory_store.get("items", "alice", "I-memory")["id"] == "I-memory"
    memory_store.close()
    file_store = open_store(f"sqlite:///{tmp_path / 'url.sqlite3'}")
    assert file_store.backend_name == "sqlite"
    file_store.close()


def test_g5_snapshot_corruption_traversal_and_unknown_owner_preserve_target(tmp_path):
    import yaml

    src = SQLiteStore(tmp_path / "src.sqlite")
    dst = SQLiteStore(tmp_path / "dst.sqlite")
    for idx in range(3):
        src.put("events", "alice", record(f"E-{idx}", kind="note"), insert=True)
        dst.put("events", "alice", record(f"OLD-{idx}", kind="old"), insert=True)
    snap_dir = tmp_path / "snap"
    export_snapshot(src, snap_dir, owners=["alice"])

    # 1. Missing table file rejected; target preserved
    snap_missing = tmp_path / "snap_missing"
    export_snapshot(src, snap_missing, owners=["alice"])
    m1 = yaml.safe_load((snap_missing / "manifest.yaml").read_text(encoding="utf-8"))
    (snap_missing / "owners" / m1["owner_directories"]["alice"] / "events.jsonl").unlink()
    with pytest.raises(MigrationVerificationError):
        import_snapshot(dst, snap_missing, owners=["alice"])
    assert len(dst.all("events", "alice")) == 3

    # 2. Tampered content rejected; target preserved
    snap_tamper = tmp_path / "snap_tamper"
    export_snapshot(src, snap_tamper, owners=["alice"])
    m2 = yaml.safe_load((snap_tamper / "manifest.yaml").read_text(encoding="utf-8"))
    p = snap_tamper / "owners" / m2["owner_directories"]["alice"] / "events.jsonl"
    p.write_text(p.read_text(encoding="utf-8").replace("E-0", "E-HACK"), encoding="utf-8")
    with pytest.raises(MigrationVerificationError):
        import_snapshot(dst, snap_tamper, owners=["alice"])
    assert len(dst.all("events", "alice")) == 3

    # 3. Manifest path traversal rejected
    snap_trav = tmp_path / "snap_trav"
    export_snapshot(src, snap_trav, owners=["alice"])
    mf = snap_trav / "manifest.yaml"
    data = yaml.safe_load(mf.read_text(encoding="utf-8"))
    data["owner_directories"]["alice"] = "../../outside"
    mf.write_text(yaml.safe_dump(data), encoding="utf-8")
    with pytest.raises((MigrationVerificationError, ValueError)):
        import_snapshot(dst, snap_trav, owners=["alice"])
    assert len(dst.all("events", "alice")) == 3

    # 4. Unknown owner rejected without wiping target
    with pytest.raises((MigrationVerificationError, ValueError)):
        import_snapshot(dst, snap_dir, owners=["nonexistent"])
    assert len(dst.all("events", "alice")) == 3

    # 5. Idle threshold is 5 days (warns before Supabase 7-day pause)
    assert SwitchThresholds().inactive_after_days == 5

    # 6. Records containing Unicode line separator U+2028 round-trip cleanly through JSONL snapshots
    u2028_src = SQLiteStore(":memory:")
    u2028_dst = SQLiteStore(":memory:")
    u2028_src.put("events", "alice", record("E-U2028", kind="note", text="line1\u2028line2"), insert=True)
    snap_u2028 = tmp_path / "snap_u2028"
    export_snapshot(u2028_src, snap_u2028, owners=["alice"])
    rep_u2028 = import_snapshot(u2028_dst, snap_u2028, owners=["alice"])
    assert rep_u2028.verified is True
    assert u2028_dst.all("events", "alice")[0]["text"] == "line1\u2028line2"
    u2028_src.close()
    u2028_dst.close()

    src.close()
    dst.close()

