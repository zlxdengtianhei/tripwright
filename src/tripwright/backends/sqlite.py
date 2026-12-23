from __future__ import annotations

from pathlib import Path
from typing import Any

from tripwright.backends.common import export_owner, import_owner
from tripwright.ports.storage import ALL_TABLES, PLATFORM_TABLES
from tripwright.storage import Store


class SQLiteStore(Store):
    """The existing zero-dependency SQLite store, extended behind the same seam with platform tables."""

    tables = ALL_TABLES

    def __init__(self, path: str | Path = ":memory:", *, read_only: bool = False):
        super().__init__(path, read_only=read_only)
        if not read_only:
            for table in PLATFORM_TABLES:
                self.connection.execute(
                    f"CREATE TABLE IF NOT EXISTS {table} (id TEXT NOT NULL, owner TEXT NOT NULL, payload TEXT NOT NULL, PRIMARY KEY(owner,id))"
                )

    @property
    def backend_name(self) -> str:
        return "sqlite"

    def _table(self, table: str):
        if table not in ALL_TABLES:
            raise ValueError("Unknown storage table")

    def export(self, owner: str, destination: str | Path) -> Path:
        return export_owner(self, owner, destination, ALL_TABLES)

    def import_directory(self, owner: str, source: str | Path):
        import_owner(self, owner, source, ALL_TABLES)

    def health_stats(self) -> dict[str, Any]:
        tables = {}
        with self.lock:
            for table in ALL_TABLES:
                try:
                    rows, bytes_used = self.connection.execute(
                        f"SELECT count(*), COALESCE(sum(length(cast(payload as blob))), 0) FROM {table}"
                    ).fetchone()
                except Exception:
                    rows, bytes_used = 0, 0
                tables[table] = {"rows": rows, "estimated_bytes": bytes_used}
            page_count = self.connection.execute("PRAGMA page_count").fetchone()[0]
            page_size = self.connection.execute("PRAGMA page_size").fetchone()[0]
        owners = set()
        for table in ALL_TABLES:
            try:
                owners.update(self.owners(table))
            except Exception:
                pass
        return {
            "backend": self.backend_name,
            "path": self.path,
            "active_connections": 1,
            "pool_max_size": 1,
            "pool_in_use": 1,
            "database_bytes": page_count * page_size,
            "tables": tables,
            "unique_owners": len(owners),
        }
