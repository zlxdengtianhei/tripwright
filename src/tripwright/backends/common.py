from __future__ import annotations

import json
from pathlib import Path

import yaml

from tripwright.ports.storage import CORE_TABLES
from tripwright.storage import day_document, encode


def export_owner(store, owner: str, destination: str | Path, table_names) -> Path:
    """Write the established TripWright directory export for one owner, including any platform tables present."""
    destination = Path(destination)
    if destination.exists() and any(destination.iterdir()):
        raise ValueError("Export destination must be empty")
    destination.mkdir(parents=True, exist_ok=True)
    (destination / "ledger").mkdir(exist_ok=True)
    (destination / "days").mkdir(exist_ok=True)
    with store.transaction():
        snapshot = {table: store.all(table, owner) for table in table_names}
    versions = snapshot["versions"]
    current = max(versions, key=lambda version: version["number"], default={})
    plan = current.get("plan", {})
    metadata = {key: value for key, value in plan.items() if key not in ("days", "places", "bookings")}
    metadata["export_format"] = 1
    metadata["version"] = current.get("number", 0)
    (destination / "trip.yaml").write_text(yaml.safe_dump(metadata, allow_unicode=True, sort_keys=False))
    for name in ("places", "bookings"):
        (destination / f"{name}.yaml").write_text(yaml.safe_dump(plan.get(name, []), allow_unicode=True))
    for day in plan.get("days", []):
        (destination / "days" / f"{day['date']}.yaml").write_text(yaml.safe_dump(day_document(current, day), allow_unicode=True, sort_keys=False))
    for table, records in snapshot.items():
        (destination / "ledger" / f"{table}.jsonl").write_text("".join(encode(record) + "\n" for record in records))
    explanations = [f"# Decisions — version {metadata['version']}\n"]
    for decision in snapshot["decisions"]:
        explanations.append(
            f"\n## {decision['id']}: {decision['question']}\n"
            f"Options: {encode(decision['options'])}\n\nChoice: {decision['choice']}\n\n"
            f"By: {decision['decided_by']}\n\nReason: {decision.get('reason') or 'Unknown'}\n\n"
            f"Revisit when: {decision.get('revisit_when') or 'Unknown'}\n"
        )
    (destination / "decisions.md").write_text("".join(explanations))
    return destination


def import_owner(store, owner: str, source: str | Path, table_names) -> None:
    """Read a directory export after the same visible-view validation as the original SQLite store."""
    from tripwright.trip import Trip

    source = Path(source)
    metadata = yaml.safe_load((source / "trip.yaml").read_text())
    if metadata.get("export_format") != 1:
        raise ValueError("Unsupported export format")
    snapshot = {}
    for table in table_names:
        path = source / "ledger" / f"{table}.jsonl"
        if path.exists():
            snapshot[table] = [json.loads(line) for line in path.read_text(encoding="utf-8").split("\n") if line]
        elif table in CORE_TABLES and table != "canvases":  # a plain export had no pages once
            snapshot[table] = [json.loads(line) for line in path.read_text(encoding="utf-8").split("\n") if line]
        else:
            snapshot[table] = []
    current = max(snapshot["versions"], key=lambda version: version["number"], default={})
    if current:
        visible = {key: value for key, value in metadata.items() if key not in ("version", "export_format")}
        visible["places"] = yaml.safe_load((source / "places.yaml").read_text())
        visible["bookings"] = yaml.safe_load((source / "bookings.yaml").read_text())
        visible["days"] = []
        for path in sorted((source / "days").glob("*.yaml")):
            day = yaml.safe_load(path.read_text())
            verification = day.pop("verification", None)
            if verification != day_document(current, day)["verification"]:
                raise ValueError("Export verification view differs from its version snapshot")
            visible["days"].append(day)
        normalized = Trip.model_validate(visible).model_dump(mode="json")
        if normalized != Trip.model_validate(current["plan"]).model_dump(mode="json"):
            raise ValueError("Export view differs from its version snapshot")
        for version in snapshot["versions"]:
            Trip.model_validate(version["plan"])
    with store.transaction():
        if any(store.all(table, owner) for table in table_names):
            raise ValueError("Import requires an empty user store")
        for table, records in snapshot.items():
            for record in records:
                if table == "jobs" and record["status"] == "running":
                    record.update(status="queued", lease_until=0, lease_token=None)
                store.put(table, owner, record, insert=True)
