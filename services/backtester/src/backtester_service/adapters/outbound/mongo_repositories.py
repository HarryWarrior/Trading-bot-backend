"""MongoDB repositories for backtest runs and user-imported/cached OHLCV candles."""

from __future__ import annotations

from datetime import datetime, timedelta
from decimal import Decimal
from typing import Any

from bson.decimal128 import Decimal128
from motor.motor_asyncio import AsyncIOMotorDatabase
from pymongo import ASCENDING, DESCENDING, IndexModel, ReturnDocument, UpdateOne

from backtester_service.domain.models import (
    BacktestRun,
    Bar,
    EquityPoint,
    RiskMetrics,
    RunStatus,
    SimulatedTrade,
)
from trading_shared.mongo import ensure_indexes


def _d128(val: Decimal | None) -> Decimal128 | None:
    return None if val is None else Decimal128(val)


def _dec(val: Decimal128 | None) -> Decimal | None:
    return None if val is None else val.to_decimal()


class MongoBacktestRepository:
    def __init__(self, db: AsyncIOMotorDatabase) -> None:
        self._col = db["backtest_runs"]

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
            ],
        )

    async def create_run(self, run: BacktestRun) -> None:
        await self._col.insert_one(self._to_doc(run))

    async def get_run(self, user_id: str, run_id: str) -> BacktestRun | None:
        doc = await self._col.find_one({"_id": run_id, "user_id": user_id})
        return None if doc is None else self._to_domain(doc)

    async def list_runs(self, user_id: str) -> list[BacktestRun]:
        cursor = self._col.find({"user_id": user_id}).sort("created_at", DESCENDING)
        return [self._to_domain(doc) async for doc in cursor]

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
        metrics_doc = None
        if run.metrics is not None:
            m = run.metrics
            metrics_doc = {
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
            }
        return {
            "_id": run.id,
            "user_id": run.user_id,
            "strategy_id": run.strategy_id,
            "strategy_version_id": run.strategy_version_id,
            "template_key": run.template_key,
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
            "metrics": metrics_doc,
            "equity_curve": [
                {
                    "time": pt.time,
                    "balance": Decimal128(pt.balance),
                    "equity": Decimal128(pt.equity),
                    "drawdown_pct": Decimal128(pt.drawdown_pct),
                }
                for pt in run.equity_curve
            ],
            "trades": [
                {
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
                    "intra_bar_ambiguous": t.intra_bar_ambiguous,
                }
                for t in run.trades
            ],
            "lease_owner": run.lease_owner,
            "lease_expires_at": run.lease_expires_at,
            "created_at": run.created_at,
            "started_at": run.started_at,
            "completed_at": run.completed_at,
            "updated_at": run.updated_at,
            "start_date": run.start_date,
            "end_date": run.end_date,
        }

    @staticmethod
    def _to_domain(doc: dict[str, Any]) -> BacktestRun:
        m = doc.get("metrics")
        metrics = (
            RiskMetrics(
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
            )
            if m is not None
            else None
        )
        return BacktestRun(
            id=doc["_id"],
            user_id=doc["user_id"],
            strategy_id=doc["strategy_id"],
            strategy_version_id=doc["strategy_version_id"],
            template_key=doc["template_key"],
            params=dict(doc.get("params", {})),
            symbol=doc["symbol"],
            timeframe=doc["timeframe"],
            initial_balance=doc["initial_balance"].to_decimal(),
            spread_points=doc["spread_points"],
            commission_per_lot=doc["commission_per_lot"].to_decimal(),
            slippage_points=doc["slippage_points"],
            status=RunStatus(doc["status"]),
            progress_pct=doc["progress_pct"],
            created_at=doc["created_at"],
            updated_at=doc["updated_at"],
            ambiguous_bars_count=doc.get("ambiguous_bars_count", 0),
            reconciliation_ok=doc.get("reconciliation_ok"),
            reconciliation_delta=_dec(doc.get("reconciliation_delta")),
            error_message=doc.get("error_message"),
            metrics=metrics,
            equity_curve=[
                EquityPoint(
                    time=pt["time"],
                    balance=pt["balance"].to_decimal(),
                    equity=pt["equity"].to_decimal(),
                    drawdown_pct=pt["drawdown_pct"].to_decimal(),
                )
                for pt in doc.get("equity_curve", [])
            ],
            trades=[
                SimulatedTrade(
                    trade_number=t["trade_number"],
                    symbol=t["symbol"],
                    side=t["side"],
                    volume_lots=t["volume_lots"].to_decimal(),
                    entry_time=t["entry_time"],
                    entry_price=t["entry_price"].to_decimal(),
                    exit_time=t["exit_time"],
                    exit_price=t["exit_price"].to_decimal(),
                    sl=_dec(t.get("sl")),
                    tp=_dec(t.get("tp")),
                    exit_reason=t["exit_reason"],
                    gross_pnl=t["gross_pnl"].to_decimal(),
                    commission=t["commission"].to_decimal(),
                    net_pnl=t["net_pnl"].to_decimal(),
                    intra_bar_ambiguous=t.get("intra_bar_ambiguous", False),
                )
                for t in doc.get("trades", [])
            ],
            lease_owner=doc.get("lease_owner"),
            lease_expires_at=doc.get("lease_expires_at"),
            started_at=doc.get("started_at"),
            completed_at=doc.get("completed_at"),
            start_date=doc.get("start_date"),
            end_date=doc.get("end_date"),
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
        limit: int = 50000,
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
                time=doc["time"],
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
                    doc.get("first_time"),
                    doc.get("last_time"),
                )
            )
        return rows
