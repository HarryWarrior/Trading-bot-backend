"""Unit tests for bridge market candles, live quotes, and open positions ingest."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from decimal import Decimal

import pytest

from mt5_bridge_service.domain.market import MarketCandle, OpenPositionSnapshot, QuoteSnapshot


def test_market_candle_and_quote_require_aware_utc():
    with pytest.raises(ValueError):
        MarketCandle(
            user_id="u1",
            account_ref="123@Demo",
            symbol="EURUSD",
            timeframe="M15",
            time=datetime(2026, 3, 2, 12, 0),
            open=Decimal("1.1"),
            high=Decimal("1.2"),
            low=Decimal("1.0"),
            close=Decimal("1.15"),
            tick_volume=100,
        )

    t0 = datetime(2026, 3, 2, 12, 0, tzinfo=UTC)
    quote = QuoteSnapshot(
        user_id="u1",
        account_ref="123@Demo",
        symbol="EURUSD",
        bid=Decimal("1.10000"),
        ask=Decimal("1.10012"),
        spread_points=12,
        point=Decimal("0.00001"),
        contract_size=Decimal("100000"),
        volume_min=Decimal("0.01"),
        volume_step=Decimal("0.01"),
        volume_max=Decimal("100.00"),
        tick_time=t0,
        received_at=t0 + timedelta(seconds=1),
    )
    assert quote.spread_points == 12


def test_open_position_snapshot_tracks_ticket():
    t0 = datetime(2026, 3, 2, 12, 0, tzinfo=UTC)
    pos = OpenPositionSnapshot(
        user_id="u1",
        account_ref="123@Demo",
        ticket=991122,
        symbol="EURUSD",
        side="BUY",
        volume_lots=Decimal("0.50"),
        open_price=Decimal("1.10000"),
        sl=Decimal("1.09500"),
        tp=Decimal("1.11000"),
        profit=Decimal("25.00"),
        magic=3001,
        comment="TB:cmd1",
        opened_at=t0,
        updated_at=t0,
    )
    assert pos.ticket == 991122
