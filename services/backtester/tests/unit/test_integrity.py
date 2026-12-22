"""Unit tests for OhlcvIntegrityValidator and SymbolSpec."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from decimal import Decimal

import pytest

from backtester_service.domain.errors import InvalidBacktestRequest
from backtester_service.domain.integrity import OhlcvIntegrityValidator
from backtester_service.domain.models import Bar, SymbolSpec

T0 = datetime(2026, 3, 2, 10, 0, tzinfo=UTC)


def _bar(ts: datetime, o: str, h: str, lo: str, c: str, vol: int = 100) -> Bar:
    return Bar(
        time=ts,
        open=Decimal(o),
        high=Decimal(h),
        low=Decimal(lo),
        close=Decimal(c),
        volume=vol,
        spread_points=10,
    )


def test_symbol_spec_for_symbol_defaults():
    eur = SymbolSpec.for_symbol("EURUSD")
    assert eur.pip_size == Decimal("0.0001")
    assert eur.tick_size == Decimal("0.00001")
    assert eur.point == Decimal("0.00001")
    assert eur.contract_size == Decimal("100000")
    assert eur.triple_swap_weekday == 2
    assert eur.rollover_hour_utc == 21

    jpy = SymbolSpec.for_symbol("USDJPY")
    assert jpy.pip_size == Decimal("0.01")
    assert jpy.tick_size == Decimal("0.001")
    assert jpy.contract_size == Decimal("100000")

    xau = SymbolSpec.for_symbol("XAUUSD")
    assert xau.pip_size == Decimal("0.01")
    assert xau.tick_size == Decimal("0.01")
    assert xau.contract_size == Decimal("100")


def test_integrity_validator_rejects_bfill_and_non_monotonic_duplicates():
    validator = OhlcvIntegrityValidator()
    b0 = _bar(T0, "1.1000", "1.1010", "1.0990", "1.1005")
    b1 = _bar(T0 + timedelta(minutes=15), "1.1005", "1.1020", "1.1000", "1.1015")

    with pytest.raises(InvalidBacktestRequest):
        validator.validate_and_prepare([b0, b1], "M15", missing_fill_policy="bfill")  # type: ignore[arg-type]

    # Non-monotonic order fails fast
    report_non_mono, _ = validator.validate_and_prepare([b1, b0], "M15")
    assert report_non_mono.is_strictly_monotonic is False
    assert report_non_mono.passed is False

    # Duplicate timestamp fails fast
    report_dup, _ = validator.validate_and_prepare([b0, b0], "M15")
    assert report_dup.duplicate_timestamps_count == 1
    assert report_dup.is_strictly_monotonic is False
    assert report_dup.passed is False


def test_integrity_validator_flags_ohlc_invariant_and_negative_volume():
    validator = OhlcvIntegrityValidator()
    bad_ohlc = _bar(T0, "1.1000", "1.1010", "1.0990", "1.1020")  # close > high
    report_ohlc, _ = validator.validate_and_prepare([bad_ohlc], "M15")
    assert report_ohlc.ohlc_invariant_valid is False
    assert report_ohlc.passed is False

    neg_vol = _bar(T0, "1.1000", "1.1010", "1.0990", "1.1005", vol=-5)
    report_vol, _ = validator.validate_and_prepare([neg_vol], "M15")
    assert report_vol.non_positive_price_or_volume_count == 1
    assert report_vol.passed is False


def test_integrity_validator_fx_weekend_vs_gap_and_causal_ffill():
    validator = OhlcvIntegrityValidator()
    # Friday 21:45 UTC -> Sunday 22:00 UTC is normal FX weekend closure (0 missing bars on fx_24_5)
    fri = _bar(datetime(2026, 3, 6, 21, 45, tzinfo=UTC), "1.1000", "1.1010", "1.0990", "1.1005")
    sun = _bar(datetime(2026, 3, 8, 22, 0, tzinfo=UTC), "1.1005", "1.1020", "1.1000", "1.1015")

    fx_report, fx_bars = validator.validate_and_prepare(
        [fri, sun], "M15", market_calendar="fx_24_5"
    )
    assert fx_report.passed is True
    assert fx_report.missing_calendar_bars_count == 0
    assert len(fx_bars) == 2

    crypto_report, _ = validator.validate_and_prepare(
        [fri, sun], "M15", market_calendar="crypto_24_7"
    )
    assert crypto_report.missing_calendar_bars_count > 0

    # Weekday 15-min gap: 10:00 -> 10:45 misses 10:15 and 10:30 (2 missing bars)
    g0 = _bar(T0, "1.1000", "1.1010", "1.0990", "1.1005")
    g1 = _bar(T0 + timedelta(minutes=45), "1.1020", "1.1030", "1.1015", "1.1025")
    gap_report, filled = validator.validate_and_prepare(
        [g0, g1], "M15", missing_fill_policy="ffill"
    )
    assert gap_report.passed is True
    assert gap_report.missing_calendar_bars_count == 2
    assert len(filled) == 4
    # Causal ffill copies ONLY previous close (1.1005), never future g1 open/close (1.1020/1.1025)
    assert filled[1].time == T0 + timedelta(minutes=15)
    assert filled[1].open == Decimal("1.1005")
    assert filled[1].close == Decimal("1.1005")
    assert filled[1].volume == 0
    assert filled[2].time == T0 + timedelta(minutes=30)
    assert filled[2].close == Decimal("1.1005")
