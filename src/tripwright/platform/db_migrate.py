from __future__ import annotations

import argparse
import base64
import hashlib
import json
import time
from dataclasses import dataclass, field
from pathlib import Path

import yaml

from tripwright.ports.storage import ALL_TABLES
from tripwright.storage import encode

SNAPSHOT_FORMAT = "tripwright-storage-snapshot"
SNAPSHOT_VERSION = 1


class MigrationVerificationError(ValueError):
    pass


@dataclass
class MigrationReport:
    owners: list[str]
    tables: list[str]
    records_copied: int
    verified: bool
    source_hashes: dict[str, dict[str, str]] = field(default_factory=dict)
    destination_hashes: dict[str, dict[str, str]] = field(default_factory=dict)
    duration_seconds: float = 0.0

    def as_dict(self) -> dict:
        return {
            "owners": list(self.owners),
            "tables": list(self.tables),
            "records_copied": self.records_copied,
            "verified": self.verified,
            "source_hashes": self.source_hashes,
            "destination_hashes": self.destination_hashes,
            "duration_seconds": self.duration_seconds,
        }


def content_hash(records: list[dict]) -> str:
    return hashlib.sha256(encode(records).encode("utf-8")).hexdigest()


def owner_names(store, owners: list[str] | None = None) -> list[str]:
    if owners is not None:
        return list(dict.fromkeys(owners))
    found = set()
    for table in ALL_TABLES:
        found.update(store.owners(table))
    return sorted(found)


def read_owner_snapshot(store, owner: str) -> dict[str, list[dict]]:
    return {table: store.all(table, owner) for table in ALL_TABLES}


def hash_snapshot(snapshot: dict[str, list[dict]]) -> dict[str, str]:
    return {table: content_hash(records) for table, records in snapshot.items()}


def _compare_snapshots(owner: str, source: dict[str, list[dict]], destination: dict[str, list[dict]]):
    differences = []
    for table in ALL_TABLES:
        if encode(source[table]) != encode(destination[table]):
            differences.append(table)
    if differences:
        raise MigrationVerificationError(f"Migration verification failed for {owner}: {', '.join(differences)}")


def migrate_store(src, dst, *, owners: list[str] | None = None, verify: bool = True, allow_empty_owners: bool = False) -> MigrationReport:
    """Copy every ledger and platform table for the selected owners, replacing those owners atomically on ``dst``.

    Re-running the same migration writes the same rows in the same order, so it is idempotent and creates no duplicate
    records.  Verification compares deterministic canonical JSON hashes table by table after the write.
    """
    started = time.perf_counter()
    existing_src_owners = set(owner_names(src))
    selected = owner_names(src, owners)
    if owners is not None and not allow_empty_owners:
        missing = [owner for owner in selected if owner not in existing_src_owners]
        if missing:
            raise ValueError(f"Unknown source owner(s) not present in source store: {', '.join(missing)}")
    source_hashes = {}
    destination_hashes = {}
    copied = 0
    for owner in selected:
        snapshot = read_owner_snapshot(src, owner)
        source_hashes[owner] = hash_snapshot(snapshot)
        dst.replace(owner, snapshot)
        written = read_owner_snapshot(dst, owner)
        destination_hashes[owner] = hash_snapshot(written)
        if verify:
            _compare_snapshots(owner, snapshot, written)
        copied += sum(len(records) for records in snapshot.values())
    return MigrationReport(
        owners=selected,
        tables=list(ALL_TABLES),
        records_copied=copied,
        verified=verify,
        source_hashes=source_hashes,
        destination_hashes=destination_hashes,
        duration_seconds=time.perf_counter() - started,
    )


def _owner_dir_name(owner: str) -> str:
    encoded = base64.urlsafe_b64encode(owner.encode("utf-8")).decode("ascii").rstrip("=")
    return encoded or "_"


def _safe_owner_dir(source: Path, directory: str) -> Path:
    if not isinstance(directory, str) or not directory or "/" in directory or "\\" in directory or directory in (".", ".."):
        raise ValueError(f"Unsafe snapshot owner directory: {directory!r}")
    owners_root = (source / "owners").resolve()
    candidate = (owners_root / directory).resolve()
    if candidate.parent != owners_root or not candidate.is_relative_to(owners_root):
        raise ValueError(f"Snapshot owner directory escapes snapshot root: {directory!r}")
    if not candidate.is_dir():
        raise MigrationVerificationError(f"Snapshot owner directory missing: {directory!r}")
    return candidate


def export_snapshot(src, destination: str | Path, *, owners: list[str] | None = None) -> dict:
    """Export all owners and all tables as a backend-neutral YAML+JSONL directory snapshot."""
    destination = Path(destination)
    if destination.exists() and any(destination.iterdir()):
        raise ValueError("Snapshot destination must be empty")
    selected = owner_names(src, owners)
    destination.mkdir(parents=True, exist_ok=True)
    root = destination / "owners"
    root.mkdir()
    total = 0
    directories = {}
    table_hashes: dict[str, dict[str, str]] = {}
    table_counts: dict[str, dict[str, int]] = {}
    for owner in selected:
        encoded = _owner_dir_name(owner)
        directories[owner] = encoded
        owner_dir = root / encoded
        owner_dir.mkdir()
        snapshot = read_owner_snapshot(src, owner)
        table_hashes[owner] = hash_snapshot(snapshot)
        table_counts[owner] = {table: len(records) for table, records in snapshot.items()}
        for table, records in snapshot.items():
            (owner_dir / f"{table}.jsonl").write_text("".join(encode(record) + "\n" for record in records), encoding="utf-8")
            total += len(records)
    manifest = {
        "format": SNAPSHOT_FORMAT,
        "version": SNAPSHOT_VERSION,
        "owners": selected,
        "owner_directories": directories,
        "tables": list(ALL_TABLES),
        "table_hashes": table_hashes,
        "table_counts": table_counts,
    }
    (destination / "manifest.yaml").write_text(yaml.safe_dump(manifest, allow_unicode=True, sort_keys=False), encoding="utf-8")
    return {"owners": selected, "records": total, "path": destination}


def _read_snapshot_owner(
    source: Path,
    directory: str,
    *,
    owner: str,
    expected_hashes: dict[str, str] | None = None,
    expected_counts: dict[str, int] | None = None,
) -> dict[str, list[dict]]:
    owner_dir = _safe_owner_dir(source, directory)
    snapshot = {}
    for table in ALL_TABLES:
        path = owner_dir / f"{table}.jsonl"
        if not path.is_file():
            raise MigrationVerificationError(f"Missing snapshot table file for {owner}: {table}.jsonl")
        records = [json.loads(line) for line in path.read_text(encoding="utf-8").split("\n") if line]
        if expected_counts is not None:
            exp_cnt = expected_counts.get(table)
            if exp_cnt is None or len(records) != exp_cnt:
                raise MigrationVerificationError(
                    f"Snapshot row count mismatch for {owner}.{table}: expected {exp_cnt}, got {len(records)}"
                )
        if expected_hashes is not None:
            exp_hash = expected_hashes.get(table)
            actual_hash = content_hash(records)
            if exp_hash is None or actual_hash != exp_hash:
                raise MigrationVerificationError(
                    f"Snapshot integrity hash mismatch for {owner}.{table}"
                )
        snapshot[table] = records
    return snapshot


def import_snapshot(dst, source: str | Path, *, owners: list[str] | None = None, verify: bool = True) -> MigrationReport:
    """Import a snapshot written by :func:`export_snapshot`, replacing each selected owner atomically."""
    started = time.perf_counter()
    source = Path(source)
    manifest = yaml.safe_load((source / "manifest.yaml").read_text(encoding="utf-8"))
    if not isinstance(manifest, dict) or manifest.get("format") != SNAPSHOT_FORMAT or manifest.get("version") != SNAPSHOT_VERSION:
        raise ValueError("Unsupported snapshot format")
    manifest_owners = list(manifest.get("owners", []))
    manifest_owner_set = set(manifest_owners)
    selected = list(dict.fromkeys(owners)) if owners is not None else manifest_owners
    missing_owners = [owner for owner in selected if owner not in manifest_owner_set]
    if missing_owners:
        raise ValueError(f"Unknown snapshot owner(s) not present in manifest: {', '.join(missing_owners)}")
    directories = manifest.get("owner_directories", {})
    manifest_hashes = manifest.get("table_hashes")
    manifest_counts = manifest.get("table_counts")
    if verify and (not isinstance(manifest_hashes, dict) or not isinstance(manifest_counts, dict)):
        raise MigrationVerificationError("Snapshot manifest is missing table_hashes/table_counts integrity metadata")

    # Stage 1: read and verify every selected owner before mutating destination at all.
    loaded: dict[str, dict[str, list[dict]]] = {}
    for owner in selected:
        directory = directories.get(owner)
        if not directory:
            raise MigrationVerificationError(f"Missing directory mapping for snapshot owner {owner!r}")
        exp_h = manifest_hashes.get(owner) if isinstance(manifest_hashes, dict) else None
        exp_c = manifest_counts.get(owner) if isinstance(manifest_counts, dict) else None
        if verify and (not isinstance(exp_h, dict) or not isinstance(exp_c, dict)):
            raise MigrationVerificationError(f"Missing integrity hashes for snapshot owner {owner!r}")
        loaded[owner] = _read_snapshot_owner(
            source,
            directory,
            owner=owner,
            expected_hashes=exp_h if verify else None,
            expected_counts=exp_c if verify else None,
        )

    source_hashes = {}
    destination_hashes = {}
    copied = 0
    for owner in selected:
        snapshot = loaded[owner]
        source_hashes[owner] = hash_snapshot(snapshot)
        dst.replace(owner, snapshot)
        written = read_owner_snapshot(dst, owner)
        destination_hashes[owner] = hash_snapshot(written)
        if verify:
            _compare_snapshots(owner, snapshot, written)
        copied += sum(len(records) for records in snapshot.values())
    return MigrationReport(
        owners=selected,
        tables=list(ALL_TABLES),
        records_copied=copied,
        verified=verify,
        source_hashes=source_hashes,
        destination_hashes=destination_hashes,
        duration_seconds=time.perf_counter() - started,
    )


def main(argv: list[str] | None = None) -> int:
    """Run a verified backend-to-backend move: ``python -m tripwright.platform.db_migrate SRC DST``.

    Both endpoints use :func:`tripwright.ports.storage.open_store`, so the same command moves SQLite→PostgreSQL,
    PostgreSQL→SQLite, or PostgreSQL→PostgreSQL without naming a vendor.
    """
    parser = argparse.ArgumentParser(description="Copy TripWright storage owners between standard storage backends")
    parser.add_argument("source")
    parser.add_argument("destination")
    parser.add_argument("--owner", action="append", dest="owners", help="migrate one owner; repeatable; default is every owner")
    parser.add_argument("--no-verify", action="store_true", help="write without post-copy canonical hash verification")
    arguments = parser.parse_args(argv)
    from tripwright.ports.storage import open_store

    src = open_store(arguments.source)
    dst = open_store(arguments.destination)
    try:
        report = migrate_store(src, dst, owners=arguments.owners, verify=not arguments.no_verify)
        print(json.dumps(report.as_dict(), ensure_ascii=False, sort_keys=True))
        return 0
    finally:
        src.close()
        dst.close()


if __name__ == "__main__":
    raise SystemExit(main())
