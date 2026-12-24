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
from typing import Any

from starlette.concurrency import run_in_threadpool

from tripwright import recall
from tripwright.platform.auth import UnifiedAuthService
from tripwright.platform.copy_bridge import CopyBridge
from tripwright.platform.model_router import SpendLedger
from tripwright.platform.trip_index import ErasedTrip, TripRecord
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
        self.on_trip_gone: list[Callable[[str], None]] = []  # called with the ledger key, for what is kept in memory or in files
        self.on_leaving: list[Callable[[str], None]] = []  # called with the account while its sign-ins are still known
        self.on_expire: list[Callable[[], None]] = [workspace.index.expire, *(counter.expire for counter in self.counters)]
        self._one_at_a_time = threading.Lock()

    def trip(self, record: TripRecord) -> bool:
        """True when nothing is left; False when its owner can no longer reach it but the server may still have to clear some."""
        with self.workspace.writing:  # a change that is being saved is saved first, and then deleted with the rest
            self.workspace.index.erase(record)
        self.finish()
        return self._try(lambda: all(trip.ledger_key != record.ledger_key for trip in self.workspace.index.erased())) is True

    def account(self, user_id: str) -> bool:
        with self.workspace.writing:  # mark it leaving and expire its counts in the same locked section
            self.workspace.deleting_accounts.add(user_id)
            for prepare in self.on_leaving:
                prepare(user_id)
        try:
            gone = set(self.auth.erase_account(user_id))
            with self.workspace.writing:  # a save that waited here sees the mark and does not save or count
                self.finish()
        finally:
            with self.workspace.writing:
                self.workspace.deleting_accounts.discard(user_id)
        return self._try(lambda: gone.isdisjoint(self.auth.erased_accounts())
                         and gone.isdisjoint(trip.user_id for trip in self.workspace.index.erased())) is True

    async def every_hour(self, stopping: asyncio.Event) -> None:
        """Until the server stops; it then waits for the round under way, which still needs the databases."""
        while not stopping.is_set():
            try:
                await asyncio.wait_for(stopping.wait(), HOUR_S)
            except TimeoutError:
                await run_in_threadpool(self.expire)

    def expire(self) -> None:
        self.finish()
        for clear in self.on_expire:
            self._try(clear)

    def finish(self) -> None:
        """Clear what earlier deletions left. What cannot be cleared stays noted for the next time and keeps nobody else's
        waiting."""
        with self._one_at_a_time:
            for noted, clear in ((self.auth.erased_accounts, self._clear_account), (self.workspace.index.erased, self._clear_trip)):
                for one in self._try(noted) or ():
                    self._try(clear, one)

    def _try(self, step: Callable[..., Any], *what: object) -> Any:
        try:
            return step(*what)
        except Exception as error:
            log.error("not cleared yet: %s", type(error).__name__)

    def _clear_trip(self, trip: ErasedTrip) -> None:
        self.workspace.store.erase(trip.ledger_key)
        recall.forget_texts()
        self.bridge.erase(trip.user_id, trip.trip_id, until=trip.erased_at)
        for forget in self.on_trip_gone:
            forget(trip.ledger_key)
        self.workspace.index.forget_erased(trip.ledger_key)

    def _clear_account(self, user_id: str) -> None:
        with self.workspace.writing:
            self.workspace.index.erase_users([user_id])  # notes each trip
        for ledger in self._without_a_trip(user_id):
            self.workspace.store.erase(ledger)
        recall.forget_texts()
        self.bridge.erase(user_id)
        for counter in self.counters:
            counter.erase(user_id)
        self.auth.finish_erasing([user_id])

    def _without_a_trip(self, user_id: str) -> set[str]:
        """Ledgers of this account that no trip points to: a lookup before the first message is stored under one."""
        index, store = self.workspace.index, self.workspace.store
        stored = {owner for table in ALL_TABLES for owner in store.owners(table)}
        return {index.first_ledger(user_id)} | {
            owner for owner in stored if owner.startswith(f"{user_id}:") and index.by_ledger(owner) is None}
