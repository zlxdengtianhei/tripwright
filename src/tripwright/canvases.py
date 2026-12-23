"""The pages a trip carries beside its plan (comparisons, topics, calculators): the `canvases` table.

A page changes only with a saved version. A proposal stages its pages as `draft` rows; `save` makes them part of the
version in the transaction that writes it, and `restore` brings back the pages of an earlier version when an undo
does. Each version that changed a page has a `history` row, and the `live` row is the newest of them, so the live
pages can always be worked out again from history (`with_live`): that is what a trip repository stores.
"""
from __future__ import annotations

from tripwright.storage import now

TABLE = "canvases"
STAGED = {"staged": "active", "staged_delete": "deleted"}


def kind_of(row: dict) -> str:
    kind = row.get("record_kind")
    if isinstance(kind, str):
        return kind
    prefix = str(row.get("id") or "").partition(":")[0]
    return {"__tw_topic__": "topic_tracker", "cvdraft": "draft", "cvhist": "history"}.get(prefix, "live")


def live(rows: list[dict]) -> list[dict]:
    return [row for row in rows if kind_of(row) == "live"]


def page_of(row: dict) -> tuple[str, str]:
    return str(row.get("trip_id") or "trip"), str(row.get("slug") or "")


def as_live(row: dict) -> dict:
    trip, slug = page_of(row)
    return dict(row, id=f"cv:{trip}:{slug}", record_kind="live")


def as_history(row: dict) -> dict:
    trip, slug = page_of(row)
    return dict(row, id=f"cvhist:{trip}:{row['version_id']}:{slug}", record_kind="history")


def history(rows: list[dict]) -> list[dict]:
    """Every page's history rows, oldest first. A live page stored without one (an older service wrote it) counts as
    its own history."""
    found = [row for row in rows if kind_of(row) == "history" and isinstance(row.get("version_id"), int)]
    known = {page_of(row) for row in found}
    found += [as_history(dict(row, version_id=row["version_id"] if isinstance(row.get("version_id"), int) else 0))
              for row in live(rows) if page_of(row) not in known]
    return sorted(found, key=lambda row: (row["version_id"], row.get("updated_at") or "", page_of(row)))


def with_live(rows: list[dict]) -> list[dict]:
    """History rows and, for each page, the live row its newest one makes, in the order the pages were created."""
    rows = history(rows)
    return [*rows, *{page_of(row): as_live(row) for row in rows}.values()]


def add(store, owner: str, rows: list[dict]) -> None:
    """Take in history rows the store does not have, and the live pages that follow from them."""
    if rows:
        held = store.all(TABLE, owner)
        ids = {row["id"] for row in held}
        for row in with_live([*held, *(row for row in rows if row["id"] not in ids)]):
            store.put(TABLE, owner, row)


def _write(store, owner: str, row: dict, version: int) -> dict:
    row = dict(row, version_id=version, updated_at=now())
    store.put(TABLE, owner, as_live(row))
    store.put(TABLE, owner, as_history(row))
    return row


def save(store, owner: str, draft: dict, version: int) -> list[dict]:
    """Make the draft's staged pages live in `version`. Returns the staged rows for the draft to keep: the write is
    redone from the draft when it is replayed on another head, where the staged rows are already spent."""
    staged = draft.get("pages") or [row for row in store.where(TABLE, owner, "draft_id", [draft["id"]])
                                    if kind_of(row) == "draft" and row.get("status") in STAGED]
    before = {page_of(row): row for row in live(store.all(TABLE, owner))} if staged else {}
    for row in staged:
        page = dict(row, status=STAGED[row["status"]])
        replaced = before.get(page_of(row), {})
        if page["status"] == "active" and page.get("topic_key") is None and replaced.get("status") == "active" and replaced.get("topic_key"):
            page["topic_key"] = replaced["topic_key"]
        page = _write(store, owner, page, version)
        store.put(TABLE, owner, dict(row, status="committed", version_id=version, updated_at=page["updated_at"]))
    return staged


def restore(store, owner: str, trip: str, target: int, version: int) -> None:
    """`version` puts the trip back to version `target`: each page returns to what it was then; one made since is
    taken off. A page nothing changed since `target` keeps its row."""
    rows = [row for row in store.all(TABLE, owner) if page_of(row)[0] == trip]
    then = {page_of(row): row for row in history(rows) if row["version_id"] <= target}
    for page, row in {page_of(row): row for row in live(rows)}.items():
        old = then.get(page)
        if old is not None and old["version_id"] != (row.get("version_id") or 0):
            _write(store, owner, dict(old, restored_from_version=old["version_id"]), version)
        elif old is None and row.get("status") == "active":
            _write(store, owner, dict(row, status="superseded_by_undo", superseded_at_restore=target), version)
