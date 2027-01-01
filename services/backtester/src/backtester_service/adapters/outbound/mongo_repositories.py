"""MongoDB repositories for backtest runs, trades, benchmarks, and OHLCV candles."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from decimal import Decimal
from typing import Any

from bson.decimal128 import Decimal128
from motor.motor_asyncio import AsyncIOMotorDatabase
from pymongo import ASCENDING, DESCENDING, IndexModel, ReturnDocument, UpdateOne

from backtester_service.domain.models import (
    AssetClass,
    BacktestBatch,
    BacktestBatchAggregate,
    BacktestRun,
    Bar,
    BatchStatus,
    BatchSymbolItem,
    BenchmarkConfig,
    BenchmarkCurvePoint,
    BenchmarkSuite,
    BootstrapCI,
    BuyAndHoldBenchmark,
    CostSensitivityPoint,
    CostSensitivityReport,
    DataIntegrityReport,
    EquityPoint,
    ExecutionGuards,
    NormalizedEquitySeries,
    PeriodMetrics,
    PeriodStabilityReport,
    RandomMonteCarloBenchmark,
    RepresentativePicks,
    RiskConfig,
    RiskMetrics,
    RunAnalysisBundle,
    RunStatus,
    SimulatedTrade,
    SymbolSpecOverride,
    ValidationConfig,
)
from trading_shared.mongo import ensure_indexes


def _d128(val: Decimal | None) -> Decimal128 | None:
    return None if val is None else Decimal128(val)


def _dec(val: Decimal128 | Decimal | int | float | None) -> Decimal | None:
    if val is None:
        return None
    if isinstance(val, Decimal128):
        return val.to_decimal()
    if isinstance(val, Decimal):
        return val
    return Decimal(str(val))


def _utc(dt: datetime | None) -> datetime | None:
    if dt is None:
        return None
    if dt.tzinfo is None:
        return dt.replace(tzinfo=UTC)
    return dt.astimezone(UTC)


def _metrics_to_doc(m: RiskMetrics | None) -> dict[str, Any] | None:
    if m is None:
        return None
    return {
        "total_trades": m.total_trades,
        "winning_trades": m.winning_trades,
        "losing_trades": m.losing_trades,
        "win_rate_pct": Decimal128(m.win_rate_pct),
        "net_profit": Decimal128(m.net_profit),
        "gross_profit": Decimal128(m.gross_profit),
        "gross_loss": Decimal128(m.gross_loss),
        "profit_factor": _d128(m.profit_factor),
        "expectancy": Decimal128(m.expectancy),
        "max_drawdown_usd": Decimal128(m.max_drawdown_usd),
        "max_drawdown_pct": Decimal128(m.max_drawdown_pct),
        "sharpe_ratio": Decimal128(m.sharpe_ratio),
        "sortino_ratio": Decimal128(m.sortino_ratio),
        "calmar_ratio": Decimal128(m.calmar_ratio),
        "cagr_pct": Decimal128(m.cagr_pct),
        "ulcer_index": Decimal128(m.ulcer_index),
        "var_95_pct": Decimal128(m.var_95_pct),
        "cvar_95_pct": Decimal128(m.cvar_95_pct),
        "avg_r": _d128(m.avg_r),
        "expectancy_r": _d128(m.expectancy_r),
        "sqn": _d128(m.sqn),
        "payoff_ratio": _d128(m.payoff_ratio),
        "total_swap_usd": Decimal128(m.total_swap_usd),
        "skipped_risk_too_small_count": m.skipped_risk_too_small_count,
        "spread_blocked_count": m.spread_blocked_count,
        "exposure_pct": Decimal128(m.exposure_pct),
        "turnover_per_30d": Decimal128(m.turnover_per_30d),
    }


def _metrics_from_doc(m: dict[str, Any] | None) -> RiskMetrics | None:
    if m is None:
        return None
    return RiskMetrics(
        total_trades=m["total_trades"],
        winning_trades=m["winning_trades"],
        losing_trades=m["losing_trades"],
        win_rate_pct=m["win_rate_pct"].to_decimal(),
        net_profit=m["net_profit"].to_decimal(),
        gross_profit=m["gross_profit"].to_decimal(),
        gross_loss=m["gross_loss"].to_decimal(),
        profit_factor=_dec(m.get("profit_factor")),
        expectancy=m["expectancy"].to_decimal(),
        max_drawdown_usd=m["max_drawdown_usd"].to_decimal(),
        max_drawdown_pct=m["max_drawdown_pct"].to_decimal(),
        sharpe_ratio=m["sharpe_ratio"].to_decimal(),
        sortino_ratio=m["sortino_ratio"].to_decimal(),
        calmar_ratio=m["calmar_ratio"].to_decimal(),
        cagr_pct=m["cagr_pct"].to_decimal(),
        ulcer_index=m["ulcer_index"].to_decimal(),
        var_95_pct=m["var_95_pct"].to_decimal(),
        cvar_95_pct=m["cvar_95_pct"].to_decimal(),
        avg_r=_dec(m.get("avg_r")),
        expectancy_r=_dec(m.get("expectancy_r")),
        sqn=_dec(m.get("sqn")),
        payoff_ratio=_dec(m.get("payoff_ratio")),
        total_swap_usd=_dec(m.get("total_swap_usd")) or Decimal("0.00"),
        skipped_risk_too_small_count=int(m.get("skipped_risk_too_small_count", 0)),
        spread_blocked_count=int(m.get("spread_blocked_count", 0)),
        exposure_pct=_dec(m.get("exposure_pct")) or Decimal("0.00"),
        turnover_per_30d=_dec(m.get("turnover_per_30d")) or Decimal("0.00"),
    )


def _trade_to_doc(t: SimulatedTrade) -> dict[str, Any]:
    return {
        "trade_number": t.trade_number,
        "symbol": t.symbol,
        "side": t.side,
        "volume_lots": Decimal128(t.volume_lots),
        "entry_time": t.entry_time,
        "entry_price": Decimal128(t.entry_price),
        "exit_time": t.exit_time,
        "exit_price": Decimal128(t.exit_price),
        "sl": _d128(t.sl),
        "tp": _d128(t.tp),
        "exit_reason": t.exit_reason,
        "gross_pnl": Decimal128(t.gross_pnl),
        "commission": Decimal128(t.commission),
        "net_pnl": Decimal128(t.net_pnl),
        "net_pnl_usd": Decimal128(t.net_pnl),
        "intra_bar_ambiguous": t.intra_bar_ambiguous,
        "initial_sl": _d128(t.initial_sl),
        "final_sl": _d128(t.final_sl),
        "initial_risk_usd": _d128(t.initial_risk_usd),
        "r_multiple": _d128(t.r_multiple),
        "swap_usd": Decimal128(t.swap_usd),
        "be_triggered_at": t.be_triggered_at,
    }


def _trade_from_doc(t: dict[str, Any]) -> SimulatedTrade:
    return SimulatedTrade(
        trade_number=t["trade_number"],
        symbol=t["symbol"],
        side=t["side"],
        volume_lots=t["volume_lots"].to_decimal(),
        entry_time=_utc(t["entry_time"]),  # type: ignore[arg-type]
        entry_price=t["entry_price"].to_decimal(),
        exit_time=_utc(t["exit_time"]),  # type: ignore[arg-type]
        exit_price=t["exit_price"].to_decimal(),
        sl=_dec(t.get("sl")),
        tp=_dec(t.get("tp")),
        exit_reason=t["exit_reason"],
        gross_pnl=t["gross_pnl"].to_decimal(),
        commission=t["commission"].to_decimal(),
        net_pnl=t["net_pnl"].to_decimal(),
        intra_bar_ambiguous=t.get("intra_bar_ambiguous", False),
        initial_sl=_dec(t.get("initial_sl")),
        final_sl=_dec(t.get("final_sl")),
        initial_risk_usd=_dec(t.get("initial_risk_usd")),
        r_multiple=_dec(t.get("r_multiple")),
        swap_usd=_dec(t.get("swap_usd")) or Decimal("0.00"),
        be_triggered_at=_utc(t.get("be_triggered_at")),
    )


def _integrity_to_doc(d: DataIntegrityReport | None) -> dict[str, Any] | None:
    if d is None:
        return None
    return {
        "bars_count": d.bars_count,
        "start_utc": d.start_utc,
        "end_utc": d.end_utc,
        "is_strictly_monotonic": d.is_strictly_monotonic,
        "duplicate_timestamps_count": d.duplicate_timestamps_count,
        "missing_calendar_bars_count": d.missing_calendar_bars_count,
        "ohlc_invariant_valid": d.ohlc_invariant_valid,
        "non_positive_price_or_volume_count": d.non_positive_price_or_volume_count,
        "missing_fill_policy": d.missing_fill_policy,
        "passed": d.passed,
    }


def _integrity_from_doc(d: dict[str, Any] | None) -> DataIntegrityReport | None:
    if d is None:
        return None
    return DataIntegrityReport(
        bars_count=int(d["bars_count"]),
        start_utc=_utc(d.get("start_utc")),
        end_utc=_utc(d.get("end_utc")),
        is_strictly_monotonic=bool(d["is_strictly_monotonic"]),
        duplicate_timestamps_count=int(d["duplicate_timestamps_count"]),
        missing_calendar_bars_count=int(d["missing_calendar_bars_count"]),
        ohlc_invariant_valid=bool(d["ohlc_invariant_valid"]),
        non_positive_price_or_volume_count=int(d["non_positive_price_or_volume_count"]),
        missing_fill_policy=d.get("missing_fill_policy", "none"),
        passed=bool(d["passed"]),
    )


def _risk_config_to_doc(rc: RiskConfig | None) -> dict[str, Any] | None:
    if rc is None:
        return None
    return {
        "sl_mode": rc.sl_mode,
        "sl_atr_mult": _d128(rc.sl_atr_mult),
        "sl_pips": _d128(rc.sl_pips),
        "tp_mode": rc.tp_mode,
        "target_rr": _d128(rc.target_rr),
        "tp_atr_mult": _d128(rc.tp_atr_mult),
        "tp_pips": _d128(rc.tp_pips),
        "sizing_mode": rc.sizing_mode,
        "fixed_lots": _d128(rc.fixed_lots),
        "risk_pct": _d128(rc.risk_pct),
        "risk_usd": _d128(rc.risk_usd),
        "be_trigger_r": _d128(rc.be_trigger_r),
        "be_offset_pips": Decimal128(rc.be_offset_pips),
        "trail_mode": rc.trail_mode,
        "trail_atr_mult": _d128(rc.trail_atr_mult),
        "trail_r_mult": _d128(rc.trail_r_mult),
    }


def _risk_config_from_doc(d: dict[str, Any] | None) -> RiskConfig | None:
    if d is None:
        return None
    return RiskConfig(
        sl_mode=d.get("sl_mode", "atr_multiple"),
        sl_atr_mult=_dec(d.get("sl_atr_mult")),
        sl_pips=_dec(d.get("sl_pips")),
        tp_mode=d.get("tp_mode", "rr_multiple"),
        target_rr=_dec(d.get("target_rr")),
        tp_atr_mult=_dec(d.get("tp_atr_mult")),
        tp_pips=_dec(d.get("tp_pips")),
        sizing_mode=d.get("sizing_mode", "fixed_lots"),
        fixed_lots=_dec(d.get("fixed_lots")),
        risk_pct=_dec(d.get("risk_pct")),
        risk_usd=_dec(d.get("risk_usd")),
        be_trigger_r=_dec(d.get("be_trigger_r")),
        be_offset_pips=_dec(d.get("be_offset_pips")) or Decimal("0"),
        trail_mode=d.get("trail_mode", "none"),
        trail_atr_mult=_dec(d.get("trail_atr_mult")),
        trail_r_mult=_dec(d.get("trail_r_mult")),
    )


def _guards_to_doc(g: ExecutionGuards | None) -> dict[str, Any] | None:
    if g is None:
        return None
    return {
        "session_start_utc": g.session_start_utc,
        "session_end_utc": g.session_end_utc,
        "max_spread_pips": _d128(g.max_spread_pips),
        "max_spread_to_sl_ratio": Decimal128(g.max_spread_to_sl_ratio),
    }


def _guards_from_doc(d: dict[str, Any] | None) -> ExecutionGuards | None:
    if d is None:
        return None
    return ExecutionGuards(
        session_start_utc=d.get("session_start_utc"),
        session_end_utc=d.get("session_end_utc"),
        max_spread_pips=_dec(d.get("max_spread_pips")),
        max_spread_to_sl_ratio=_dec(d.get("max_spread_to_sl_ratio")) or Decimal("0.15"),
    )


def _val_config_to_doc(vc: ValidationConfig | None) -> dict[str, Any] | None:
    if vc is None:
        return None
    return {
        "validation_mode": vc.validation_mode,
        "oos_ratio": Decimal128(vc.oos_ratio),
        "val_ratio": Decimal128(vc.val_ratio),
        "walk_forward_folds": vc.walk_forward_folds,
        "embargo_bars": vc.embargo_bars,
        "missing_fill_policy": vc.missing_fill_policy,
        "benchmark_config": {
            "include_buy_and_hold": vc.benchmark_config.include_buy_and_hold,
            "random_trials": vc.benchmark_config.random_trials,
            "random_seed_base": vc.benchmark_config.random_seed_base,
        },
        "cost_sweep_multipliers": [Decimal128(m) for m in vc.cost_sweep_multipliers],
        "bootstrap_blocks": vc.bootstrap_blocks,
        "effective_trials_count": vc.effective_trials_count,
    }


def _val_config_from_doc(d: dict[str, Any] | None) -> ValidationConfig | None:
    if d is None:
        return None
    bc = d.get("benchmark_config") or {}
    return ValidationConfig(
        validation_mode=d.get("validation_mode", "single"),
        oos_ratio=_dec(d.get("oos_ratio")) or Decimal("0.30"),
        val_ratio=_dec(d.get("val_ratio")) or Decimal("0.15"),
        walk_forward_folds=int(d.get("walk_forward_folds", 4)),
        embargo_bars=int(d.get("embargo_bars", 24)),
        missing_fill_policy=d.get("missing_fill_policy", "none"),
        benchmark_config=BenchmarkConfig(
            include_buy_and_hold=bool(bc.get("include_buy_and_hold", True)),
            random_trials=int(bc.get("random_trials", 200)),
            random_seed_base=int(bc.get("random_seed_base", 1000)),
        ),
        cost_sweep_multipliers=tuple(
            _dec(m) or Decimal("0") for m in d.get("cost_sweep_multipliers", [])
        )
        or (Decimal("0"), Decimal("1.0"), Decimal("1.5"), Decimal("2.0"), Decimal("3.0")),
        bootstrap_blocks=d.get("bootstrap_blocks"),
        effective_trials_count=d.get("effective_trials_count"),
    )


def _spec_override_to_doc(ov: SymbolSpecOverride | None) -> dict[str, Any] | None:
    if ov is None:
        return None
    return {
        "pip_size": _d128(ov.pip_size),
        "tick_size": _d128(ov.tick_size),
        "lot_step": _d128(ov.lot_step),
        "min_lot": _d128(ov.min_lot),
        "max_lot": _d128(ov.max_lot),
        "contract_size": _d128(ov.contract_size),
        "swap_long_per_lot_night": _d128(ov.swap_long_per_lot_night),
        "swap_short_per_lot_night": _d128(ov.swap_short_per_lot_night),
        "triple_swap_weekday": ov.triple_swap_weekday,
        "rollover_hour_utc": ov.rollover_hour_utc,
    }


def _spec_override_from_doc(d: dict[str, Any] | None) -> SymbolSpecOverride | None:
    if d is None:
        return None
    return SymbolSpecOverride(
        pip_size=_dec(d.get("pip_size")),
        tick_size=_dec(d.get("tick_size")),
        lot_step=_dec(d.get("lot_step")),
        min_lot=_dec(d.get("min_lot")),
        max_lot=_dec(d.get("max_lot")),
        contract_size=_dec(d.get("contract_size")),
        swap_long_per_lot_night=_dec(d.get("swap_long_per_lot_night")),
        swap_short_per_lot_night=_dec(d.get("swap_short_per_lot_night")),
        triple_swap_weekday=int(d.get("triple_swap_weekday", 2)),
        rollover_hour_utc=int(d.get("rollover_hour_utc", 21)),
    )


class MongoBacktestRepository:
    def __init__(self, db: AsyncIOMotorDatabase) -> None:
        self._db = db
        self._col = db["backtest_runs"]

    @property
    def db(self) -> AsyncIOMotorDatabase:
        return self._db

    async def create_indexes(self) -> None:
        await ensure_indexes(
            self._col,
            [
                IndexModel(
                    [("user_id", ASCENDING), ("created_at", DESCENDING)],
                    name="user_created_idx",
                ),
                IndexModel(
                    [
                        ("user_id", ASCENDING),
                        ("strategy_id", ASCENDING),
                        ("created_at", DESCENDING),
                    ],
                    name="user_strategy_created_idx",
                ),
                IndexModel(
                    [
                        ("user_id", ASCENDING),
                        ("is_favorite", ASCENDING),
                        ("created_at", DESCENDING),
                    ],
                    name="user_favorite_created_idx",
                ),
                IndexModel(
                    [("user_id", ASCENDING), ("batch_id", ASCENDING)],
                    name="user_batch_idx",
                    sparse=True,
                ),
            ],
        )

    async def create_run(self, run: BacktestRun) -> None:
        await self._col.insert_one(self._to_doc(run))

    async def get_run(self, user_id: str, run_id: str) -> BacktestRun | None:
        doc = await self._col.find_one({"_id": run_id, "user_id": user_id})
        return None if doc is None else self._to_domain(doc)

    async def list_runs(self, user_id: str, *, favorites_only: bool = False) -> list[BacktestRun]:
        query: dict[str, Any] = {"user_id": user_id}
        if favorites_only:
            query["is_favorite"] = True
        cursor = self._col.find(query).sort("created_at", DESCENDING)
        return [self._to_domain(doc) async for doc in cursor]

    async def set_favorite(
        self, user_id: str, run_id: str, is_favorite: bool
    ) -> BacktestRun | None:
        doc = await self._col.find_one_and_update(
            {"_id": run_id, "user_id": user_id},
            {"$set": {"is_favorite": is_favorite, "updated_at": datetime.now(UTC)}},
            return_document=ReturnDocument.AFTER,
        )
        return None if doc is None else self._to_domain(doc)

    async def acquire_lease(
        self,
        user_id: str,
        run_id: str,
        owner: str,
        now: datetime,
        lease_seconds: int = 120,
    ) -> BacktestRun | None:
        doc = await self._col.find_one_and_update(
            {
                "_id": run_id,
                "user_id": user_id,
                "$or": [
                    {"status": RunStatus.PENDING.value},
                    {
                        "status": RunStatus.RUNNING.value,
                        "$or": [
                            {"lease_expires_at": None},
                            {"lease_expires_at": {"$lte": now}},
                        ],
                    },
                ],
            },
            {
                "$set": {
                    "status": RunStatus.RUNNING.value,
                    "progress_pct": 10,
                    "lease_owner": owner,
                    "lease_expires_at": now + timedelta(seconds=lease_seconds),
                    "started_at": now,
                    "updated_at": now,
                }
            },
            return_document=ReturnDocument.AFTER,
        )
        return None if doc is None else self._to_domain(doc)

    async def update_progress(
        self, user_id: str, run_id: str, owner: str, progress_pct: int, now: datetime
    ) -> None:
        await self._col.update_one(
            {"_id": run_id, "user_id": user_id, "lease_owner": owner},
            {"$set": {"progress_pct": progress_pct, "updated_at": now}},
        )

    async def save_result(self, user_id: str, run: BacktestRun) -> None:
        doc = self._to_doc(run)
        doc.pop("_id", None)
        await self._col.update_one({"_id": run.id, "user_id": user_id}, {"$set": doc})

    async def mark_failed(
        self, user_id: str, run_id: str, error_message: str, now: datetime
    ) -> BacktestRun | None:
        doc = await self._col.find_one_and_update(
            {"_id": run_id, "user_id": user_id},
            {
                "$set": {
                    "status": RunStatus.FAILED.value,
                    "error_message": error_message,
                    "lease_owner": None,
                    "lease_expires_at": None,
                    "updated_at": now,
                }
            },
            return_document=ReturnDocument.AFTER,
        )
        return None if doc is None else self._to_domain(doc)

    @staticmethod
    def _to_doc(run: BacktestRun) -> dict[str, Any]:
        picks_doc = (
            {
                "winning_tp": run.representative_picks.winning_tp,
                "losing_sl": run.representative_picks.losing_sl,
                "signal_close": run.representative_picks.signal_close,
            }
            if run.representative_picks is not None
            else None
        )
        return {
            "_id": run.id,
            "user_id": run.user_id,
            "strategy_id": run.strategy_id,
            "strategy_version_id": run.strategy_version_id,
            "template_key": run.template_key,
            "strategy_kind": run.strategy_kind,
            "definition_sha256": run.definition_sha256,
            "params": run.params,
            "symbol": run.symbol,
            "timeframe": run.timeframe,
            "initial_balance": Decimal128(run.initial_balance),
            "spread_points": run.spread_points,
            "commission_per_lot": Decimal128(run.commission_per_lot),
            "slippage_points": run.slippage_points,
            "status": run.status.value,
            "progress_pct": run.progress_pct,
            "ambiguous_bars_count": run.ambiguous_bars_count,
            "reconciliation_ok": run.reconciliation_ok,
            "reconciliation_delta": _d128(run.reconciliation_delta),
            "error_message": run.error_message,
            "metrics": _metrics_to_doc(run.metrics),
            "equity_curve": [
                {
                    "time": pt.time,
                    "balance": Decimal128(pt.balance),
                    "equity": Decimal128(pt.equity),
                    "drawdown_pct": Decimal128(pt.drawdown_pct),
                }
                for pt in run.equity_curve
            ],
            # Trades live in dedicated backtest_trades collection to keep run docs < 16 MB
            "trades": [],
            "lease_owner": run.lease_owner,
            "lease_expires_at": run.lease_expires_at,
            "created_at": run.created_at,
            "started_at": run.started_at,
            "completed_at": run.completed_at,
            "updated_at": run.updated_at,
            "start_date": run.start_date,
            "end_date": run.end_date,
            "risk_config": _risk_config_to_doc(run.risk_config),
            "execution_guards": _guards_to_doc(run.execution_guards),
            "validation_config": _val_config_to_doc(run.validation_config),
            "symbol_spec": _spec_override_to_doc(run.symbol_spec),
            "validation_mode": run.validation_mode,
            "warnings": list(run.warnings),
            "data_integrity_passed": run.data_integrity_passed,
            "data_integrity": _integrity_to_doc(run.data_integrity),
            "representative_picks": picks_doc,
            "is_metrics": _metrics_to_doc(run.is_metrics),
            "oos_metrics": _metrics_to_doc(run.oos_metrics),
            "is_favorite": run.is_favorite,
            "batch_id": run.batch_id,
        }

    @staticmethod
    def _to_domain(doc: dict[str, Any]) -> BacktestRun:
        picks_raw = doc.get("representative_picks")
        picks = (
            RepresentativePicks(
                winning_tp=picks_raw.get("winning_tp"),
                losing_sl=picks_raw.get("losing_sl"),
                signal_close=picks_raw.get("signal_close"),
            )
            if picks_raw is not None
            else None
        )
        return BacktestRun(
            id=doc["_id"],
            user_id=doc["user_id"],
            strategy_id=doc["strategy_id"],
            strategy_version_id=doc["strategy_version_id"],
            template_key=doc.get("template_key"),
            strategy_kind=doc.get("strategy_kind", "template"),
            definition_sha256=doc.get("definition_sha256"),
            params=dict(doc.get("params", {})),
            symbol=doc["symbol"],
            timeframe=doc["timeframe"],
            initial_balance=doc["initial_balance"].to_decimal(),
            spread_points=doc["spread_points"],
            commission_per_lot=doc["commission_per_lot"].to_decimal(),
            slippage_points=doc["slippage_points"],
            status=RunStatus(doc["status"]),
            progress_pct=doc["progress_pct"],
            created_at=_utc(doc["created_at"]),  # type: ignore[arg-type]
            updated_at=_utc(doc["updated_at"]),  # type: ignore[arg-type]
            ambiguous_bars_count=doc.get("ambiguous_bars_count", 0),
            reconciliation_ok=doc.get("reconciliation_ok"),
            reconciliation_delta=_dec(doc.get("reconciliation_delta")),
            error_message=doc.get("error_message"),
            metrics=_metrics_from_doc(doc.get("metrics")),
            equity_curve=[
                EquityPoint(
                    time=_utc(pt["time"]),  # type: ignore[arg-type]
                    balance=pt["balance"].to_decimal(),
                    equity=pt["equity"].to_decimal(),
                    drawdown_pct=pt["drawdown_pct"].to_decimal(),
                )
                for pt in doc.get("equity_curve", [])
            ],
            trades=[_trade_from_doc(t) for t in doc.get("trades", [])],
            lease_owner=doc.get("lease_owner"),
            lease_expires_at=_utc(doc.get("lease_expires_at")),
            started_at=_utc(doc.get("started_at")),
            completed_at=_utc(doc.get("completed_at")),
            start_date=_utc(doc.get("start_date")),
            end_date=_utc(doc.get("end_date")),
            risk_config=_risk_config_from_doc(doc.get("risk_config")),
            execution_guards=_guards_from_doc(doc.get("execution_guards")),
            validation_config=_val_config_from_doc(doc.get("validation_config")),
            symbol_spec=_spec_override_from_doc(doc.get("symbol_spec")),
            validation_mode=doc.get("validation_mode", "single"),
            warnings=list(doc.get("warnings", [])),
            data_integrity_passed=doc.get("data_integrity_passed"),
            data_integrity=_integrity_from_doc(doc.get("data_integrity")),
            representative_picks=picks,
            is_metrics=_metrics_from_doc(doc.get("is_metrics")),
            oos_metrics=_metrics_from_doc(doc.get("oos_metrics")),
            is_favorite=bool(doc.get("is_favorite", False)),
            batch_id=doc.get("batch_id"),
        )


class MongoBacktestTradeRepository:
    def __init__(self, db: AsyncIOMotorDatabase) -> None:
        self._col = db["backtest_trades"]

    async def create_indexes(self) -> None:
        await ensure_indexes(
            self._col,
            [
                IndexModel(
                    [("user_id", ASCENDING), ("run_id", ASCENDING), ("trade_number", ASCENDING)],
                    unique=True,
                    name="user_run_trade_unique",
                ),
                IndexModel(
                    [
                        ("user_id", ASCENDING),
                        ("run_id", ASCENDING),
                        ("exit_reason", ASCENDING),
                        ("net_pnl_usd", ASCENDING),
                    ],
                    name="user_run_exit_pnl_idx",
                ),
            ],
        )

    async def replace_run_trades(
        self, user_id: str, run_id: str, trades: list[SimulatedTrade]
    ) -> None:
        await self._col.delete_many({"user_id": user_id, "run_id": run_id})
        if not trades:
            return
        ops = [
            UpdateOne(
                {"user_id": user_id, "run_id": run_id, "trade_number": t.trade_number},
                {"$set": {"user_id": user_id, "run_id": run_id, **_trade_to_doc(t)}},
                upsert=True,
            )
            for t in trades
        ]
        await self._col.bulk_write(ops, ordered=True)

    async def list_run_trades(self, user_id: str, run_id: str) -> list[SimulatedTrade]:
        cursor = self._col.find({"user_id": user_id, "run_id": run_id}).sort(
            "trade_number", ASCENDING
        )
        return [_trade_from_doc(doc) async for doc in cursor]

    async def list_run_trades_page(
        self, user_id: str, run_id: str, *, page: int, page_size: int
    ) -> tuple[list[SimulatedTrade], int]:
        query = {"user_id": user_id, "run_id": run_id}
        total = await self._col.count_documents(query)
        if total == 0:
            return [], 0
        cursor = (
            self._col.find(query)
            .sort("trade_number", ASCENDING)
            .skip((page - 1) * page_size)
            .limit(page_size)
        )
        return [_trade_from_doc(doc) async for doc in cursor], total

    async def get_trade(
        self, user_id: str, run_id: str, trade_number: int
    ) -> SimulatedTrade | None:
        doc = await self._col.find_one(
            {"user_id": user_id, "run_id": run_id, "trade_number": trade_number}
        )
        return None if doc is None else _trade_from_doc(doc)


class MongoBacktestBenchmarkRepository:
    def __init__(self, db: AsyncIOMotorDatabase) -> None:
        self._col = db["backtest_benchmarks"]

    async def create_indexes(self) -> None:
        await ensure_indexes(
            self._col,
            [
                IndexModel(
                    [("user_id", ASCENDING), ("run_id", ASCENDING)],
                    unique=True,
                    name="user_run_benchmark_unique",
                ),
            ],
        )

    async def save_benchmarks(self, user_id: str, run_id: str, bundle: RunAnalysisBundle) -> None:
        doc = self._to_doc(user_id, run_id, bundle)
        await self._col.update_one(
            {"user_id": user_id, "run_id": run_id},
            {"$set": doc},
            upsert=True,
        )

    async def get_benchmarks(self, user_id: str, run_id: str) -> RunAnalysisBundle | None:
        doc = await self._col.find_one({"user_id": user_id, "run_id": run_id})
        return None if doc is None else self._to_domain(doc)

    @staticmethod
    def _to_doc(user_id: str, run_id: str, bundle: RunAnalysisBundle) -> dict[str, Any]:
        bs_doc = None
        if bundle.benchmark_suite is not None:
            bs = bundle.benchmark_suite
            bh = bs.buy_and_hold
            mc = bs.random_monte_carlo
            bs_doc = {
                "buy_and_hold": {
                    "final_balance": Decimal128(bh.final_balance),
                    "return_pct": Decimal128(bh.return_pct),
                    "max_drawdown_pct": Decimal128(bh.max_drawdown_pct),
                    "sharpe_ratio": Decimal128(bh.sharpe_ratio),
                    "exposure_pct": Decimal128(bh.exposure_pct),
                    "n_trades": bh.n_trades,
                },
                "random_monte_carlo": {
                    "trials": mc.trials,
                    "mean_return_pct": Decimal128(mc.mean_return_pct),
                    "median_return_pct": Decimal128(mc.median_return_pct),
                    "p_random_beats_bh": Decimal128(mc.p_random_beats_bh),
                    "strategy_skill_percentile": Decimal128(mc.strategy_skill_percentile),
                    "p05_equity_curve": [
                        {"time": pt.time, "equity": Decimal128(pt.equity)}
                        for pt in mc.p05_equity_curve
                    ],
                    "median_equity_curve": [
                        {"time": pt.time, "equity": Decimal128(pt.equity)}
                        for pt in mc.median_equity_curve
                    ],
                    "p95_equity_curve": [
                        {"time": pt.time, "equity": Decimal128(pt.equity)}
                        for pt in mc.p95_equity_curve
                    ],
                },
                "strategy_exposure_pct": Decimal128(bs.strategy_exposure_pct),
                "turnover_per_30d": Decimal128(bs.turnover_per_30d),
                "delta_vs_bh_pp": Decimal128(bs.delta_vs_bh_pp),
            }

        cs_doc = None
        if bundle.cost_sensitivity is not None:
            cs = bundle.cost_sensitivity
            cs_doc = {
                "points": [
                    {
                        "multiplier": Decimal128(pt.multiplier),
                        "effective_commission_bps": Decimal128(pt.effective_commission_bps),
                        "effective_spread_pips": Decimal128(pt.effective_spread_pips),
                        "return_pct": Decimal128(pt.return_pct),
                        "net_pnl_usd": Decimal128(pt.net_pnl_usd),
                        "sharpe_ratio": Decimal128(pt.sharpe_ratio),
                        "n_trades": pt.n_trades,
                        "cost_drag_pp": Decimal128(pt.cost_drag_pp),
                    }
                    for pt in cs.points
                ],
                "cost_drag_pp_at_1x": Decimal128(cs.cost_drag_pp_at_1x),
                "breakeven_friction_multiplier": _d128(cs.breakeven_friction_multiplier),
            }

        ps_doc = None
        if bundle.period_stability is not None:
            ps = bundle.period_stability
            ps_doc = {
                "validation_mode": ps.validation_mode,
                "embargo_bars": ps.embargo_bars,
                "periods": [
                    {
                        "label": p.label,
                        "start_utc": p.start_utc,
                        "end_utc": p.end_utc,
                        "bars_count": p.bars_count,
                        "return_pct": Decimal128(p.return_pct),
                        "bh_return_pct": Decimal128(p.bh_return_pct),
                        "delta_vs_bh_pp": Decimal128(p.delta_vs_bh_pp),
                        "sharpe_ratio": Decimal128(p.sharpe_ratio),
                        "max_drawdown_pct": Decimal128(p.max_drawdown_pct),
                        "n_trades": p.n_trades,
                        "exposure_pct": Decimal128(p.exposure_pct),
                        "is_sharpe_ratio": _d128(p.is_sharpe_ratio),
                    }
                    for p in ps.periods
                ],
                "overfitting_ratio": _d128(ps.overfitting_ratio),
                "effective_trials_count": ps.effective_trials_count,
                "deflated_sharpe_ratio": _d128(ps.deflated_sharpe_ratio),
                "bootstrap_ci_95": (
                    {
                        "return_pct_low": Decimal128(ps.bootstrap_ci_95.return_pct_low),
                        "return_pct_high": Decimal128(ps.bootstrap_ci_95.return_pct_high),
                        "sharpe_low": Decimal128(ps.bootstrap_ci_95.sharpe_low),
                        "sharpe_high": Decimal128(ps.bootstrap_ci_95.sharpe_high),
                        "block_length": ps.bootstrap_ci_95.block_length,
                        "n_resamples": ps.bootstrap_ci_95.n_resamples,
                    }
                    if ps.bootstrap_ci_95 is not None
                    else None
                ),
                "overfit_warning": ps.overfit_warning,
            }

        return {
            "user_id": user_id,
            "run_id": run_id,
            "data_integrity": _integrity_to_doc(bundle.data_integrity),
            "benchmark_suite": bs_doc,
            "cost_sensitivity": cs_doc,
            "period_stability": ps_doc,
        }

    @staticmethod
    def _to_domain(doc: dict[str, Any]) -> RunAnalysisBundle:
        bs_raw = doc.get("benchmark_suite")
        bs = None
        if bs_raw is not None:
            bh_r = bs_raw["buy_and_hold"]
            mc_r = bs_raw["random_monte_carlo"]
            bs = BenchmarkSuite(
                buy_and_hold=BuyAndHoldBenchmark(
                    final_balance=bh_r["final_balance"].to_decimal(),
                    return_pct=bh_r["return_pct"].to_decimal(),
                    max_drawdown_pct=bh_r["max_drawdown_pct"].to_decimal(),
                    sharpe_ratio=bh_r["sharpe_ratio"].to_decimal(),
                    exposure_pct=bh_r["exposure_pct"].to_decimal(),
                    n_trades=int(bh_r["n_trades"]),
                ),
                random_monte_carlo=RandomMonteCarloBenchmark(
                    trials=int(mc_r["trials"]),
                    mean_return_pct=mc_r["mean_return_pct"].to_decimal(),
                    median_return_pct=mc_r["median_return_pct"].to_decimal(),
                    p_random_beats_bh=mc_r["p_random_beats_bh"].to_decimal(),
                    strategy_skill_percentile=mc_r["strategy_skill_percentile"].to_decimal(),
                    p05_equity_curve=[
                        BenchmarkCurvePoint(
                            time=_utc(pt["time"]),  # type: ignore[arg-type]
                            equity=pt["equity"].to_decimal(),
                        )
                        for pt in mc_r.get("p05_equity_curve", [])
                    ],
                    median_equity_curve=[
                        BenchmarkCurvePoint(
                            time=_utc(pt["time"]),  # type: ignore[arg-type]
                            equity=pt["equity"].to_decimal(),
                        )
                        for pt in mc_r.get("median_equity_curve", [])
                    ],
                    p95_equity_curve=[
                        BenchmarkCurvePoint(
                            time=_utc(pt["time"]),  # type: ignore[arg-type]
                            equity=pt["equity"].to_decimal(),
                        )
                        for pt in mc_r.get("p95_equity_curve", [])
                    ],
                ),
                strategy_exposure_pct=bs_raw["strategy_exposure_pct"].to_decimal(),
                turnover_per_30d=bs_raw["turnover_per_30d"].to_decimal(),
                delta_vs_bh_pp=bs_raw["delta_vs_bh_pp"].to_decimal(),
            )

        cs_raw = doc.get("cost_sensitivity")
        cs = None
        if cs_raw is not None:
            cs = CostSensitivityReport(
                points=[
                    CostSensitivityPoint(
                        multiplier=pt["multiplier"].to_decimal(),
                        effective_commission_bps=pt["effective_commission_bps"].to_decimal(),
                        effective_spread_pips=pt["effective_spread_pips"].to_decimal(),
                        return_pct=pt["return_pct"].to_decimal(),
                        net_pnl_usd=pt["net_pnl_usd"].to_decimal(),
                        sharpe_ratio=pt["sharpe_ratio"].to_decimal(),
                        n_trades=int(pt["n_trades"]),
                        cost_drag_pp=pt["cost_drag_pp"].to_decimal(),
                    )
                    for pt in cs_raw.get("points", [])
                ],
                cost_drag_pp_at_1x=cs_raw["cost_drag_pp_at_1x"].to_decimal(),
                breakeven_friction_multiplier=_dec(cs_raw.get("breakeven_friction_multiplier")),
            )

        ps_raw = doc.get("period_stability")
        ps = None
        if ps_raw is not None:
            ci_raw = ps_raw.get("bootstrap_ci_95")
            ci = (
                BootstrapCI(
                    return_pct_low=ci_raw["return_pct_low"].to_decimal(),
                    return_pct_high=ci_raw["return_pct_high"].to_decimal(),
                    sharpe_low=ci_raw["sharpe_low"].to_decimal(),
                    sharpe_high=ci_raw["sharpe_high"].to_decimal(),
                    block_length=int(ci_raw["block_length"]),
                    n_resamples=int(ci_raw["n_resamples"]),
                )
                if ci_raw is not None
                else None
            )
            ps = PeriodStabilityReport(
                validation_mode=ps_raw["validation_mode"],
                embargo_bars=int(ps_raw["embargo_bars"]),
                periods=[
                    PeriodMetrics(
                        label=p["label"],
                        start_utc=_utc(p["start_utc"]),  # type: ignore[arg-type]
                        end_utc=_utc(p["end_utc"]),  # type: ignore[arg-type]
                        bars_count=int(p["bars_count"]),
                        return_pct=p["return_pct"].to_decimal(),
                        bh_return_pct=p["bh_return_pct"].to_decimal(),
                        delta_vs_bh_pp=p["delta_vs_bh_pp"].to_decimal(),
                        sharpe_ratio=p["sharpe_ratio"].to_decimal(),
                        max_drawdown_pct=p["max_drawdown_pct"].to_decimal(),
                        n_trades=int(p["n_trades"]),
                        exposure_pct=p["exposure_pct"].to_decimal(),
                        is_sharpe_ratio=_dec(p.get("is_sharpe_ratio")),
                    )
                    for p in ps_raw.get("periods", [])
                ],
                overfitting_ratio=_dec(ps_raw.get("overfitting_ratio")),
                effective_trials_count=int(ps_raw["effective_trials_count"]),
                deflated_sharpe_ratio=_dec(ps_raw.get("deflated_sharpe_ratio")),
                bootstrap_ci_95=ci,
                overfit_warning=bool(ps_raw["overfit_warning"]),
            )

        return RunAnalysisBundle(
            run_id=doc["run_id"],
            data_integrity=_integrity_from_doc(doc.get("data_integrity")),
            benchmark_suite=bs,
            cost_sensitivity=cs,
            period_stability=ps,
        )


class MongoCandleRepository:
    def __init__(self, db: AsyncIOMotorDatabase) -> None:
        self._col = db["candles"]

    async def create_indexes(self) -> None:
        await ensure_indexes(
            self._col,
            [
                IndexModel(
                    [
                        ("user_id", ASCENDING),
                        ("symbol", ASCENDING),
                        ("timeframe", ASCENDING),
                        ("time", ASCENDING),
                    ],
                    unique=True,
                    name="user_symbol_tf_time_unique",
                ),
            ],
        )

    async def upsert_candles(
        self, user_id: str, symbol: str, timeframe: str, bars: list[Bar]
    ) -> int:
        if not bars:
            return 0
        sym = symbol.upper()
        tf = timeframe.upper()
        ops = [
            UpdateOne(
                {"user_id": user_id, "symbol": sym, "timeframe": tf, "time": b.time},
                {
                    "$set": {
                        "open": Decimal128(b.open),
                        "high": Decimal128(b.high),
                        "low": Decimal128(b.low),
                        "close": Decimal128(b.close),
                        "volume": b.volume,
                        "spread_points": b.spread_points,
                    }
                },
                upsert=True,
            )
            for b in bars
        ]
        await self._col.bulk_write(ops, ordered=False)
        return len(bars)

    async def list_candles(
        self,
        user_id: str,
        symbol: str,
        timeframe: str,
        *,
        start: datetime | None = None,
        end: datetime | None = None,
        limit: int = 50_000,
    ) -> list[Bar]:
        query: dict[str, Any] = {
            "user_id": user_id,
            "symbol": symbol.upper(),
            "timeframe": timeframe.upper(),
        }
        if start is not None or end is not None:
            tf_range: dict[str, datetime] = {}
            if start is not None:
                tf_range["$gte"] = start
            if end is not None:
                tf_range["$lte"] = end
            query["time"] = tf_range
        cursor = self._col.find(query).sort("time", ASCENDING).limit(limit)
        return [
            Bar(
                time=_utc(doc["time"]),  # type: ignore[arg-type]
                open=doc["open"].to_decimal(),
                high=doc["high"].to_decimal(),
                low=doc["low"].to_decimal(),
                close=doc["close"].to_decimal(),
                volume=doc.get("volume", 0),
                spread_points=doc.get("spread_points", 0),
            )
            async for doc in cursor
        ]

    async def list_symbols(
        self, user_id: str
    ) -> list[tuple[str, str, int, datetime | None, datetime | None]]:
        pipeline = [
            {"$match": {"user_id": user_id}},
            {
                "$group": {
                    "_id": {"symbol": "$symbol", "timeframe": "$timeframe"},
                    "count": {"$sum": 1},
                    "first_time": {"$min": "$time"},
                    "last_time": {"$max": "$time"},
                }
            },
            {"$sort": {"_id.symbol": 1, "_id.timeframe": 1}},
        ]
        rows = []
        async for doc in self._col.aggregate(pipeline):
            key = doc["_id"]
            rows.append(
                (
                    key["symbol"],
                    key["timeframe"],
                    int(doc["count"]),
                    _utc(doc.get("first_time")),
                    _utc(doc.get("last_time")),
                )
            )
        return rows


class MongoBacktestBatchRepository:
    def __init__(self, db: AsyncIOMotorDatabase) -> None:
        self._col = db["backtest_batches"]

    async def create_indexes(self) -> None:
        await ensure_indexes(
            self._col,
            [
                IndexModel(
                    [("user_id", ASCENDING), ("created_at", DESCENDING)],
                    name="batch_user_created_idx",
                ),
                IndexModel(
                    [
                        ("user_id", ASCENDING),
                        ("strategy_id", ASCENDING),
                        ("created_at", DESCENDING),
                    ],
                    name="batch_user_strategy_created_idx",
                ),
                IndexModel(
                    [
                        ("user_id", ASCENDING),
                        ("is_favorite", ASCENDING),
                        ("created_at", DESCENDING),
                    ],
                    name="batch_user_favorite_created_idx",
                ),
            ],
        )

    async def create_batch(self, batch: BacktestBatch) -> None:
        await self._col.insert_one(self._to_doc(batch))

    async def get_batch(self, user_id: str, batch_id: str) -> BacktestBatch | None:
        doc = await self._col.find_one({"_id": batch_id, "user_id": user_id})
        return None if doc is None else self._to_domain(doc)

    async def list_batches(
        self,
        user_id: str,
        *,
        strategy_id: str | None = None,
        favorites_only: bool = False,
    ) -> list[BacktestBatch]:
        query: dict[str, Any] = {"user_id": user_id}
        if strategy_id is not None:
            query["strategy_id"] = strategy_id
        if favorites_only:
            query["is_favorite"] = True
        cursor = self._col.find(query).sort("created_at", DESCENDING)
        return [self._to_domain(doc) async for doc in cursor]

    async def update_batch(self, batch: BacktestBatch) -> None:
        await self._col.replace_one(
            {"_id": batch.id, "user_id": batch.user_id},
            self._to_doc(batch),
        )

    async def set_favorite(
        self, user_id: str, batch_id: str, is_favorite: bool
    ) -> BacktestBatch | None:
        doc = await self._col.find_one_and_update(
            {"_id": batch_id, "user_id": user_id},
            {"$set": {"is_favorite": is_favorite, "updated_at": datetime.now(UTC)}},
            return_document=ReturnDocument.AFTER,
        )
        return None if doc is None else self._to_domain(doc)

    @staticmethod
    def _to_doc(batch: BacktestBatch) -> dict[str, Any]:
        agg_doc = None
        if batch.aggregate is not None:
            agg = batch.aggregate
            agg_doc = {
                "total_symbols": agg.total_symbols,
                "completed_symbols": agg.completed_symbols,
                "failed_symbols": agg.failed_symbols,
                "passed_symbols": agg.passed_symbols,
                "pass_rate_pct": Decimal128(agg.pass_rate_pct),
                "median_profit_factor": _d128(agg.median_profit_factor),
                "mean_expectancy_r": _d128(agg.mean_expectancy_r),
                "mean_return_pct": _d128(agg.mean_return_pct),
                "worst_max_drawdown_pct": _d128(agg.worst_max_drawdown_pct),
                "best_symbol": agg.best_symbol,
                "worst_symbol": agg.worst_symbol,
                "symbol_curves": [
                    {
                        "symbol": s.symbol,
                        "points": [
                            {"time": ts, "return_pct": Decimal128(val)} for ts, val in s.points
                        ],
                    }
                    for s in agg.symbol_curves
                ],
                "composite_curve": [
                    {"time": ts, "return_pct": Decimal128(val)} for ts, val in agg.composite_curve
                ],
            }

        return {
            "_id": batch.id,
            "user_id": batch.user_id,
            "strategy_id": batch.strategy_id,
            "strategy_version_id": batch.strategy_version_id,
            "strategy_name": batch.strategy_name,
            "timeframe": batch.timeframe,
            "symbols": list(batch.symbols),
            "run_ids": dict(batch.run_ids),
            "spec_sources": dict(batch.spec_sources),
            "initial_balance": Decimal128(batch.initial_balance),
            "status": batch.status.value,
            "created_at": batch.created_at,
            "updated_at": batch.updated_at,
            "start_date": batch.start_date,
            "end_date": batch.end_date,
            "started_at": batch.started_at,
            "completed_at": batch.completed_at,
            "error_message": batch.error_message,
            "is_favorite": batch.is_favorite,
            "items": [
                {
                    "symbol": it.symbol,
                    "run_id": it.run_id,
                    "asset_class": it.asset_class.value,
                    "spec_source": it.spec_source,
                    "status": it.status.value,
                    "error_message": it.error_message,
                    "net_profit": _d128(it.net_profit),
                    "return_pct": _d128(it.return_pct),
                    "profit_factor": _d128(it.profit_factor),
                    "sharpe_ratio": _d128(it.sharpe_ratio),
                    "max_drawdown_pct": _d128(it.max_drawdown_pct),
                    "win_rate_pct": _d128(it.win_rate_pct),
                    "expectancy_r": _d128(it.expectancy_r),
                    "total_trades": it.total_trades,
                    "passed": it.passed,
                }
                for it in batch.items
            ],
            "aggregate": agg_doc,
        }

    @staticmethod
    def _to_domain(doc: dict[str, Any]) -> BacktestBatch:
        agg_raw = doc.get("aggregate")
        aggregate = None
        if agg_raw is not None:
            aggregate = BacktestBatchAggregate(
                total_symbols=int(agg_raw["total_symbols"]),
                completed_symbols=int(agg_raw["completed_symbols"]),
                failed_symbols=int(agg_raw["failed_symbols"]),
                passed_symbols=int(agg_raw["passed_symbols"]),
                pass_rate_pct=_dec(agg_raw.get("pass_rate_pct")) or Decimal("0"),
                median_profit_factor=_dec(agg_raw.get("median_profit_factor")),
                mean_expectancy_r=_dec(agg_raw.get("mean_expectancy_r")),
                mean_return_pct=_dec(agg_raw.get("mean_return_pct")),
                worst_max_drawdown_pct=_dec(agg_raw.get("worst_max_drawdown_pct")),
                best_symbol=agg_raw.get("best_symbol"),
                worst_symbol=agg_raw.get("worst_symbol"),
                symbol_curves=[
                    NormalizedEquitySeries(
                        symbol=sc["symbol"],
                        points=[
                            (_utc(pt["time"]), _dec(pt["return_pct"]) or Decimal("0"))  # type: ignore[misc]
                            for pt in sc.get("points", [])
                        ],
                    )
                    for sc in agg_raw.get("symbol_curves", [])
                ],
                composite_curve=[
                    (_utc(pt["time"]), _dec(pt["return_pct"]) or Decimal("0"))  # type: ignore[misc]
                    for pt in agg_raw.get("composite_curve", [])
                ],
            )

        items = [
            BatchSymbolItem(
                symbol=it["symbol"],
                run_id=it["run_id"],
                asset_class=AssetClass(it.get("asset_class", "forex")),
                spec_source=it.get("spec_source", "default"),
                status=RunStatus(it["status"]),
                error_message=it.get("error_message"),
                net_profit=_dec(it.get("net_profit")),
                return_pct=_dec(it.get("return_pct")),
                profit_factor=_dec(it.get("profit_factor")),
                sharpe_ratio=_dec(it.get("sharpe_ratio")),
                max_drawdown_pct=_dec(it.get("max_drawdown_pct")),
                win_rate_pct=_dec(it.get("win_rate_pct")),
                expectancy_r=_dec(it.get("expectancy_r")),
                total_trades=int(it.get("total_trades", 0)),
                passed=bool(it.get("passed", False)),
            )
            for it in doc.get("items", [])
        ]

        return BacktestBatch(
            id=doc["_id"],
            user_id=doc["user_id"],
            strategy_id=doc["strategy_id"],
            strategy_version_id=doc["strategy_version_id"],
            strategy_name=doc.get("strategy_name", ""),
            timeframe=doc["timeframe"],
            symbols=list(doc.get("symbols", [])),
            run_ids=dict(doc.get("run_ids", {})),
            spec_sources=dict(doc.get("spec_sources", {})),
            initial_balance=_dec(doc.get("initial_balance")) or Decimal("10000"),
            status=BatchStatus(doc["status"]),
            created_at=_utc(doc["created_at"]),  # type: ignore[arg-type]
            updated_at=_utc(doc["updated_at"]),  # type: ignore[arg-type]
            start_date=_utc(doc.get("start_date")),
            end_date=_utc(doc.get("end_date")),
            started_at=_utc(doc.get("started_at")),
            completed_at=_utc(doc.get("completed_at")),
            error_message=doc.get("error_message"),
            is_favorite=bool(doc.get("is_favorite", False)),
            items=items,
            aggregate=aggregate,
        )
