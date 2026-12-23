"""CopyBridge queue and immutable review history, isolated from itinerary storage."""
from __future__ import annotations

import json
import sqlite3
import threading
from collections.abc import Callable
from contextlib import contextmanager
from dataclasses import asdict, dataclass, field, replace
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterator, Literal, Protocol

ProposalKind = Literal[
    "requirement",
    "verification_todo",
    "candidate_place",
    "schedule_suggestion",
    "raw_note_requirement",
]
Decision = Literal["approve", "reject"]
ReviewStatus = Literal["approved", "rejected"]


@dataclass(frozen=True)
class BridgeProposalItem:
    kind: ProposalKind
    summary: str
    day: str | None = None
    details: dict[str, Any] = field(default_factory=dict)
    status: Literal["pending_review"] = "pending_review"

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass(frozen=True)
class ParsedBridgeImport:
    trip_id: str | None
    mode: Literal["structured_json", "structured_yaml", "raw_note_fallback"]
    status: Literal["pending_review", "blocked_privacy"]
    items: list[BridgeProposalItem]
    summary: str
    sanitized_text: str
    warnings: list[str]
    privacy_findings: list[tuple[int, str]]
    auto_applied: bool = False

    def to_dict(self) -> dict[str, Any]:
        return {
            "trip_id": self.trip_id,
            "mode": self.mode,
            "status": self.status,
            "items": [item.to_dict() for item in self.items],
            "summary": self.summary,
            "sanitized_text": self.sanitized_text,
            "warnings": list(self.warnings),
            "privacy_findings": [{"line": line, "category": cat} for line, cat in self.privacy_findings],
            "auto_applied": self.auto_applied,
        }


@dataclass(frozen=True)
class PendingImportRecord:
    import_id: str
    user_id: str
    trip_id: str
    created_at: str
    parsed: ParsedBridgeImport

    def to_dict(self) -> dict[str, Any]:
        return {
            "import_id": self.import_id,
            "user_id": self.user_id,
            "trip_id": self.trip_id,
            "created_at": self.created_at,
            "parsed": self.parsed.to_dict(),
        }


@dataclass(frozen=True)
class ReviewedImportRecord(PendingImportRecord):
    decision: Decision
    status: ReviewStatus
    reviewed_at: str

    def to_dict(self) -> dict[str, Any]:
        return {**super().to_dict(), "decision": self.decision, "status": self.status, "reviewed_at": self.reviewed_at}


class CopyBridgeStorePort(Protocol):
    def record_import(self, record: PendingImportRecord) -> None: ...
    def list_pending(self, user_id: str, trip_id: str | None = None) -> list[PendingImportRecord]: ...
    def count_pending(self) -> int: ...
    def review_pending(
        self, user_id: str, trip_id: str, import_id: str, decision: Decision,
    ) -> ReviewedImportRecord | None: ...
    def list_history(
        self, user_id: str, trip_id: str | None = None, *, status: ReviewStatus | None = None,
    ) -> list[ReviewedImportRecord]: ...
    def reassign_owner(self, from_user_id: str, to_user_id: str) -> int: ...
    def rename_trip(self, user_id: str, trip_id: str, new_trip_id: str) -> int: ...
    def erase(self, user_id: str, trip_id: str | None = None, *, until: str = "9999") -> None: ...
    def close(self) -> None: ...


def _status(decision: Decision) -> ReviewStatus:
    if decision not in ("approve", "reject"):
        raise ValueError("decision must be 'approve' or 'reject'")
    return "approved" if decision == "approve" else "rejected"


class InMemoryCopyBridgeStore:
    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._pending: dict[str, PendingImportRecord] = {}
        self._history: dict[str, ReviewedImportRecord] = {}

    def record_import(self, record: PendingImportRecord) -> None:
        with self._lock:
            if record.import_id in self._pending or record.import_id in self._history:
                raise ValueError("Duplicate import ID")
            self._pending[record.import_id] = record

    def list_pending(self, user_id: str, trip_id: str | None = None) -> list[PendingImportRecord]:
        with self._lock:
            return [r for r in self._pending.values() if r.user_id == user_id and (trip_id is None or r.trip_id == trip_id)]

    def count_pending(self) -> int:
        with self._lock:
            return len(self._pending)

    def review_pending(
        self, user_id: str, trip_id: str, import_id: str, decision: Decision,
    ) -> ReviewedImportRecord | None:
        status = _status(decision)
        with self._lock:
            row = self._pending.get(import_id)
            if row is None or row.user_id != user_id or row.trip_id != trip_id:
                return None
            reviewed = ReviewedImportRecord(
                row.import_id, user_id, trip_id, row.created_at, row.parsed,
                decision, status, datetime.now(timezone.utc).isoformat(),
            )
            self._history[import_id] = reviewed
            del self._pending[import_id]
            return reviewed

    def list_history(
        self, user_id: str, trip_id: str | None = None, *, status: ReviewStatus | None = None,
    ) -> list[ReviewedImportRecord]:
        with self._lock:
            return [
                r for r in reversed(self._history.values())
                if r.user_id == user_id and (trip_id is None or r.trip_id == trip_id)
                and (status is None or r.status == status)
            ]

    def reassign_owner(self, from_user_id: str, to_user_id: str) -> int:
        return self._change(lambda row: row.user_id == from_user_id, user_id=to_user_id)

    def rename_trip(self, user_id: str, trip_id: str, new_trip_id: str) -> int:
        return self._change(lambda row: (row.user_id, row.trip_id) == (user_id, trip_id), trip_id=new_trip_id)

    def erase(self, user_id: str, trip_id: str | None = None, *, until: str = "9999") -> None:
        with self._lock:
            for records in (self._pending, self._history):
                for key, row in list(records.items()):
                    if row.user_id == user_id and trip_id in (None, row.trip_id) and row.created_at <= until:
                        del records[key]

    def _change(self, chosen: Callable[[PendingImportRecord], bool], **fields: str) -> int:
        with self._lock:
            moved = 0
            for records in (self._pending, self._history):
                for key, row in records.items():
                    if chosen(row):
                        records[key] = replace(row, **fields)
                        moved += 1
            return moved

    def close(self) -> None:
        pass


_TABLE = """
CREATE TABLE IF NOT EXISTS copy_bridge_imports (
    import_id TEXT PRIMARY KEY,
    user_id TEXT NOT NULL,
    trip_id TEXT NOT NULL,
    status TEXT NOT NULL CHECK (status IN ('pending_review', 'approved', 'rejected')),
    created_at TEXT NOT NULL,
    reviewed_at TEXT,
    decision TEXT CHECK (decision IN ('approve', 'reject')),
    parsed_json TEXT NOT NULL
)
"""
_INDEX = """CREATE INDEX IF NOT EXISTS idx_copy_bridge_owner_trip_status_created
            ON copy_bridge_imports (user_id, trip_id, status, created_at)"""
_FIELDS = "import_id, user_id, trip_id, created_at, parsed_json"
_REVIEW_FIELDS = _FIELDS + ", decision, status, reviewed_at"


def _parse(payload: str) -> ParsedBridgeImport:
    data = json.loads(payload)
    data["items"] = [BridgeProposalItem(**item) for item in data["items"]]
    data["privacy_findings"] = [(f["line"], f["category"]) for f in data["privacy_findings"]]
    return ParsedBridgeImport(**data)


def _reviewed(row: tuple) -> ReviewedImportRecord:
    return ReviewedImportRecord(*row[:4], _parse(row[4]), *row[5:])


class _SqlCopyBridgeStore:
    """One autocommit statement per operation. The database arbitrates competing reviews."""

    _postgres = False

    def __init__(self, connection: Any) -> None:
        self._conn = connection
        self._lock = threading.Lock()
        try:
            if not self._postgres:
                self._execute("PRAGMA journal_mode=WAL")
                self._execute("PRAGMA secure_delete=ON")
            self._execute(_TABLE)
            self._execute(_INDEX)
        except Exception:
            self.close()
            raise

    @contextmanager
    def _cursor(self, sql: str, args: tuple = ()) -> Iterator[Any]:
        with self._lock:
            try:
                cur = self._conn.cursor()
                try:
                    cur.execute(sql.replace("?", "%s") if self._postgres else sql, args)
                    yield cur
                finally:
                    cur.close()
            except Exception:
                if self._postgres:
                    raise RuntimeError("CopyBridge PostgreSQL operation failed") from None
                raise

    def _execute(self, sql: str, args: tuple = ()) -> int:
        with self._cursor(sql, args) as cur:
            return cur.rowcount

    def close(self) -> None:
        with self._lock:
            self._conn.close()

    def record_import(self, record: PendingImportRecord) -> None:
        self._execute(
            f"INSERT INTO copy_bridge_imports ({_FIELDS}, status) VALUES (?, ?, ?, ?, ?, 'pending_review')",
            (record.import_id, record.user_id, record.trip_id, record.created_at,
             json.dumps(record.parsed.to_dict(), ensure_ascii=False)),
        )

    def list_pending(self, user_id: str, trip_id: str | None = None) -> list[PendingImportRecord]:
        sql = f"SELECT {_FIELDS} FROM copy_bridge_imports WHERE user_id = ? AND status = 'pending_review'"
        args = (user_id,)
        if trip_id is not None:
            sql += " AND trip_id = ?"
            args += (trip_id,)
        with self._cursor(sql + " ORDER BY created_at, import_id", args) as cur:
            return [PendingImportRecord(*row[:4], _parse(row[4])) for row in cur]

    def count_pending(self) -> int:
        with self._cursor("SELECT COUNT(*) FROM copy_bridge_imports WHERE status = 'pending_review'") as cur:
            return cur.fetchone()[0]

    def review_pending(
        self, user_id: str, trip_id: str, import_id: str, decision: Decision,
    ) -> ReviewedImportRecord | None:
        with self._cursor(
            f"""UPDATE copy_bridge_imports SET decision = ?, status = ?, reviewed_at = ?
                WHERE import_id = ? AND user_id = ? AND trip_id = ? AND status = 'pending_review'
                RETURNING {_REVIEW_FIELDS}""",
            (decision, _status(decision), datetime.now(timezone.utc).isoformat(), import_id, user_id, trip_id),
        ) as cur:
            row = cur.fetchone()
            return _reviewed(row) if row else None

    def list_history(
        self, user_id: str, trip_id: str | None = None, *, status: ReviewStatus | None = None,
    ) -> list[ReviewedImportRecord]:
        sql = f"SELECT {_REVIEW_FIELDS} FROM copy_bridge_imports WHERE user_id = ? AND status IN ('approved', 'rejected')"
        args = (user_id,)
        if trip_id is not None:
            sql += " AND trip_id = ?"
            args += (trip_id,)
        if status is not None:
            sql += " AND status = ?"
            args += (status,)
        with self._cursor(sql + " ORDER BY reviewed_at DESC, import_id DESC", args) as cur:
            return [_reviewed(row) for row in cur]

    def reassign_owner(self, from_user_id: str, to_user_id: str) -> int:
        return self._execute("UPDATE copy_bridge_imports SET user_id = ? WHERE user_id = ?", (to_user_id, from_user_id))

    def rename_trip(self, user_id: str, trip_id: str, new_trip_id: str) -> int:
        return self._execute("UPDATE copy_bridge_imports SET trip_id = ? WHERE user_id = ? AND trip_id = ?", (new_trip_id, user_id, trip_id))

    def erase(self, user_id: str, trip_id: str | None = None, *, until: str = "9999") -> None:
        """Remove one person's replies, or those of one trip. ``until`` spares a later trip of the same name."""
        sql, args = "DELETE FROM copy_bridge_imports WHERE user_id = ? AND created_at <= ?", (user_id, until)
        if trip_id is not None:
            sql, args = sql + " AND trip_id = ?", (*args, trip_id)
        self._execute(sql, args)
        if not self._postgres:
            self._execute("PRAGMA wal_checkpoint(TRUNCATE)")


class SqliteCopyBridgeStore(_SqlCopyBridgeStore):
    def __init__(self, db_path: Path | str) -> None:
        super().__init__(sqlite3.connect(db_path, check_same_thread=False, isolation_level=None))


class PostgresCopyBridgeStore(_SqlCopyBridgeStore):
    _postgres = True

    def __init__(self, dsn: str, *, prepare_threshold: int | None = None) -> None:
        try:
            import psycopg

            connection = psycopg.connect(dsn, autocommit=True, prepare_threshold=prepare_threshold)
        except Exception:
            raise RuntimeError("CopyBridge PostgreSQL connection failed") from None
        super().__init__(connection)


def open_copy_bridge_store(
    target: str | Path | None, *, prepare_threshold: int | None = None,
) -> CopyBridgeStorePort:
    if not target:
        return InMemoryCopyBridgeStore()
    if str(target).startswith(("postgres://", "postgresql://")):
        return PostgresCopyBridgeStore(str(target), prepare_threshold=prepare_threshold)
    return SqliteCopyBridgeStore(target)
