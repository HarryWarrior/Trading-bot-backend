"""Unit tests for MT5 hedging position reconciliation (BookMismatch) and fail-closed timeouts."""

from __future__ import annotations

from datetime import UTC, datetime
from decimal import Decimal

from execution_service.domain.reconcile import (
    BrokerPositionView,
    ExpectedPositionView,
    reconcile_positions,
)

T0 = datetime(2026, 3, 2, 12, 0, tzinfo=UTC)


def test_reconcile_hedging_book_passes_when_tickets_and_volumes_match():
    expected = [
        ExpectedPositionView(
            position_ticket=101, symbol="EURUSD", side="BUY", volume_lots=Decimal("0.10")
        ),
        ExpectedPositionView(
            position_ticket=102, symbol="EURUSD", side="SELL", volume_lots=Decimal("0.20")
        ),
    ]
    actual = [
        BrokerPositionView(
            ticket=101,
            symbol="EURUSD",
            side="BUY",
            volume_lots=Decimal("0.10"),
            open_price=Decimal("1.1000"),
            sl=None,
            tp=None,
            magic=3001,
            comment="TB:c1",
        ),
        BrokerPositionView(
            ticket=102,
            symbol="EURUSD",
            side="SELL",
            volume_lots=Decimal("0.20"),
            open_price=Decimal("1.1010"),
            sl=None,
            tp=None,
            magic=3001,
            comment="TB:c2",
        ),
    ]
    assert reconcile_positions(expected, actual, tracked_magic=3001) == []


def test_reconcile_detects_missing_or_rogue_tracked_positions_as_book_mismatch():
    expected = [
        ExpectedPositionView(
            position_ticket=101, symbol="EURUSD", side="BUY", volume_lots=Decimal("0.10")
        ),
    ]
    actual = [
        BrokerPositionView(
            ticket=999,
            symbol="EURUSD",
            side="BUY",
            volume_lots=Decimal("0.50"),
            open_price=Decimal("1.1000"),
            sl=None,
            tp=None,
            magic=3001,
            comment="TB:rogue",
        ),
    ]
    mismatches = reconcile_positions(expected, actual, tracked_magic=3001)
    assert len(mismatches) == 2
    assert any(m.position_ticket == 101 for m in mismatches)
    assert any(m.position_ticket == 999 for m in mismatches)
