"""Unit tests for Spec 018 real idempotent journal PnL/R settlement in ReconcileDeployment."""

from __future__ import annotations

from dataclasses import replace
from datetime import UTC, datetime
from decimal import Decimal

import pytest

from execution_service.adapters.outbound.memory_repositories import InMemoryExecutionStore
from execution_service.application.use_cases.coordinator import ReconcileDeployment
from execution_service.application.use_cases.demo_pipeline import GetDeploymentParity
from execution_service.domain.deployment import (
    Deployment,
    DeploymentMode,
    DeploymentStatus,
    PendingSettlement,
)
from execution_service.domain.models import AccountInfo, JournalTradeInfo
from execution_service.domain.position_manager import PositionManagementState
from execution_service.domain.reconcile import BrokerPositionView, ExpectedPositionView


class _FakeClock:
    def __init__(self, now: datetime) -> None:
        self._now = now

    def now(self) -> datetime:
        return self._now


class _SeqIds:
    def __init__(self) -> None:
        self._n = 0

    def new_id(self) -> str:
        self._n += 1
        return f"id-{self._n}"


class _FakeBroker:
    def __init__(self, positions: list[BrokerPositionView]) -> None:
        self.positions = positions
        self.armed: list[bool] = []

    async def get_account(self, user_id: str, account_ref: str) -> AccountInfo | None:
        return AccountInfo(
            account_ref=account_ref,
            trade_mode="real",
            margin_mode="hedging",
            balance=Decimal("5000.00"),
            equity=Decimal("5000.00"),
            status="connected",
            order_execution_enabled=True,
            allow_real_execution=True,
        )

    async def arm_account(self, user_id: str, account_ref: str, armed: bool) -> None:
        self.armed.append(armed)

    async def place_market_order(self, **kwargs):
        raise NotImplementedError

    async def close_position(self, **kwargs):
        raise NotImplementedError

    async def list_open_positions(self, user_id: str, account_ref: str) -> list[BrokerPositionView]:
        return list(self.positions)


class _FakeJournal:
    def __init__(self, trades: dict[str, JournalTradeInfo] | None = None) -> None:
        self.trades = trades or {}
        self.calls: list[tuple[str, str, str]] = []

    async def get_trade_by_position(
        self, user_id: str, account_ref: str, position_id: str
    ) -> JournalTradeInfo | None:
        self.calls.append((user_id, account_ref, position_id))
        return self.trades.get(position_id)


class _NullBacktester:
    async def get_run(self, user_id: str, run_id: str):
        return None


def _make_live_dep(
    now: datetime, *, ticket: int = 9001, initial_sl: Decimal | None = Decimal("2590.00")
) -> Deployment:
    base = Deployment.create(
        id="dep-live-1",
        user_id="u1",
        name="Gold Real",
        strategy_id="s1",
        strategy_version_id="v1",
        template_key="ema_cross",
        symbol="XAUUSD",
        timeframe="H1",
        account_ref="real-01",
        mode_target=DeploymentMode.BROKER_DEMO,
        now=now,
    )
    risk_dist = abs(Decimal("2600.00") - initial_sl) if initial_sl is not None else None
    return replace(
        base,
        mode=DeploymentMode.LIVE,
        status=DeploymentStatus.LIVE_RUNNING,
        broker_symbol="XAUUSD.pro",
        consecutive_losses=2,
        daily_realized_loss_usd=Decimal("50.00"),
        daily_loss_date="2026-12-20",  # previous UTC day -> should reset on 2026-12-21
        open_positions=(
            ExpectedPositionView(
                position_ticket=ticket,
                symbol="XAUUSD.pro",
                side="BUY",
                volume_lots=Decimal("0.20"),
                entry_price=Decimal("2600.00"),
                sl=initial_sl,
                tp=Decimal("2620.00"),
            ),
        ),
        position_states=(
            PositionManagementState(
                deployment_id="dep-live-1",
                position_ticket=ticket,
                symbol="XAUUSD.pro",
                side="BUY",
                entry_price=Decimal("2600.00"),
                initial_sl=initial_sl,
                initial_risk_dist=risk_dist,
                current_sl=initial_sl,
                current_tp=Decimal("2620.00"),
                updated_at=now,
            ),
        ),
    )


@pytest.mark.asyncio
async def test_reconcile_retains_pending_settlement_until_journal_returns_trade_and_dedupes() -> (
    None
):
    now = datetime(2026, 12, 21, 14, 0, tzinfo=UTC)
    store = InMemoryExecutionStore()
    dep = _make_live_dep(now, ticket=9001, initial_sl=Decimal("2590.00"))
    # Seed pending settlement with tick metadata (simulating entry snapshot)
    dep = replace(
        dep,
        pending_settlements=(
            PendingSettlement(
                position_ticket=9001,
                initial_sl=Decimal("2590.00"),
                initial_risk_dist=Decimal("10.00"),
                entry_price=Decimal("2600.00"),
                volume_lots=Decimal("0.20"),
                tick_value=Decimal("1.00"),
                tick_size=Decimal("0.01"),
                side="BUY",
                symbol="XAUUSD.pro",
                closed_detected_at=now,
            ),
        ),
        open_positions=(),
        position_states=(),
    )
    await store.create_deployment(dep)
    broker = _FakeBroker(positions=[])
    journal = _FakeJournal()
    reconcile = ReconcileDeployment(store, broker, _FakeClock(now), _SeqIds(), journal=journal)

    # First reconcile: journal returns None (404) -> snapshot retained, unpriced_closures_count = 1
    d1, mismatches = await reconcile.execute("u1", dep.id, settle_broker_closures=True)
    assert mismatches == []
    assert len(d1.pending_settlements) == 1
    assert d1.settled_position_tickets == ()
    assert d1.consecutive_losses == 2

    parity_UC = GetDeploymentParity(store, _NullBacktester())
    parity1 = await parity_UC.execute("u1", dep.id)
    assert parity1.unpriced_closures_count == 1

    # Second reconcile: journal returns closed MT5 loss trade on today UTC
    # initial_risk_usd = (10.00 / 0.01) * 1.00 * 0.20 = 200.00 USD
    # net_pnl_usd = -205.00 -> r_multiple = -205 / 200 = -1.0250
    journal.trades["9001"] = JournalTradeInfo(
        position_id="9001",
        symbol="XAUUSD.pro",
        side="buy",
        volume_lots=Decimal("0.20"),
        open_time=datetime(2026, 12, 21, 10, 0, tzinfo=UTC),
        close_time=datetime(2026, 12, 21, 13, 30, tzinfo=UTC),
        open_price=Decimal("2600.00"),
        close_price=Decimal("2589.80"),
        net_pnl_usd=Decimal("-205.00"),
        source="mt5",
    )
    d2, mismatches = await reconcile.execute("u1", dep.id, settle_broker_closures=True)
    assert mismatches == []
    assert d2.pending_settlements == ()
    assert d2.settled_position_tickets == ("9001",)
    # Previous day's 50.00 reset on UTC date rollover; only today's 205.00 counts
    assert d2.daily_loss_date == "2026-12-21"
    assert d2.daily_realized_loss_usd == Decimal("205.00")
    assert d2.consecutive_losses == 3

    events = await store.list_events("u1", dep.id)
    closed_events = [e for e in events if e.event_type == "POSITION_CLOSED"]
    assert len(closed_events) == 1
    assert closed_events[0].payload["net_pnl_usd"] == "-205.00"
    assert closed_events[0].payload["r_multiple"] == "-1.0250"
    assert closed_events[0].payload["settled_from_journal"] is True

    # Third reconcile with duplicate pending_settlement for 9001 -> deduped, no double count
    dup_dep = replace(
        d2,
        pending_settlements=(
            PendingSettlement(
                position_ticket=9001,
                initial_sl=Decimal("2590.00"),
                initial_risk_dist=Decimal("10.00"),
                entry_price=Decimal("2600.00"),
                volume_lots=Decimal("0.20"),
                tick_value=Decimal("1.00"),
                tick_size=Decimal("0.01"),
            ),
        ),
    )
    await store.save_deployment(dup_dep)
    d3, _ = await reconcile.execute("u1", dep.id, settle_broker_closures=True)
    assert d3.pending_settlements == ()
    assert d3.daily_realized_loss_usd == Decimal("205.00")
    assert d3.consecutive_losses == 3


@pytest.mark.asyncio
async def test_reconcile_consecutive_losses_resets_only_on_positive_pnl_and_utc_close_date() -> (
    None
):
    now = datetime(2026, 12, 21, 14, 0, tzinfo=UTC)
    store = InMemoryExecutionStore()
    dep = replace(
        _make_live_dep(now, ticket=9002, initial_sl=None),
        open_positions=(),
        position_states=(),
        daily_realized_loss_usd=Decimal("0.00"),
        daily_loss_date="2026-12-21",
        consecutive_losses=2,
        pending_settlements=(
            PendingSettlement(
                position_ticket=9002,
                initial_sl=None,
                initial_risk_dist=None,
                entry_price=Decimal("2600.00"),
                volume_lots=Decimal("0.10"),
            ),
            PendingSettlement(
                position_ticket=9003,
                initial_sl=Decimal("2590.00"),
                initial_risk_dist=Decimal("10.00"),
                entry_price=Decimal("2600.00"),
                volume_lots=Decimal("0.10"),
                tick_value=Decimal("1.00"),
                tick_size=Decimal("0.01"),
            ),
        ),
    )
    await store.create_deployment(dep)
    journal = _FakeJournal(
        {
            # Breakeven (0.00) closed yesterday UTC -> does NOT reset consecutive_losses or add to today's loss
            "9002": JournalTradeInfo(
                position_id="9002",
                symbol="XAUUSD.pro",
                side="buy",
                volume_lots=Decimal("0.10"),
                open_time=datetime(2026, 12, 20, 20, 0, tzinfo=UTC),
                close_time=datetime(2026, 12, 20, 23, 55, tzinfo=UTC),
                open_price=Decimal("2600.00"),
                close_price=Decimal("2600.00"),
                net_pnl_usd=Decimal("0.00"),
                source="mt5",
            ),
            # Loss closed yesterday UTC -> increments consecutive_losses, NOT attributed to today's UTC daily loss
            "9003": JournalTradeInfo(
                position_id="9003",
                symbol="XAUUSD.pro",
                side="buy",
                volume_lots=Decimal("0.10"),
                open_time=datetime(2026, 12, 20, 21, 0, tzinfo=UTC),
                close_time=datetime(2026, 12, 20, 23, 59, tzinfo=UTC),
                open_price=Decimal("2600.00"),
                close_price=Decimal("2590.00"),
                net_pnl_usd=Decimal("-100.00"),
                source="mt5",
            ),
        }
    )
    reconcile = ReconcileDeployment(
        store, _FakeBroker([]), _FakeClock(now), _SeqIds(), journal=journal
    )
    d1, _ = await reconcile.execute("u1", dep.id, settle_broker_closures=True)
    assert d1.consecutive_losses == 3
    assert d1.daily_realized_loss_usd == Decimal("0.00")

    events = await store.list_events("u1", dep.id)
    by_ticket = {
        e.payload["position_ticket"]: e.payload for e in events if e.event_type == "POSITION_CLOSED"
    }
    # Missing initial_sl -> r_multiple MUST be None
    assert by_ticket[9002]["r_multiple"] is None

    # Now a positive trade resets consecutive_losses to 0
    dep_win = replace(
        d1,
        pending_settlements=(
            PendingSettlement(
                position_ticket=9004,
                initial_sl=Decimal("2590.00"),
                initial_risk_dist=Decimal("10.00"),
                entry_price=Decimal("2600.00"),
                volume_lots=Decimal("0.10"),
                tick_value=Decimal("1.00"),
                tick_size=Decimal("0.01"),
            ),
        ),
    )
    await store.save_deployment(dep_win)
    journal.trades["9004"] = JournalTradeInfo(
        position_id="9004",
        symbol="XAUUSD.pro",
        side="buy",
        volume_lots=Decimal("0.10"),
        open_time=datetime(2026, 12, 21, 10, 0, tzinfo=UTC),
        close_time=datetime(2026, 12, 21, 12, 0, tzinfo=UTC),
        open_price=Decimal("2600.00"),
        close_price=Decimal("2615.00"),
        net_pnl_usd=Decimal("150.00"),
        source="mt5",
    )
    d2, _ = await reconcile.execute("u1", dep.id, settle_broker_closures=True)
    assert d2.consecutive_losses == 0
    assert d2.daily_realized_loss_usd == Decimal("0.00")
