"""Fail-closed market data quality check, timeframe/weekend awareness, and circuit breaker."""

from __future__ import annotations

from dataclasses import dataclass, replace
from datetime import UTC, datetime, timedelta

DEFAULT_STALE_SECONDS = 120

TIMEFRAME_SECONDS: dict[str, int] = {
    "M1": 60,
    "M5": 300,
    "M15": 900,
    "M30": 1800,
    "H1": 3600,
    "H4": 14400,
    "D1": 86400,
}


@dataclass(frozen=True)
class DataQuality:
    is_stale: bool
    age_seconds: int
    reason: str
    market_closed: bool = False


def is_fx_weekend(now: datetime) -> bool:
    """Return True during standard FX weekend closure (Fri 22:00 UTC - Sun 22:00 UTC)."""
    utc = now.astimezone(UTC) if now.tzinfo is not None else now.replace(tzinfo=UTC)
    weekday = utc.weekday()
    if weekday == 4 and utc.hour >= 22:
        return True
    if weekday == 5:
        return True
    return weekday == 6 and utc.hour < 22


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


def assess_data_quality_for_timeframe(
    latest_tick_time: datetime | None,
    latest_bar_time: datetime | None,
    timeframe: str,
    now: datetime,
    *,
    market_open: bool = True,
    quote_stale_seconds: int | None = None,
) -> DataQuality:
    """Assess data freshness using timeframe-aware TTL and weekend closure awareness."""
    if not market_open or is_fx_weekend(now):
        return DataQuality(
            is_stale=False,
            age_seconds=0,
            reason="Market closed (weekend or holiday)",
            market_closed=True,
        )

    tf_sec = TIMEFRAME_SECONDS.get(timeframe.strip().upper(), 900)
    ttl = quote_stale_seconds if quote_stale_seconds is not None else max(300, tf_sec * 2)

    ref_ts = latest_tick_time if latest_tick_time is not None else latest_bar_time
    if ref_ts is None:
        return DataQuality(
            is_stale=True,
            age_seconds=ttl + 1,
            reason="No market tick or bar",
            market_closed=False,
        )

    age = int(max(0.0, (now - ref_ts).total_seconds()))
    if age > ttl:
        return DataQuality(
            is_stale=True,
            age_seconds=age,
            reason=f"Market data age {age}s exceeds {timeframe.upper()} limit {ttl}s",
            market_closed=False,
        )
    return DataQuality(is_stale=False, age_seconds=age, reason="fresh", market_closed=False)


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
