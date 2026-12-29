"""What an account gets for free on this site: whole trips the site plans, and changes made from one sentence.

A use is counted in the same transaction that saves what it was for, under the id of that work, so nothing is counted that
was not saved, and nothing twice. The count belongs to the sign-ins of an account, not to the account: someone who deletes
it and signs in again goes on where they were, and when two accounts are joined the one that used more counts. After an
account is deleted its count stays 30 days.

A new sign-in is easy to get, so plans are also counted by browser and by network. Rows are kept under digests, made with a
key that is not in the database; they do not say whose they are.
"""
from __future__ import annotations

import hmac
import time
from collections.abc import Callable, Iterable
from dataclasses import dataclass
from typing import Any

from tripwright.platform.auth import UnifiedAuthService
from tripwright.platform.trip_workspace import WorkspaceError
from tripwright.ports.storage import StoragePort

TABLE = "allowance"
PLAN, CHANGE = "plan", "change"
DAY_S = 24 * 3600
MONTH_S = 30 * DAY_S  # how long the count of a deleted account and of a browser is kept; /privacy says so
_WINDOWS = {"browser": MONTH_S, "network": DAY_S}
# A row holds the work that was counted and when, by kind. Browser and network rows have ``window``: how long each
# counted plan stays from its own time. An account row has ``orphan``: when its account was deleted.
_NOTHING: dict[str, Any] = {"id": TABLE, PLAN: {}, CHANGE: {}, "until": None, "window": None}


@dataclass(frozen=True, init=False)
class FreeUse:
    """Free uses an account gets: ``total`` for creating and changing trips together (D-21, 5 by default).

    ``browser`` holds for 30 days, ``network`` for 24 hours. ``unlimited`` names accounts as provider:id. The old
    ``plans`` and ``changes`` properties read the same combined total so old callers still see a number.
    """

    total: int = 5
    browser: int = 2
    network: int = 5
    unlimited: frozenset[str] = frozenset()

    def __init__(self, total: int = 5, browser: int = 2, network: int = 5,
                 unlimited: frozenset[str] = frozenset(), *, plans: int | None = None, changes: int | None = None) -> None:
        if plans is not None or changes is not None:
            total = changes if changes is not None else plans if plans is not None else total
        object.__setattr__(self, "total", int(total))
        object.__setattr__(self, "browser", int(browser))
        object.__setattr__(self, "network", int(network))
        object.__setattr__(self, "unlimited", frozenset(unlimited))

    @property
    def plans(self) -> int:
        return self.total

    @property
    def changes(self) -> int:
        return self.total


@dataclass(frozen=True)
class Origin:
    """Where a request came from, as digests. ``browser`` is empty when it brought no cookie."""

    browser: str
    network: str


def sign_in_digest(key: bytes, provider: str, external_id: str) -> str:
    """The name one way of signing in goes by in stores that hold no account id."""
    return hmac.digest(key, "\0".join(("sign-in", provider, external_id)).encode(), "sha256").hex()


class Allowance:
    def __init__(self, store: StoragePort, auth: UnifiedAuthService, limits: FreeUse = FreeUse(), *,
                 clock: Callable[[], float] = time.time) -> None:
        self.store, self.auth, self.limits, self._clock = store, auth, limits, clock
        self._key = auth.derive_key("allowance/v1")

    def origin(self, browser: str, network: str) -> Origin:
        return Origin(self._digest("browser", browser) if browser else "", self._digest("network", network))

    def left(self, user_id: str) -> dict[str, Any]:
        """The remaining combined free uses; ``plans_left`` and ``changes_left`` keep their old names and carry the same
        combined remainder. ``None`` values for an account with no limit."""
        if self.is_unlimited(user_id):
            return {"plans_left": None, "changes_left": None, "total_left": None, "total": None,
                    "used_plans": 0, "used_changes": 0, "unlimited": True}
        used_plans, used_changes = self._used(user_id, PLAN), self._used(user_id, CHANGE)
        remaining = max(0, self.limits.total - used_plans - used_changes)
        return {"plans_left": remaining, "changes_left": remaining, "total_left": remaining,
                "total": self.limits.total, "used_plans": used_plans, "used_changes": used_changes, "unlimited": False}

    def is_unlimited(self, user_id: str) -> bool:
        return any(f"{one.provider}:{one.external_id}" in self.limits.unlimited for one in self.auth.list_identities(user_id))

    def check(self, user_id: str, kind: str) -> None:
        """Refuse when the account has none of the combined free uses left."""
        limit = self.limits.total
        used = self._used(user_id, PLAN) + self._used(user_id, CHANGE)
        if not self.is_unlimited(user_id) and used >= limit:
            raise WorkspaceError(f"No free {kind} left", code=f"no_{kind}s_left", status_code=409, facts={"n": limit})

    def check_origin(self, user_id: str, origin: Origin, under_way: Iterable[Origin]) -> None:
        """Refuse when this browser or this network has had its share. ``under_way``: plans that are being made."""
        if self.is_unlimited(user_id):
            return
        under_way = list(under_way)
        for name, limit in (("browser", self.limits.browser), ("network", self.limits.network)):
            owner = getattr(origin, name)
            used = len(self._recent(owner, name)) + sum(getattr(other, name) == owner for other in under_way)
            if owner and used >= limit:
                raise WorkspaceError(f"This {name} has had its free plans", code=f"{name}_full", status_code=429, facts={"n": limit})

    def take(self, user_id: str, kind: str, work: str, origin: Origin | None = None) -> None:
        """Count one use, inside the transaction that saves it. The same work a second time changes nothing."""
        if self.is_unlimited(user_id):
            return
        with self.store.transaction():
            now = self._clock()
            before = {owner: self._row(owner) for owner in self._sign_ins(user_id)}
            before = {owner: {**_NOTHING} if (orphan := row.get("orphan")) is not None and now - orphan >= MONTH_S else row
                      for owner, row in before.items()}
            if any(work in row[PLAN] or work in row[CHANGE] for row in before.values()):
                return
            self.check(user_id, kind)
            after = {owner: {**row, kind: {**row[kind], work: now}, "until": None, "orphan": None} for owner, row in before.items()}
            for name, window in _WINDOWS.items() if origin else ():
                if owner := getattr(origin, name):
                    after[owner] = {**_NOTHING, kind: {**self._recent(owner, name), work: now}, "until": now + window, "window": window}
            for owner, row in after.items():
                self.store.put(TABLE, owner, row)

    def leaving(self, user_id: str) -> None:
        """The account is about to be deleted. Every way to sign in it has remembers the most that any of them used and when."""
        with self.store.transaction():
            sign_ins = self._sign_ins(user_id)
            rows = {owner: row for owner in sign_ins if (row := self._row(owner)) is not _NOTHING}
            most = {kind: max((row[kind] for row in rows.values()), key=len, default={}) for kind in (PLAN, CHANGE)}
            if not any(most.values()):
                return
            now = self._clock()
            for owner in sign_ins:
                self.store.put(TABLE, owner, {**rows.get(owner, _NOTHING), **most, "until": None, "window": None, "orphan": now})

    def expire(self) -> None:
        now = self._clock()
        live = {sign_in_digest(self._key, one.provider, one.external_id) for one in self.auth.all_identities()}
        for owner in self.store.owners(TABLE):
            with self.store.transaction():
                row = self._row(owner)
                window = row.get("window")
                if window is not None:
                    since, cleaned = now - window, {}
                    for kind in (PLAN, CHANGE):
                        cleaned[kind] = {work: at for work, at in row.get(kind, {}).items() if at > since}
                    ats = [at for entries in cleaned.values() for at in entries.values()]
                    if ats:
                        self.store.put(TABLE, owner, {**row, **cleaned, "until": max(ats) + window, "window": window})
                    else:
                        self.store.replace(owner, {TABLE: []})
                    continue
                if owner in live:
                    started = row.get("orphan")
                    if started is not None and now - started >= MONTH_S:
                        self.store.replace(owner, {TABLE: []})
                    elif started is not None:
                        self.store.put(TABLE, owner, {**row, "orphan": None})
                    continue
                started = row.get("orphan")
                if started is None:
                    started = now
                if now - started >= MONTH_S:
                    self.store.replace(owner, {TABLE: []})
                elif row.get("orphan") != started:
                    self.store.put(TABLE, owner, {**row, "orphan": started})

    def _used(self, user_id: str, kind: str) -> int:
        now = self._clock()
        used = []
        for owner in self._sign_ins(user_id):
            row = self._row(owner)
            orphan = row.get("orphan")
            if orphan is None or now - orphan < MONTH_S:
                used.append(len(row[kind]))
        return max(used, default=0)

    def _sign_ins(self, user_id: str) -> list[str]:
        return [sign_in_digest(self._key, one.provider, one.external_id) for one in self.auth.list_identities(user_id)]

    def _recent(self, owner: str, name: str) -> dict[str, float]:
        since = self._clock() - _WINDOWS[name]
        return {work: at for work, at in self._row(owner)[PLAN].items() if at > since}

    def _row(self, owner: str) -> dict[str, Any]:
        return next(iter(self.store.all(TABLE, owner)), _NOTHING)

    def _digest(self, *what: str) -> str:
        return hmac.digest(self._key, "\0".join(what).encode(), "sha256").hex()
