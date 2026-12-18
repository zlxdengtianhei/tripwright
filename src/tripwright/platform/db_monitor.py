from __future__ import annotations

import threading
import time
from collections import deque
from contextlib import contextmanager
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any, Callable


@dataclass(frozen=True)
class SwitchThresholds:
    """Operator-tunable signals for moving a standard PostgreSQL deployment before it saturates."""

    pool_usage_fraction: float = 0.70
    database_size_fraction: float = 0.75
    database_capacity_bytes: int = 500 * 1024 * 1024
    p95_latency_ms: float = 500.0
    inactive_after_days: int = 5


@dataclass
class MonitorReport:
    status: str
    reasons: list[str]
    metrics: dict[str, Any]
    recommended_targets: list[str] = field(default_factory=list)
    generated_at: str = ""

    def as_dict(self) -> dict[str, Any]:
        return {
            "status": self.status,
            "reasons": list(self.reasons),
            "metrics": dict(self.metrics),
            "recommended_targets": list(self.recommended_targets),
            "generated_at": self.generated_at,
        }


class DatabaseMonitor:
    """A small synchronous observer around any ``StoragePort``.

    It deliberately reports signals instead of migrating data by itself.  ``record`` is also a plain callback for a
    caller that already times operations elsewhere; direct wrapping is only a convenience.
    """

    READ_OPERATIONS = {"all", "where", "latest", "get", "owners", "export", "health_stats"}
    WRITE_OPERATIONS = {"put", "replace", "import_directory"}

    def __init__(self, store=None, *, thresholds: SwitchThresholds | None = None, window_size: int = 512,
                 clock: Callable[[], float] = time.time):
        self.store = store
        self.thresholds = thresholds or SwitchThresholds()
        self.clock = clock
        self._latencies = deque(maxlen=window_size)
        self._counts = {"read": 0, "write": 0, "error": 0}
        self._last_activity_at = clock()
        self._lock = threading.Lock()

    def record(self, operation: str, duration_ms: float, *, write: bool | None = None, error: bool = False):
        if write is None:
            write = operation in self.WRITE_OPERATIONS
        with self._lock:
            self._counts["write" if write else "read"] += 1
            if error:
                self._counts["error"] += 1
            self._latencies.append(float(duration_ms))
            self._last_activity_at = self.clock()

    @contextmanager
    def measure(self, operation: str, *, write: bool | None = None):
        started = time.perf_counter()
        error = False
        try:
            yield
        except BaseException:
            error = True
            raise
        finally:
            self.record(operation, (time.perf_counter() - started) * 1000, write=write, error=error)

    def __getattr__(self, name: str):
        target = getattr(self.store, name)
        if name not in self.READ_OPERATIONS | self.WRITE_OPERATIONS or not callable(target):
            return target

        def measured(*args, **kwargs):
            with self.measure(name):
                return target(*args, **kwargs)

        return measured

    @property
    def operation_counts(self) -> dict[str, int]:
        with self._lock:
            return dict(self._counts)

    def p95_latency_ms(self) -> float:
        with self._lock:
            values = sorted(self._latencies)
        if not values:
            return 0.0
        index = max(0, min(len(values) - 1, int(0.95 * len(values) + 0.999999) - 1))
        return values[index]

    def _store_stats(self) -> dict[str, Any]:
        if self.store is None:
            return {}
        stats = self.store.health_stats()
        return dict(stats) if stats else {}

    def collect_metrics(self) -> dict[str, Any]:
        stats = self._store_stats()
        pool_max = int(stats.get("pool_max_size") or 0)
        active = int(stats.get("active_connections") or stats.get("pool_in_use") or 0)
        pool_usage = active / pool_max if pool_max > 1 else 0.0
        database_bytes = int(stats.get("database_bytes") or 0)
        size_ratio = database_bytes / self.thresholds.database_capacity_bytes if self.thresholds.database_capacity_bytes else 0.0
        inactive_days = max(0.0, (self.clock() - self._last_activity_at) / 86400)
        tables = stats.get("tables", {})
        return {
            "backend": stats.get("backend", "unknown"),
            "operations": self.operation_counts,
            "p95_latency_ms": self.p95_latency_ms(),
            "active_connections": active,
            "pool_max_size": pool_max,
            "pool_usage_fraction": pool_usage,
            "database_bytes": database_bytes,
            "database_capacity_bytes": self.thresholds.database_capacity_bytes,
            "database_size_fraction": size_ratio,
            "unique_owners": int(stats.get("unique_owners") or 0),
            "active_users": int(stats.get("unique_owners") or 0),
            "tables": tables,
            "table_rows": {table: values.get("rows", 0) for table, values in tables.items()},
            "table_estimated_bytes": {table: values.get("estimated_bytes", 0) for table, values in tables.items()},
            "inactive_days": inactive_days,
        }

    def evaluate(self) -> MonitorReport:
        metrics = self.collect_metrics()
        thresholds = self.thresholds
        critical = []
        watch = []
        targets = []
        pool_usage = metrics["pool_usage_fraction"]
        if pool_usage >= thresholds.pool_usage_fraction:
            critical.append(f"connection pool usage {pool_usage:.0%} >= {thresholds.pool_usage_fraction:.0%}")
            targets.append("move to Supabase Supavisor/GCP Cloud SQL or raise the PostgreSQL pool ceiling deliberately")
        elif pool_usage >= thresholds.pool_usage_fraction * 0.8:
            watch.append(f"connection pool usage {pool_usage:.0%} is above 80% of the switch threshold")
        size_ratio = metrics["database_size_fraction"]
        if size_ratio >= thresholds.database_size_fraction:
            critical.append(f"database size {size_ratio:.0%} of capacity >= {thresholds.database_size_fraction:.0%}")
            targets.append("move to a larger standard PostgreSQL plan such as Supabase Pro, GCP Cloud SQL, or self-hosted PG")
        elif size_ratio >= thresholds.database_size_fraction * 0.8:
            watch.append(f"database size {size_ratio:.0%} of capacity is above 80% of the switch threshold")
        p95 = metrics["p95_latency_ms"]
        if p95 >= thresholds.p95_latency_ms:
            critical.append(f"p95 latency {p95:.1f}ms >= {thresholds.p95_latency_ms:.1f}ms")
            targets.append("move closer to users or to a larger standard PostgreSQL instance")
        elif p95 >= thresholds.p95_latency_ms * 0.8:
            watch.append(f"p95 latency {p95:.1f}ms is above 80% of the switch threshold")
        if metrics["inactive_days"] >= thresholds.inactive_after_days:
            watch.append(f"no recorded activity for {metrics['inactive_days']:.1f} days; run a keepalive read before a free-plan pause")
        status = "switch_recommended" if critical else "watch" if watch else "healthy"
        return MonitorReport(
            status=status,
            reasons=critical + watch,
            metrics=metrics,
            recommended_targets=list(dict.fromkeys(targets)),
            generated_at=datetime.now(timezone.utc).isoformat(),
        )
