"""Deterministic OHLCV data integrity validation and causal forward-fill."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from typing import Literal

from backtester_service.domain.errors import InvalidBacktestRequest
from backtester_service.domain.models import Bar, DataIntegrityReport

_TIMEFRAME_SECONDS: dict[str, int] = {
    "M1": 60,
    "M5": 300,
    "M15": 900,
    "M30": 1800,
    "H1": 3600,
    "H4": 14400,
    "D1": 86400,
}

_MAX_FFILL_EXPANSION_BARS = 50_000


def _is_fx_weekend(ts: datetime) -> bool:
    """Return True during standard 24/5 FX weekend closure (Fri 22:00 .. Sun 22:00 UTC)."""
    utc = ts.astimezone(UTC)
    wd = utc.weekday()
    if wd == 5:  # Saturday
        return True
    if wd == 4 and utc.hour >= 22:  # Friday >= 22:00 UTC
        return True
    if wd == 6 and utc.hour < 22:  # Sunday < 22:00 UTC
        return True
    return False


class OhlcvIntegrityValidator:
    """Validates OHLCV bars before simulation; optionally performs strictly causal ffill."""

    def validate_and_prepare(
        self,
        bars: list[Bar],
        timeframe: str,
        *,
        missing_fill_policy: Literal["none", "ffill"] = "none",
        market_calendar: Literal["fx_24_5", "crypto_24_7"] = "fx_24_5",
    ) -> tuple[DataIntegrityReport, list[Bar]]:
        if missing_fill_policy not in ("none", "ffill"):
            raise InvalidBacktestRequest(
                f"Invalid missing_fill_policy {missing_fill_policy!r}; only 'none' or 'ffill' is allowed"
            )

        if not bars:
            report = DataIntegrityReport(
                bars_count=0,
                start_utc=None,
                end_utc=None,
                is_strictly_monotonic=False,
                duplicate_timestamps_count=0,
                missing_calendar_bars_count=0,
                ohlc_invariant_valid=True,
                non_positive_price_or_volume_count=0,
                missing_fill_policy=missing_fill_policy,
                passed=False,
            )
            return report, []

        seen_times: set[datetime] = set()
        duplicate_count = 0
        is_monotonic = True
        ohlc_valid = True
        non_pos_count = 0

        prev_time: datetime | None = None
        for bar in bars:
            t_utc = bar.time.astimezone(UTC)
            if t_utc in seen_times:
                duplicate_count += 1
            seen_times.add(t_utc)
            if prev_time is not None and t_utc <= prev_time:
                is_monotonic = False
            prev_time = t_utc

            if (
                bar.open <= 0
                or bar.high <= 0
                or bar.low <= 0
                or bar.close <= 0
                or bar.volume < 0
                or bar.spread_points < 0
            ):
                non_pos_count += 1

            max_oc = max(bar.open, bar.close)
            min_oc = min(bar.open, bar.close)
            if bar.high < max_oc or bar.low > min_oc or bar.high < bar.low:
                ohlc_valid = False

        step_sec = _TIMEFRAME_SECONDS.get(timeframe.strip().upper())
        missing_count = 0
        prepared: list[Bar] = []

        if step_sec is not None and is_monotonic and duplicate_count == 0:
            step = timedelta(seconds=step_sec)
            for idx, bar in enumerate(bars):
                if idx > 0:
                    prev_bar = bars[idx - 1]
                    slot = prev_bar.time.astimezone(UTC) + step
                    curr_t = bar.time.astimezone(UTC)
                    # Guard against multi-year gaps spinning forever
                    raw_slots = (
                        int((curr_t - prev_bar.time.astimezone(UTC)).total_seconds() // step_sec)
                        - 1
                    )
                    if raw_slots > 0 and raw_slots <= _MAX_FFILL_EXPANSION_BARS:
                        while slot < curr_t:
                            skip = market_calendar == "fx_24_5" and _is_fx_weekend(slot)
                            if not skip:
                                missing_count += 1
                                if (
                                    missing_fill_policy == "ffill"
                                    and ohlc_valid
                                    and non_pos_count == 0
                                ):
                                    # Strictly causal forward-fill using only previous closed bar close
                                    prepared.append(
                                        Bar(
                                            time=slot,
                                            open=prev_bar.close,
                                            high=prev_bar.close,
                                            low=prev_bar.close,
                                            close=prev_bar.close,
                                            volume=0,
                                            spread_points=prev_bar.spread_points,
                                        )
                                    )
                            slot += step
                    elif raw_slots > _MAX_FFILL_EXPANSION_BARS:
                        missing_count += raw_slots
                prepared.append(bar)
        else:
            prepared = list(bars)

        passed = is_monotonic and duplicate_count == 0 and ohlc_valid and non_pos_count == 0
        out_bars = prepared if (passed and missing_fill_policy == "ffill") else list(bars)
        report = DataIntegrityReport(
            bars_count=len(out_bars),
            start_utc=out_bars[0].time.astimezone(UTC),
            end_utc=out_bars[-1].time.astimezone(UTC),
            is_strictly_monotonic=is_monotonic,
            duplicate_timestamps_count=duplicate_count,
            missing_calendar_bars_count=missing_count,
            ohlc_invariant_valid=ohlc_valid,
            non_positive_price_or_volume_count=non_pos_count,
            missing_fill_policy=missing_fill_policy,
            passed=passed,
        )
        return report, out_bars
