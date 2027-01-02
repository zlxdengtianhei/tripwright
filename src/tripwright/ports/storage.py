from __future__ import annotations

from contextlib import AbstractContextManager
from pathlib import Path
from typing import Any, Protocol, runtime_checkable
from urllib.parse import unquote, urlparse

from tripwright.storage import TABLES, UNSET


CORE_TABLES = TABLES
PLATFORM_TABLES = ("users", "user_identities", "short_links", "allowance")
ALL_TABLES = CORE_TABLES + PLATFORM_TABLES


@runtime_checkable
class StoragePort(Protocol):
    """The synchronous document-ledger seam used by the service core.

    Implementations keep one JSON document per ``(owner, id)`` row.  Insertion order is observable through ``all`` and
    ``where``; ``transaction`` groups writes, ``attempt`` rolls back a failed unit, and ``preview`` always rolls back.

    The core calls nothing on a store that is not declared here.
    """

    @property
    def backend_name(self) -> str: ...
    @property
    def lock(self) -> AbstractContextManager[Any]: ...

    def transaction(self) -> AbstractContextManager[Any]: ...
    def read_transaction(self) -> AbstractContextManager[Any]: ...
    def attempt(self) -> AbstractContextManager[Any]: ...
    def preview(self) -> AbstractContextManager[Any]: ...
    def all(self, table: str, owner: str) -> list[dict]: ...
    def where(self, table: str, owner: str, field: str, values) -> list[dict]: ...
    def web_evidence(self, owner: str, *, web_type: str | None = None, date=UNSET, place_id=UNSET,
                     bound_types: tuple[str, ...] | None = None) -> list[dict]: ...
    def latest(self, table: str, owner: str, field: str | None = None) -> dict | None: ...
    def highest(self, table: str, owner: str, field: str) -> dict | None: ...
    def changes(self) -> tuple[int, Any]: ...
    def get(self, table: str, owner: str, record_id: str) -> dict: ...
    def put(self, table: str, owner: str, record: dict, *, insert: bool = False) -> None: ...
    def replace(self, owner: str, tables: dict[str, list[dict]]) -> None: ...
    def erase(self, owner: str) -> None: ...
    def owners(self, table: str) -> list[str]: ...
    def close(self) -> None: ...
    def export(self, owner: str, destination: str | Path) -> Path: ...
    def import_directory(self, owner: str, source: str | Path) -> None: ...
    def health_stats(self) -> dict[str, Any]: ...


def _sqlite_path(value: str) -> str:
    if value == ":memory:":
        return value
    parsed = urlparse(value)
    if parsed.scheme != "sqlite":
        return value
    if parsed.netloc not in ("", "localhost"):
        raise ValueError("sqlite:// paths must be local")
    path = unquote(parsed.path)
    if path == "/:memory:":
        return ":memory:"
    if not path:
        raise ValueError("sqlite:// URL has no path")
    return path


def open_store(dsn_or_path: str | Path, *, read_only: bool = False, pool_max_size: int = 8, **kwargs) -> StoragePort:
    """Open the storage backend selected by a local path, ``sqlite://`` URL, or standard PostgreSQL DSN.

    PostgreSQL support is imported only after a PostgreSQL URL is seen, so a self-hosted SQLite installation does not
    need ``psycopg`` or ``psycopg_pool`` at all.
    """
    text = str(dsn_or_path)
    if text.startswith(("postgresql://", "postgres://")):
        from tripwright.backends.postgres import PostgresStore

        return PostgresStore(text, read_only=read_only, pool_max_size=pool_max_size, **kwargs)
    from tripwright.backends.sqlite import SQLiteStore

    return SQLiteStore(_sqlite_path(text), read_only=read_only, **kwargs)
