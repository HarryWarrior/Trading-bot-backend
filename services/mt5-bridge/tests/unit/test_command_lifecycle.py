"""Unit tests for MT5 command queue lifecycle, TRADE_RETCODE mapping, and hedging safety."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from decimal import Decimal

import pytest

from mt5_bridge_service.domain.command import (
    CommandAck,
    CommandAction,
    CommandStatus,
    RetcodeClass,
    classify_retcode,
)
from mt5_bridge_service.domain.errors import InvalidCommand


def test_classify_mt5_retcodes():
    assert classify_retcode(10009) == RetcodeClass.FILLED  # TRADE_RETCODE_DONE
    assert classify_retcode(10008) == RetcodeClass.FILLED  # TRADE_RETCODE_PLACED
    assert classify_retcode(10010) == RetcodeClass.FILLED  # TRADE_RETCODE_DONE_PARTIAL
    assert classify_retcode(10012) == RetcodeClass.AMBIGUOUS  # TRADE_RETCODE_TIMEOUT
    assert classify_retcode(10031) == RetcodeClass.AMBIGUOUS  # TRADE_RETCODE_CONNECTION
    assert classify_retcode(10004) == RetcodeClass.PRICE_MOVED  # TRADE_RETCODE_REQUOTE
    assert classify_retcode(10020) == RetcodeClass.PRICE_MOVED  # TRADE_RETCODE_PRICE_CHANGED
    assert classify_retcode(10019) == RetcodeClass.TERMINAL_REJECT  # TRADE_RETCODE_NO_MONEY


def test_close_position_requires_position_ticket_for_hedging():
    from mt5_bridge_service.domain.command import BrokerCommand

    now = datetime(2026, 3, 2, 12, 0, tzinfo=UTC)
    with pytest.raises(InvalidCommand):
        BrokerCommand.create(
            id="c1",
            user_id="u1",
            account_ref="123@Demo",
            command_id="cmd-1",
            deployment_id="dep-1",
            action=CommandAction.CLOSE_POSITION,
            symbol="EURUSD",
            side="BUY",
            volume_lots=Decimal("0.10"),
            position_ticket=None,
            now=now,
        )


def test_command_ack_maps_ambiguous_timeout_without_retry():
    from mt5_bridge_service.domain.command import BrokerCommand

    now = datetime(2026, 3, 2, 12, 0, tzinfo=UTC)
    cmd = BrokerCommand.create(
        id="c1",
        user_id="u1",
        account_ref="123@Demo",
        command_id="cmd-1",
        deployment_id="dep-1",
        action=CommandAction.OPEN_MARKET,
        symbol="EURUSD",
        side="BUY",
        volume_lots=Decimal("0.20"),
        sl=Decimal("1.09500"),
        tp=Decimal("1.10500"),
        now=now,
    )
    leased = cmd.lease(now + timedelta(seconds=1), lease_seconds=15)
    assert leased.status == CommandStatus.LEASED

    acked = leased.apply_ack(
        CommandAck(
            outcome="ambiguous",
            retcode=10012,
            message="TRADE_RETCODE_TIMEOUT",
        ),
        at=now + timedelta(seconds=3),
    )
    assert acked.status == CommandStatus.AMBIGUOUS_TIMEOUT
    assert acked.retcode == 10012
