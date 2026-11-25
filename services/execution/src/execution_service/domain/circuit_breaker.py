"""Fail-closed market data quality check and broker circuit breaker."""

from __future__ import annotations

from dataclasses import dataclass, replace
from datetime import datetime, timedelta

DEFAULT_STALE_SECONDS = 120


@dataclass(frozen=True)
class DataQuality:
    is_stale: bool
    age_seconds: int
    reason: str


def assess_data_quality(
    latest_tick_time: datetime | None,
    now: datetime,
    *,
    max_stale_seconds: int = DEFAULT_STALE_SECONDS,
) -> DataQuality:
    if latest_tick_time is None:
        return DataQuality(
            is_stale=True, age_seconds=max_stale_seconds + 1, reason="No market tick"
        )
    age = int(max(0.0, (now - latest_tick_time).total_seconds()))
    if age > max_stale_seconds:
        return DataQuality(
            is_stale=True,
            age_seconds=age,
            reason=f"Market tick age {age}s exceeds limit {max_stale_seconds}s",
        )
    return DataQuality(is_stale=False, age_seconds=age, reason="fresh")


@dataclass(frozen=True)
class CircuitBreaker:
    failure_count: int = 0
    threshold: int = 3
    opened_until: datetime | None = None

    def is_open(self, now: datetime) -> bool:
        return self.opened_until is not None and now <= self.opened_until

    def record_success(self) -> CircuitBreaker:
        return replace(self, failure_count=0, opened_until=None)

    def record_failure(self, now: datetime, cooldown_seconds: int = 60) -> CircuitBreaker:
        failures = self.failure_count + 1
        opened_until = (
            now + timedelta(seconds=cooldown_seconds)
            if failures >= self.threshold
            else self.opened_until
        )
        return replace(self, failure_count=failures, opened_until=opened_until)
