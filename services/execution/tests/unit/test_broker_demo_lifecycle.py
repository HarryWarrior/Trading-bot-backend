"""Unit tests for Spec 016 broker_demo lifecycle, from-backtest, preflight, D1/D2/D3, and parity."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from decimal import Decimal

import pytest

from execution_service.adapters.outbound.memory_repositories import InMemoryExecutionStore
from execution_service.adapters.outbound.paper_broker import PaperBrokerGateway
from execution_service.application.use_cases.coordinator import (
    CreateDeployment,
    CreateDeploymentFromBacktest,
    FlattenDeployment,
    GetDeploymentParity,
    GetDeploymentPreflight,
    StartBrokerDemo,
    StartPaper,
    StepDeployment,
    SyncPreflightWarmupCandles,
)
from execution_service.domain.deployment import (
    DeploymentMode,
    DeploymentStatus,
    compute_magic_number,
)
from execution_service.domain.errors import (
    AccountModeMismatch,
    PreflightFailed,
    VersionSaveRequired,
)
from execution_service.domain.models import (
    AccountInfo,
    BarData,
    BrokerPlacementResult,
    MarketFeedContext,
    QuoteData,
    StrategyIntent,
)
from execution_service.domain.reconcile import BrokerPositionView, reconcile_positions
from trading_shared.audit import AuditEventDraft


class _Clock:
    def __init__(self) -> None:
        self.current = datetime(2026, 6, 8, 12, 0, tzinfo=UTC)  # Monday

    def now(self) -> datetime:
        return self.current


class _Ids:
    def __init__(self) -> None:
        self.seq = 0

    def new_id(self) -> str:
        self.seq += 1
        return f"id-{self.seq}"


class _AuditSpy:
    def __init__(self) -> None:
        self.events: list[AuditEventDraft] = []

    async def record(self, event: AuditEventDraft) -> None:
        self.events.append(event)


class _StubStrategies:
    def __init__(self, *, kind: str = "template", ready: bool = True, params=None, sha="sha-1"):
        self.kind = kind
        self.ready = ready
        self.params = params or {"fast_period": 12, "slow_period": 26}
        self.sha = sha

    async def resolve_version(self, user_id, strategy_id, version_id):
        return {
            "id": version_id or "ver-1",
            "strategy_id": strategy_id,
            "kind": self.kind,
            "template_key": "ema_atr_trend" if self.kind == "template" else None,
            "definition_sha256": self.sha if self.kind == "custom_dsl" else None,
            "warmup_bars": 40,
            "params": self.params,
            "definition": {
                "indicators": [
                    {
                        "id": "htf",
                        "type": "HigherTimeframeEMA",
                        "params": {"htf": "H4", "period": 20},
                    }
                ]
            }
            if self.kind == "custom_dsl"
            else None,
        }

    async def check_promotion_readiness(self, user_id, strategy_id, version_id):
        return {
            "paper_ready": self.ready,
            "live_ready": False,
            "blocking_reasons": [] if self.ready else ["Out-of-sample validation missing"],
        }

    async def evaluate(self, user_id, strategy_id, version_id, symbol, bars, open_positions):
        if open_positions:
            p = open_positions[0]
            return [
                StrategyIntent(
                    intent_id="close-1",
                    symbol=symbol,
                    action="CLOSE_POSITION",
                    side=p.side,
                    volume_lots=p.volume_lots,
                    sl=None,
                    tp=None,
                    position_ticket=p.position_ticket,
                    reduce_only=True,
                    reason="exit",
                )
            ]
        return [
            StrategyIntent(
                intent_id="open-1",
                symbol=symbol,
                action="OPEN_MARKET",
                side="BUY",
                volume_lots=Decimal("0.10"),
                sl=Decimal("1.0950"),
                tp=Decimal("1.1100"),
                position_ticket=None,
                reduce_only=False,
                reason="entry",
            )
        ]


class _StubBacktester:
    def __init__(self, run_doc: dict | None) -> None:
        self.run_doc = run_doc

    async def get_run(self, user_id: str, run_id: str):
        if self.run_doc is None or self.run_doc.get("id") != run_id:
            return None
        return self.run_doc


class _StubFeed:
    def __init__(self, *, symbol: str = "GOLD", bar_count: int = 50, htf_bar_count: int = 50):
        self.symbol = symbol
        self.bar_count = bar_count
        self.htf_bar_count = htf_bar_count

    async def load_context(self, user_id, account_ref, symbol, timeframe):
        t0 = datetime(2026, 6, 8, 11, 55, tzinfo=UTC)
        count = self.htf_bar_count if timeframe == "H4" else self.bar_count
        bars = [
            BarData(
                time=t0 - timedelta(minutes=15 * (count - 1 - i)),
                open=Decimal("2650.00"),
                high=Decimal("2655.00"),
                low=Decimal("2648.00"),
                close=Decimal("2652.00"),
                volume=100,
            )
            for i in range(count)
        ]
        quote = QuoteData(
            symbol=symbol,
            bid=Decimal("2652.00"),
            ask=Decimal("2652.25"),
            point=Decimal("0.01"),
            volume_min=Decimal("0.01"),
            volume_step=Decimal("0.01"),
            volume_max=Decimal("100.00"),
            tick_time=t0,
            contract_size=Decimal("100"),
            tick_size=Decimal("0.01"),
            tick_value=Decimal("1.00"),
            market_open=True,
        )
        return MarketFeedContext(bars=bars, quote=quote)


class _StubBridgeBroker:
    def __init__(self, *, trade_mode: str = "demo", order_exec: bool = True, symbols=None):
        self.trade_mode = trade_mode
        self.order_exec = order_exec
        self.symbols = symbols or ["GOLD"]
        self.flattened_calls: list[dict] = []
        self.fetch_calls: list[dict] = []

    async def get_account(self, user_id, account_ref):
        return AccountInfo(
            account_ref=account_ref,
            trade_mode=self.trade_mode,
            margin_mode="hedging",
            balance=Decimal("5000.00"),
            equity=Decimal("5000.00"),
            status="connected",
            order_execution_enabled=self.order_exec,
            allow_real_execution=False,
            last_heartbeat_at=datetime(2026, 6, 8, 11, 59, 50, tzinfo=UTC),
        )

    async def arm_account(self, user_id, account_ref, armed):
        pass

    async def place_market_order(self, **kwargs):
        return BrokerPlacementResult(
            command_id=kwargs["command_id"],
            broker_command_id="b-1",
            position_ticket=901,
            deal_ticket=902,
            fill_price=Decimal("2652.25"),
            status="ACKED_DONE",
        )

    async def close_position(self, **kwargs):
        return BrokerPlacementResult(
            command_id=kwargs["command_id"],
            broker_command_id="b-2",
            position_ticket=kwargs["position_ticket"],
            deal_ticket=903,
            fill_price=Decimal("2660.00"),
            status="ACKED_DONE",
        )

    async def list_open_positions(self, user_id, account_ref):
        return []

    async def list_symbols(self, user_id, account_ref):
        now = datetime(2026, 6, 8, 11, 59, 55, tzinfo=UTC)
        return [
            QuoteData(
                symbol=s,
                bid=Decimal("2652.00"),
                ask=Decimal("2652.25"),
                point=Decimal("0.01"),
                volume_min=Decimal("0.01"),
                volume_step=Decimal("0.01"),
                volume_max=Decimal("100.00"),
                tick_time=now,
                contract_size=Decimal("100"),
                tick_size=Decimal("0.01"),
                tick_value=Decimal("1.00"),
            )
            for s in self.symbols
        ]

    async def fetch_candles(self, **kwargs):
        self.fetch_calls.append(kwargs)
        return BrokerPlacementResult(
            command_id=kwargs["command_id"],
            broker_command_id=f"fetch-{len(self.fetch_calls)}",
            position_ticket=None,
            deal_ticket=None,
            fill_price=None,
            status="PENDING",
        )

    async def flatten_all(self, **kwargs):
        self.flattened_calls.append(kwargs)
        return BrokerPlacementResult(
            command_id=kwargs["command_id"],
            broker_command_id="flat-1",
            position_ticket=None,
            deal_ticket=None,
            fill_price=None,
            status="PENDING",
        )


def _completed_run(*, params=None, kind="custom_dsl", sha="sha-1"):
    return {
        "id": "run-1",
        "strategy_id": "strat-1",
        "strategy_version_id": "ver-1",
        "template_key": None if kind == "custom_dsl" else "ema_atr_trend",
        "strategy_kind": kind,
        "definition_sha256": sha if kind == "custom_dsl" else None,
        "symbol": "XAUUSD",
        "timeframe": "H1",
        "status": "completed",
        "params": params or {"fast_period": 12, "slow_period": 26},
        "spread_points": 20,
        "slippage_points": 2,
        "risk_config": {
            "sl_mode": "atr_multiple",
            "sl_atr_mult": 1.5,
            "tp_mode": "rr_multiple",
            "target_rr": 2.0,
            "sizing_mode": "risk_pct_equity",
            "risk_pct": 1.0,
            "be_trigger_r": 1.5,
            "be_offset_pips": 1.0,
            "trail_mode": "atr",
            "trail_atr_mult": 1.5,
        },
        "execution_guards": {
            "session_start_utc": 7,
            "session_end_utc": 20,
            "max_spread_pips": 50.0,
            "max_spread_to_sl_ratio": 0.15,
        },
        "metrics": {
            "total_trades": 25,
            "win_rate_pct": 52.0,
            "avg_r": 0.4,
            "expectancy_r": 0.4,
            "profit_factor": 1.65,
            "cagr_pct": 18.0,
            "max_drawdown_pct": 7.5,
        },
    }


async def test_from_backtest_inherits_config_and_rejects_unsaved_params_override():
    store = InMemoryExecutionStore()
    clock, ids = _Clock(), _Ids()

    # Numeric equality (12 == 12.0) passes; drifted params (fast_period=14 != 12) triggers 409
    strategies = _StubStrategies(kind="custom_dsl", params={"fast_period": 12, "slow_period": 26})
    uc_ok = CreateDeploymentFromBacktest(
        store,
        _StubBacktester(_completed_run(params={"fast_period": 12.0, "slow_period": 26})),
        strategies,
        clock,
        ids,
    )
    dep = await uc_ok.execute(
        user_id="u1",
        run_id="run-1",
        account_ref="123@Demo",
        broker_symbol="GOLD",
    )
    assert dep.mode == DeploymentMode.BROKER_DEMO
    assert dep.canonical_symbol == "XAUUSD"
    assert dep.broker_symbol == "GOLD"
    assert dep.min_paper_trades == 20
    assert 200000 <= dep.magic_number <= 999999
    assert dep.magic_number == compute_magic_number(dep.id)
    assert dep.required_warmup_bars == 40
    assert dep.required_htf_timeframes == ("H4",)
    assert dep.risk_config is not None
    assert dep.risk_config.sizing_mode == "risk_pct_equity"

    uc_drift = CreateDeploymentFromBacktest(
        store,
        _StubBacktester(_completed_run(params={"fast_period": 14, "slow_period": 26})),
        strategies,
        clock,
        ids,
    )
    with pytest.raises(VersionSaveRequired):
        await uc_drift.execute(user_id="u1", run_id="run-1", account_ref="123@Demo")


async def test_preflight_sync_candles_start_broker_demo_flatten_and_parity():
    store = InMemoryExecutionStore()
    clock, ids = _Clock(), _Ids()
    audit = _AuditSpy()
    strategies = _StubStrategies(kind="template", ready=True)
    backtester = _StubBacktester(_completed_run(kind="template"))

    dep = await CreateDeploymentFromBacktest(store, backtester, strategies, clock, ids).execute(
        user_id="u1",
        run_id="run-1",
        account_ref="123@Demo",
        broker_symbol="GOLD",
    )

    # Real account rejected + demo_mode_violation audited
    real_broker = _StubBridgeBroker(trade_mode="real")
    start_real = StartBrokerDemo(
        store, real_broker, _StubFeed(), strategies, clock, ids, audit=audit
    )
    with pytest.raises(AccountModeMismatch):
        await start_real.execute(
            user_id="u1",
            deployment_id=dep.id,
            max_daily_loss_usd=Decimal("200"),
            max_position_lots=Decimal("0.50"),
            max_open_positions=2,
            max_consecutive_losses=3,
        )
    assert any(e.action == "execution.demo_mode_violation" for e in audit.events)

    # Unready template blocked by unified readiness gate
    unready_strat = _StubStrategies(kind="template", ready=False)
    demo_broker = _StubBridgeBroker(trade_mode="demo")
    pf_unready = await GetDeploymentPreflight(
        store, demo_broker, _StubFeed(), unready_strat, clock
    ).execute("u1", dep.id)
    assert pf_unready.ready is False
    assert pf_unready.checks["promotion_readiness_passed"].passed is False

    start_unready = StartBrokerDemo(
        store, demo_broker, _StubFeed(), unready_strat, clock, ids, audit=audit
    )
    with pytest.raises(PreflightFailed):
        await start_unready.execute(
            user_id="u1",
            deployment_id=dep.id,
            max_daily_loss_usd=Decimal("200"),
            max_position_lots=Decimal("0.50"),
            max_open_positions=2,
            max_consecutive_losses=3,
        )

    # Sync candles queues FETCH_CANDLES for broker_symbol + HTF
    dep_htf = await CreateDeploymentFromBacktest(
        store,
        _StubBacktester(_completed_run(kind="custom_dsl")),
        _StubStrategies(kind="custom_dsl", ready=True),
        clock,
        ids,
    ).execute(user_id="u1", run_id="run-1", account_ref="123@Demo", broker_symbol="GOLD")
    jobs = await SyncPreflightWarmupCandles(store, demo_broker, clock, ids).execute(
        "u1", dep_htf.id
    )
    assert len(jobs) == 2  # H1 + H4
    assert {j["timeframe"] for j in jobs} == {"H1", "H4"}

    # Ready -> StartBrokerDemo succeeds and audits execution.demo_started
    started = await StartBrokerDemo(
        store,
        demo_broker,
        _StubFeed(),
        _StubStrategies(kind="custom_dsl", ready=True),
        clock,
        ids,
        audit=audit,
    ).execute(
        user_id="u1",
        deployment_id=dep_htf.id,
        max_daily_loss_usd=Decimal("200"),
        max_position_lots=Decimal("0.50"),
        max_open_positions=2,
        max_consecutive_losses=3,
        allow_min_lot_floor_override=True,
    )
    assert started.status == DeploymentStatus.DEMO_RUNNING
    assert started.allow_min_lot_floor_override is True
    assert any(e.action == "execution.demo_started" for e in audit.events)

    # Flatten queues magic-scoped FLATTEN_ALL and pauses deployment
    flat_res = await FlattenDeployment(store, demo_broker, clock, ids, audit=audit).execute(
        "u1", dep_htf.id
    )
    assert flat_res["deployment"].status == DeploymentStatus.PAUSED
    assert demo_broker.flattened_calls[0]["magic"] == dep_htf.magic_number
    assert demo_broker.flattened_calls[0]["symbol"] == "GOLD"
    assert any(e.action == "execution.demo_flattened" for e in audit.events)

    # Parity report computes baseline vs empty actual
    parity = await GetDeploymentParity(store, backtester).execute("u1", dep_htf.id)
    assert parity.baseline_backtest_run_id == "run-1"
    assert parity.baseline is not None
    assert parity.sufficient_sample is False


async def test_sim_paper_never_increments_live_paper_trades_count_and_strict_magic_reconcile():
    store = InMemoryExecutionStore()
    clock, ids = _Clock(), _Ids()
    strategies = _StubStrategies(kind="template", ready=True)
    paper_broker = PaperBrokerGateway()

    dep = await CreateDeployment(store, strategies, clock, ids).execute(
        user_id="u1",
        name="Sim Bot",
        strategy_id="s1",
        strategy_version_id=None,
        symbol="EURUSD",
        timeframe="M15",
        account_ref="123@Demo",
        mode_target="sim_paper",
    )
    dep = await StartPaper(store, clock, ids, strategies=strategies).execute("u1", dep.id)
    step = StepDeployment(store, strategies, _StubFeed(symbol="EURUSD"), paper_broker, clock, ids)
    res1 = await step.execute("u1", dep.id)
    assert res1.deployment.paper_trades_count == 0
    assert res1.deployment.sim_paper_trades_count == 1

    # D3 strict_magic: sibling bot with TB: comment does NOT trigger BookMismatch
    sibling = BrokerPositionView(
        ticket=999,
        symbol="GOLD",
        side="BUY",
        volume_lots=Decimal("0.10"),
        open_price=Decimal("2650"),
        sl=None,
        tp=None,
        magic=200999,
        comment="TB:sibling",
    )
    assert reconcile_positions([], [sibling], tracked_magic=200123, strict_magic=True) == []
    # Same magic unexpected position DOES trigger BookMismatch
    rogue = BrokerPositionView(
        ticket=998,
        symbol="GOLD",
        side="BUY",
        volume_lots=Decimal("0.10"),
        open_price=Decimal("2650"),
        sl=None,
        tp=None,
        magic=200123,
        comment="TB:rogue",
    )
    assert len(reconcile_positions([], [rogue], tracked_magic=200123, strict_magic=True)) == 1
