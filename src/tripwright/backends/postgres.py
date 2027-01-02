from __future__ import annotations

import json
import os
import threading
from contextlib import contextmanager
from pathlib import Path
from typing import Any

from tripwright.backends.common import export_owner, import_owner
from tripwright.ports.storage import ALL_TABLES
from tripwright.storage import UNSET, Erased, encode

_LOCK_KEY = 731947250


class PostgresStore:
    """Plain-PostgreSQL ``StoragePort`` implementation.

    It uses only PostgreSQL protocol and SQL: no hosted-vendor SDK, extension, auth rule, or control-plane API.  The
    connection pool defaults to prepared statements disabled, which is required by transaction-mode poolers such as
    Supavisor on port 6543, and stays small enough for free PostgreSQL plans unless the operator raises it explicitly.
    """

    def __init__(self, dsn: str, *, read_only: bool = False, pool_max_size: int = 8, min_size: int = 1,
                 prepare_threshold: int | None = None, connect_kwargs: dict[str, Any] | None = None,
                 pool_factory=None, **pool_kwargs):
        self.dsn = dsn
        self.read_only = read_only
        if pool_max_size == 8 and os.environ.get("TRIPWRIGHT_PG_POOL_MAX_SIZE"):
            pool_max_size = int(os.environ["TRIPWRIGHT_PG_POOL_MAX_SIZE"])
        self.pool_max_size = pool_max_size
        self.min_size = min_size
        self.lock = threading.RLock()
        self._local = threading.local()
        self.generation = 0
        self._erased: set[str] = set()
        try:
            from psycopg.types.json import Jsonb
            from psycopg_pool import ConnectionPool
        except ImportError as error:
            if pool_factory is None:
                raise RuntimeError("PostgreSQL storage requires psycopg[binary] and psycopg_pool") from error
            Jsonb = None
            ConnectionPool = None
        self._jsonb = Jsonb
        kwargs = dict(connect_kwargs or {})
        kwargs.setdefault("autocommit", True)
        kwargs.setdefault("prepare_threshold", prepare_threshold)
        self.connect_kwargs = kwargs
        factory = pool_factory or ConnectionPool
        self.pool = factory(dsn, kwargs=kwargs, min_size=min_size, max_size=pool_max_size, **pool_kwargs)
        if not read_only:
            self._init_schema()

    @property
    def backend_name(self) -> str:
        return "postgres"

    def _table(self, table: str):
        if table not in ALL_TABLES:
            raise ValueError("Unknown storage table")

    def _parts(self, field: str) -> list[str]:
        parts = field.split(".")
        if not all(part.isidentifier() for part in parts):
            raise ValueError("Unknown storage field")
        return parts

    def _path(self, field: str) -> str:
        expression = "payload"
        for part in self._parts(field):
            expression += f"->'{part}'"
        return expression

    def _text_path(self, field: str) -> str:
        parts = self._parts(field)
        expression = "payload"
        for part in parts[:-1]:
            expression += f"->'{part}'"
        return expression + f"->>'{parts[-1]}'"

    def _json(self, value):
        if self._jsonb is not None:
            return self._jsonb(value, dumps=encode)
        return encode(value)

    @contextmanager
    def _connection(self):
        current = getattr(self._local, "connection", None)
        if current is not None:
            yield current
            return
        with self.pool.connection() as connection:
            yield connection

    def _execute(self, sql: str, params=()):
        with self._connection() as connection:
            return connection.execute(sql, params)

    def _init_schema(self):
        statements = []
        for table in ALL_TABLES:
            statements.append(
                f"CREATE TABLE IF NOT EXISTS {table} ("
                "owner TEXT NOT NULL, id TEXT NOT NULL, seq BIGSERIAL NOT NULL, payload JSONB NOT NULL, "
                "PRIMARY KEY(owner, id))"
            )
            statements.append(
                f"CREATE INDEX IF NOT EXISTS {table}_latest ON {table} "
                "(owner, (payload->>'created_at') DESC, seq DESC)"
            )
        statements.append("CREATE INDEX IF NOT EXISTS outbox_state ON outbox (owner, (payload->>'state'))")
        statements.append(
            "CREATE INDEX IF NOT EXISTS evidence_web_lookup ON evidence (owner, (payload->>'kind'), (payload->>'type'), "
            "(payload->>'date'), (payload->>'place_id'))"
        )
        statements.append(
            "CREATE OR REPLACE FUNCTION tripwright_events_guard() RETURNS trigger AS $guard$ "
            "BEGIN "
            "IF current_setting('tripwright.allow_event_replace', true) = 'on' THEN "
            "IF TG_OP = 'DELETE' THEN RETURN OLD; ELSE RETURN NEW; END IF; "
            "END IF; "
            "RAISE EXCEPTION 'events are append-only'; "
            "END; "
            "$guard$ LANGUAGE plpgsql"
        )
        statements.append("DROP TRIGGER IF EXISTS events_no_mutation ON events")
        statements.append(
            "CREATE TRIGGER events_no_mutation BEFORE UPDATE OR DELETE ON events "
            "FOR EACH ROW EXECUTE FUNCTION tripwright_events_guard()"
        )
        with self._connection() as connection:
            for statement in statements:
                connection.execute(statement)

    @contextmanager
    def transaction(self):
        if getattr(self._local, "connection", None) is not None:
            self._local.depth += 1
            try:
                yield self
            finally:
                self._local.depth -= 1
            return
        with self.lock:
            with self.pool.connection() as connection:
                self._local.connection = connection
                self._local.depth = 1
                try:
                    connection.execute("BEGIN")
                    connection.execute("SELECT pg_advisory_xact_lock(%s)", (_LOCK_KEY,))
                    try:
                        yield self
                    except BaseException:
                        connection.rollback()
                        raise
                    else:
                        connection.commit()
                finally:
                    self._local.connection = None
                    self._local.depth = 0

    @contextmanager
    def read_transaction(self):
        if getattr(self._local, "connection", None) is not None:
            self._local.depth += 1
            try:
                yield self
            finally:
                self._local.depth -= 1
            return
        with self.pool.connection() as connection:
            self._local.connection = connection
            self._local.depth = 1
            try:
                connection.execute("BEGIN TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY")
                try:
                    yield self
                finally:
                    connection.rollback()
            finally:
                self._local.connection = None
                self._local.depth = 0

    @contextmanager
    def attempt(self):
        """A savepoint-protected write unit, including inside a flat outer transaction."""
        with self.transaction():
            self._execute("SAVEPOINT attempt")
            try:
                yield
            except BaseException:
                self._execute("ROLLBACK TO attempt")
                self._execute("RELEASE attempt")
                raise
            self._execute("RELEASE attempt")

    @contextmanager
    def preview(self):
        with self.transaction():
            self._execute("SAVEPOINT preview_changes")
            try:
                yield
            finally:
                self._execute("ROLLBACK TO preview_changes")
                self._execute("RELEASE preview_changes")

    def _rows(self, sql: str, params=()):
        cursor = self._execute(sql, params)
        return cursor.fetchall()

    @staticmethod
    def _decode(payload) -> dict:
        if isinstance(payload, dict):
            return payload
        return json.loads(payload)

    def all(self, table: str, owner: str) -> list[dict]:
        self._table(table)
        rows = self._rows(f"SELECT payload FROM {table} WHERE owner=%s ORDER BY seq", (owner,))
        return [self._decode(row[0]) for row in rows]

    def where(self, table: str, owner: str, field: str, values) -> list[dict]:
        self._table(table)
        path = self._path(field)
        values = list(values)
        if not values:
            return []
        marks = ",".join("%s::jsonb" for _ in values)
        rows = self._rows(
            f"SELECT payload FROM {table} WHERE owner=%s AND {self._text_path(field)} IS NOT NULL AND {path} IN ({marks}) ORDER BY seq",
            (owner, *(encode(value) for value in values)),
        )
        return [self._decode(row[0]) for row in rows]

    def web_evidence(self, owner: str, *, web_type: str | None = None, date=UNSET, place_id=UNSET,
                     bound_types: tuple[str, ...] | None = None) -> list[dict]:
        """Web rows in insertion order; an explicit None matches a missing or null date or place (as in SQLite)."""
        conditions, params = ["owner=%s", "payload->>'kind'='web'"], [owner]
        if web_type is not None:
            conditions.append("payload->>'type'=%s")
            params.append(web_type)
        if bound_types is not None:
            conditions.append("payload->>'type'=ANY(%s) AND payload->>'binding' IS NOT NULL")
            params.append(list(bound_types))
        for field, value in (("date", date), ("place_id", place_id)):
            if value is None:
                conditions.append(f"payload->>'{field}' IS NULL")
            elif value is not UNSET:
                conditions.append(f"payload->>'{field}'=%s")
                params.append(value)
        rows = self._rows(f"SELECT payload FROM evidence WHERE {' AND '.join(conditions)} ORDER BY seq", params)
        return [self._decode(row[0]) for row in rows]

    def latest(self, table: str, owner: str, field: str | None = None) -> dict | None:
        self._table(table)
        holds = ""
        if field is not None:
            holds = f" AND {self._text_path(field)} IS NOT NULL"
        cursor = self._execute(
            f"SELECT payload FROM {table} WHERE owner=%s{holds} "
            "ORDER BY payload->>'created_at' DESC NULLS LAST, seq DESC LIMIT 1", (owner,)
        )
        row = cursor.fetchone()
        return self._decode(row[0]) if row else None

    def highest(self, table: str, owner: str, field: str) -> dict | None:
        self._table(table)
        row = self._execute(
            f"SELECT payload FROM {table} WHERE owner=%s ORDER BY ({self._text_path(field)})::numeric DESC NULLS LAST LIMIT 1", (owner,)
        ).fetchone()
        return self._decode(row[0]) if row else None

    def changes(self) -> tuple[int, str]:
        """A value that differs whenever this object or another connection has written since it was last read. The
        second part is the set of transactions visible now: every commit moves it, and unlike the write-ahead log
        position any role may read it, also on a read replica."""
        return self.generation, self._execute("SELECT pg_current_snapshot()::text").fetchone()[0]

    def get(self, table: str, owner: str, record_id: str) -> dict:
        self._table(table)
        cursor = self._execute(f"SELECT payload FROM {table} WHERE owner=%s AND id=%s", (owner, record_id))
        row = cursor.fetchone()
        if row is None:
            raise ValueError(f"Unknown {table} handle")
        return self._decode(row[0])

    def _ensure_write(self):
        if self.read_only:
            raise ValueError("Store is read-only")

    def put(self, table: str, owner: str, record: dict, *, insert: bool = False):
        self._table(table)
        self._ensure_write()
        self._still_there(owner)
        statement = f"INSERT INTO {table}(owner,id,payload) VALUES(%s,%s,%s)"
        if not insert:
            if table == "events":
                raise ValueError("Events can only be appended")
            statement += " ON CONFLICT (owner,id) DO UPDATE SET payload=excluded.payload"
        self.generation += 1
        self._execute(statement, (owner, record["id"], self._json(record)))

    def replace(self, owner: str, tables: dict[str, list[dict]]):
        self._ensure_write()
        with self.transaction():
            self._still_there(owner)
            self.generation += 1
            self._execute("SET LOCAL tripwright.allow_event_replace = 'on'")
            for table, records in tables.items():
                self._table(table)
                self._execute(f"DELETE FROM {table} WHERE owner=%s", (owner,))
                for record in records:
                    self._execute(
                        f"INSERT INTO {table}(owner,id,payload) VALUES(%s,%s,%s)",
                        (owner, record["id"], self._json(record)),
                    )
            self._execute("SET LOCAL tripwright.allow_event_replace = 'off'")

    def _still_there(self, owner: str) -> None:
        if owner in self._erased:
            raise Erased("This trip was deleted")

    def erase(self, owner: str) -> None:
        """As in SQLite: remove everything of one owner and take nothing more for it. PostgreSQL reuses the space itself."""
        with self.transaction():
            if owner not in self._erased:
                self.replace(owner, {table: [] for table in ALL_TABLES})
            self._erased.add(owner)

    def owners(self, table: str) -> list[str]:
        self._table(table)
        return [row[0] for row in self._rows(f"SELECT DISTINCT owner FROM {table}")]

    def close(self):
        self.pool.close()

    def export(self, owner: str, destination: str | Path) -> Path:
        return export_owner(self, owner, destination, ALL_TABLES)

    def import_directory(self, owner: str, source: str | Path):
        self._ensure_write()
        import_owner(self, owner, source, ALL_TABLES)

    def health_stats(self) -> dict[str, Any]:
        tables = {}
        for table in ALL_TABLES:
            cursor = self._execute(f"SELECT count(*), COALESCE(sum(octet_length(payload::text)), 0) FROM {table}")
            rows, bytes_used = cursor.fetchone()
            tables[table] = {"rows": rows, "estimated_bytes": bytes_used}
        unions = " UNION ALL ".join(f"SELECT owner FROM {table}" for table in ALL_TABLES)
        cursor = self._execute(f"SELECT count(DISTINCT owner) FROM ({unions}) owners")
        unique_owners = cursor.fetchone()[0]
        cursor = self._execute("SELECT pg_database_size(current_database())")
        database_bytes = cursor.fetchone()[0]
        stats = self.pool.get_stats() if hasattr(self.pool, "get_stats") else {}
        pool_size = stats.get("pool_size", self.min_size)
        available = stats.get("pool_available", 0)
        active = max(pool_size - available, 0)
        return {
            "backend": self.backend_name,
            "active_connections": active,
            "pool_max_size": self.pool_max_size,
            "pool_in_use": active,
            "pool_stats": stats,
            "database_bytes": database_bytes,
            "tables": tables,
            "unique_owners": unique_owners,
        }
