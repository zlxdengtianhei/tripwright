"""Real storage contracts for CopyBridge. Optional PostgreSQL runs use a disposable test DB."""
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
import os
import sqlite3
import threading
import traceback
from uuid import uuid4

import pytest

from tripwright.platform.copy_bridge import BridgeProposalItem, CopyBridge, ParsedBridgeImport
from tripwright.platform.copy_bridge_store import (
    InMemoryCopyBridgeStore,
    PostgresCopyBridgeStore,
    SqliteCopyBridgeStore,
    open_copy_bridge_store,
)


@pytest.fixture(params=["sqlite"] + (["postgres"] if os.getenv("TRIPWRIGHT_TEST_BRIDGE_DSN") else []))
def target(request, tmp_path):
    if request.param == "postgres":
        return os.environ["TRIPWRIGHT_TEST_BRIDGE_DSN"]
    return tmp_path / "bridge.sqlite"


def test_reopen_preserves_queue_and_history(target):
    user = uuid4().hex
    with closing(open_copy_bridge_store(target)) as store:
        bridge = CopyBridge(store=store)
        _, first = bridge.record_import(user, "trip", "Check ski bus")
        _, second = bridge.record_import(user, "trip", """---TRIPWRIGHT-REPLY-BEGIN---
{"trip_id":"other","requirements":[{"text":"<b>Late train</b>","priority":2}]}
---TRIPWRIGHT-REPLY-END---""")
        assert second.parsed.warnings and second.parsed.mode == "structured_json"
        assert bridge.review_pending("other", "trip", first.import_id, "approve") is None
        assert bridge.review_pending(user, "other", first.import_id, "approve") is None
        reviewed = bridge.review_pending(user, "trip", first.import_id, "approve")
        assert reviewed["items"] == first.parsed.to_dict()["items"]
    with closing(open_copy_bridge_store(target)) as store:
        bridge = CopyBridge(store=store)
        pending, = bridge.list_pending(user, "trip")
        assert pending == second
        assert isinstance(pending.parsed, ParsedBridgeImport)
        assert isinstance(pending.parsed.items[0], BridgeProposalItem)
        assert pending.parsed.items[0].details["priority"] == 2
        approved, = bridge.list_history(user, "trip", status="approved")
        assert approved.parsed == first.parsed and approved.reviewed_at == reviewed["reviewed_at"]
        assert approved.status == "approved" and approved.decision == "approve"
        assert bridge.review_pending(user, "trip", first.import_id, "reject") is None
        assert bridge.list_history(user, status="rejected") == []
        bridge.review_pending(user, "trip", second.import_id, "reject")
        assert [r.status for r in bridge.list_history(user)] == ["rejected", "approved"]
        assert bridge.list_history(user, "other") == []


def test_reassign_includes_reviewed_after_reopen(target):
    anon, account = "anon_" + uuid4().hex, uuid4().hex
    with closing(open_copy_bridge_store(target)) as store:
        bridge = CopyBridge(store=store)
        _, first = bridge.record_import(anon, "trip", "Bus")
        _, second = bridge.record_import(anon, "trip", "Train")
        bridge.review_pending(anon, "trip", second.import_id, "reject")
        assert bridge.reassign_owner(anon, account) == 2
        assert bridge.reassign_owner(anon, account) == 0
    with closing(open_copy_bridge_store(target)) as store:
        bridge = CopyBridge(store=store)
        assert not bridge.list_pending(anon) and not bridge.list_history(anon)
        assert bridge.list_pending(account)[0].import_id == first.import_id
        assert bridge.list_history(account, status="rejected")[0].import_id == second.import_id


def test_competing_reviews_only_one_wins(target):
    barrier = threading.Barrier(2)
    user = uuid4().hex
    with closing(open_copy_bridge_store(target)) as one, closing(open_copy_bridge_store(target)) as two:
        _, record = CopyBridge(store=one).record_import(user, "trip", "Train")

        def review(store, decision):
            barrier.wait(timeout=5)
            return CopyBridge(store=store).review_pending(user, "trip", record.import_id, decision)

        with ThreadPoolExecutor(2) as pool:
            outcomes = list(pool.map(review, (one, two), ("approve", "reject")))
        winner, = [r for r in outcomes if r is not None]
        assert not one.list_pending(user)
        assert two.list_history(user)[0].decision == winner["decision"]


def test_factory_and_schema(tmp_path):
    for target in (None, ""):
        assert isinstance(open_copy_bridge_store(target), InMemoryCopyBridgeStore)
    path = tmp_path / "queue.sqlite"
    with closing(open_copy_bridge_store(str(path))) as store:
        assert isinstance(store, SqliteCopyBridgeStore)
        assert store.count_pending() == 0
    with closing(sqlite3.connect(path)) as db:
        assert db.execute("PRAGMA journal_mode").fetchone()[0] == "wal"
        assert [row[2] for row in db.execute("PRAGMA index_info(idx_copy_bridge_owner_trip_status_created)")] == [
            "user_id", "trip_id", "status", "created_at",
        ]


@pytest.mark.parametrize("scheme", ["postgres", "postgresql"])
def test_postgres_factory_redacts_driver_errors(scheme, caplog):
    # Invalid libpq option fails locally, without contacting a server.
    marker = uuid4().hex
    dsn = f"{scheme}://fixture:{marker}@localhost/test?bad_option={marker}"
    for factory in (open_copy_bridge_store, PostgresCopyBridgeStore):
        with pytest.raises(RuntimeError, match="CopyBridge PostgreSQL connection failed") as err:
            factory(dsn)
        assert marker not in "".join(traceback.format_exception(err.value)) + caplog.text
