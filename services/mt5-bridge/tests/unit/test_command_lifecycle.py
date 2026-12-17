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


def test_fetch_candles_command_creation_and_ttl_limits():
    from mt5_bridge_service.domain.command import BrokerCommand

    now = datetime(2026, 3, 2, 12, 0, tzinfo=UTC)
    start = datetime(2026, 1, 1, 0, 0, tzinfo=UTC)
    end = datetime(2026, 3, 1, 0, 0, tzinfo=UTC)

    cmd = BrokerCommand.create(
        id="c-fc-1",
        user_id="u1",
        account_ref="123@XMGlobal-MT5 2",
        command_id="cmd-fc-1",
        deployment_id="backtester-sync",
        action=CommandAction.FETCH_CANDLES,
        symbol="eurusd",
        timeframe="m15",
        start_time=start,
        end_time=end,
        ttl_seconds=300,
        now=now,
    )
    assert cmd.action == CommandAction.FETCH_CANDLES
    assert cmd.symbol == "EURUSD"
    assert cmd.timeframe == "M15"
    assert cmd.start_time == start
    assert cmd.end_time == end
    assert cmd.side is None
    assert cmd.volume_lots is None
    assert cmd.position_ticket is None
    assert cmd.expires_at == now + timedelta(seconds=300)

    # Default TTL stays 60s
    default_cmd = BrokerCommand.create(
        id="c-fc-2",
        user_id="u1",
        account_ref="123@Demo",
        command_id="cmd-fc-2",
        deployment_id="backtester-sync",
        action=CommandAction.FETCH_CANDLES,
        symbol="EURUSD",
        timeframe="H1",
        start_time=start,
        end_time=end,
        now=now,
    )
    assert default_cmd.expires_at == now + timedelta(seconds=60)

    # TTL > 300 or <= 0 rejected
    for bad_ttl in (0, -5, 301):
        with pytest.raises(InvalidCommand):
            BrokerCommand.create(
                id="c-bad-ttl",
                user_id="u1",
                account_ref="123@Demo",
                command_id="cmd-bad-ttl",
                deployment_id="backtester-sync",
                action=CommandAction.FETCH_CANDLES,
                symbol="EURUSD",
                timeframe="H1",
                start_time=start,
                end_time=end,
                ttl_seconds=bad_ttl,
                now=now,
            )


@pytest.mark.parametrize(
    "kwargs",
    [
        {"symbol": "  "},
        {"timeframe": None},
        {"timeframe": "H2"},
        {"start_time": None},
        {"end_time": None},
        {"start_time": datetime(2026, 1, 1, 0, 0)},  # naive
        {"end_time": datetime(2026, 3, 1, 0, 0)},  # naive
        {"start_time": datetime(2026, 3, 1, 0, 0, tzinfo=UTC)},  # start == end
        {
            "start_time": datetime(2026, 3, 2, 0, 0, tzinfo=UTC),
            "end_time": datetime(2026, 3, 1, 0, 0, tzinfo=UTC),
        },
    ],
)
def test_fetch_candles_validation_rejects_invalid_inputs(kwargs: dict):
    from mt5_bridge_service.domain.command import BrokerCommand

    now = datetime(2026, 3, 2, 12, 0, tzinfo=UTC)
    params = {
        "id": "c-bad",
        "user_id": "u1",
        "account_ref": "123@Demo",
        "command_id": "cmd-bad",
        "deployment_id": "backtester-sync",
        "action": CommandAction.FETCH_CANDLES,
        "symbol": "EURUSD",
        "timeframe": "M15",
        "start_time": datetime(2026, 1, 1, 0, 0, tzinfo=UTC),
        "end_time": datetime(2026, 3, 1, 0, 0, tzinfo=UTC),
        "now": now,
    }
    params.update(kwargs)
    with pytest.raises(InvalidCommand):
        BrokerCommand.create(**params)
