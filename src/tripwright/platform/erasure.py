"""Deleting a trip or a whole account, everywhere it is stored, and what is only kept for a time.

A person's data is in several databases, which cannot commit together. So the first commit decides: it takes the trip (or
the account and every way to sign in to it) away from its owner and writes down, in the same transaction, what else has to
go. ``finish`` then clears the other stores one by one and strikes the note last. Each step can be done again, so whatever
stops it half way, the next ``finish`` completes it: the server runs one before it answers anybody, and one every hour.
Nobody can open an account that has only part of its trips.

``expire`` clears what /privacy keeps for a day, some days or some months. It runs every hour, so nothing stays longer
because nobody happened to use the site.

Each store removes by the key it stores under and knows its own tables. A new store that keeps an account id or a ledger
key has to be cleared here; ``test_erasure`` looks through every table of every database and fails when one is missed.
"""
from __future__ import annotations

import asyncio
import logging
import threading
from collections.abc import Callable

from starlette.concurrency import run_in_threadpool

from tripwright.platform.auth import UnifiedAuthService
from tripwright.platform.copy_bridge import CopyBridge
from tripwright.platform.model_router import SpendLedger
from tripwright.platform.trip_index import TripRecord
from tripwright.platform.trip_workspace import CloudTripWorkspace
from tripwright.platform.usage import UsageLog
from tripwright.ports.storage import ALL_TABLES

log = logging.getLogger("tripwright.erasure")
HOUR_S = 3600


class Erasure:
    def __init__(self, auth: UnifiedAuthService, workspace: CloudTripWorkspace, bridge: CopyBridge, *,
                 usage: UsageLog | None = None, spend: SpendLedger | None = None) -> None:
        self.auth, self.workspace, self.bridge = auth, workspace, bridge
        self.counters = [counter for counter in (usage, spend) if counter is not None]
        self.on_trip_gone: list[Callable[[str], None]] = []  # called with the ledger key, for what is kept in memory
        self.on_expire: list[Callable[[], None]] = [workspace.index.expire, *(counter.expire for counter in self.counters)]
        self._one_at_a_time = threading.Lock()

    def trip(self, record: TripRecord) -> bool:
        """True when nothing is left; False when its owner can no longer reach it but the server still has to clear some."""
        with self.workspace.writing:  # a change that is being saved is saved first, and then deleted with the rest
            self.workspace.index.erase(record)
        return self.finish()

    def account(self, user_id: str) -> bool:
        self.auth.erase_account(user_id)
        return self.finish()

    async def every_hour(self) -> None:
        while True:
            await asyncio.sleep(HOUR_S)
            await run_in_threadpool(self.expire)

    def expire(self) -> None:
        self.finish()
        for clear in self.on_expire:
            try:
                clear()
            except Exception as error:
                log.error("old records are still there: %s", type(error).__name__)

    def finish(self) -> bool:
        """Clear what earlier deletions left. False when something is still in the way; it stays noted for the next time."""
        with self._one_at_a_time:
            try:
                self._finish()
                return True
            except Exception as error:
                log.error("a deletion is not complete yet: %s", type(error).__name__)
                return False

    def _finish(self) -> None:
        index, store = self.workspace.index, self.workspace.store
        accounts = self.auth.erased_accounts()
        if accounts:
            with self.workspace.writing:
                index.erase_users(accounts)
        for trip in index.erased():
            store.erase(trip.ledger_key)
            self.bridge.erase(trip.user_id, trip.trip_id, until=trip.erased_at)
            for forget in self.on_trip_gone:
                forget(trip.ledger_key)
            index.forget_erased(trip.ledger_key)
        for ledger in self._without_a_trip(accounts):
            store.erase(ledger)
        for user_id in accounts:
            self.bridge.erase(user_id)
            for counter in self.counters:
                counter.erase(user_id)
        if accounts:
            self.auth.finish_erasing(accounts)

    def _without_a_trip(self, accounts: list[str]) -> set[str]:
        """Ledgers of these accounts that no trip points to: a lookup before the first message is stored under one."""
        if not accounts:
            return set()
        index, store = self.workspace.index, self.workspace.store
        stored = {owner for table in ALL_TABLES for owner in store.owners(table)}
        begin = tuple(f"{user_id}:" for user_id in accounts)
        return {index.first_ledger(user_id) for user_id in accounts} | {
            owner for owner in stored if owner.startswith(begin) and index.by_ledger(owner) is None}
