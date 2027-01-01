"""Unit tests for Spec 020 multi-asset SymbolSpec and cross-market batch aggregation."""

from datetime import UTC, datetime, timedelta
from decimal import Decimal

from backtester_service.domain.batch_metrics import (
    compute_batch_aggregate,
    compute_composite_curve,
    evaluate_symbol_pass,
    normalize_equity_curve,
)
from backtester_service.domain.models import (
    AssetClass,
    BatchSymbolItem,
    EquityPoint,
    RiskMetrics,
    RunStatus,
    SymbolSpec,
)


def _metrics(
    *,
    total_trades: int = 20,
    net_profit: str = "500.00",
    profit_factor: str | None = "1.60",
    sharpe_ratio: str = "1.40",
    max_drawdown_pct: str = "6.50",
    win_rate_pct: str = "55.00",
    expectancy_r: str | None = "0.35",
) -> RiskMetrics:
    return RiskMetrics(
        total_trades=total_trades,
        winning_trades=total_trades // 2,
        losing_trades=total_trades - (total_trades // 2),
        win_rate_pct=Decimal(win_rate_pct),
        net_profit=Decimal(net_profit),
        gross_profit=Decimal("1000.00"),
        gross_loss=Decimal("500.00"),
        profit_factor=None if profit_factor is None else Decimal(profit_factor),
        expectancy=Decimal("25.00"),
        max_drawdown_usd=Decimal("650.00"),
        max_drawdown_pct=Decimal(max_drawdown_pct),
        sharpe_ratio=Decimal(sharpe_ratio),
        sortino_ratio=Decimal("1.80"),
        calmar_ratio=Decimal("2.10"),
        cagr_pct=Decimal("15.00"),
        ulcer_index=Decimal("2.00"),
        var_95_pct=Decimal("1.50"),
        cvar_95_pct=Decimal("2.20"),
        expectancy_r=None if expectancy_r is None else Decimal(expectancy_r),
    )


def test_symbol_spec_classifies_and_resolves_multi_asset_defaults() -> None:
    fx = SymbolSpec.for_symbol("EURUSD")
    assert SymbolSpec.classify_asset_class("EURUSD") == AssetClass.FOREX
    assert fx.pip_size == Decimal("0.0001")
    assert fx.contract_size == Decimal("100000")

    jpy = SymbolSpec.for_symbol("USDJPY#")
    assert SymbolSpec.classify_asset_class("USDJPY#") == AssetClass.FOREX_JPY
    assert jpy.pip_size == Decimal("0.01")
    assert jpy.tick_size == Decimal("0.001")
    assert jpy.contract_size == Decimal("100000")

    gold = SymbolSpec.for_symbol("XAUUSDm")
    assert SymbolSpec.classify_asset_class("XAUUSDm") == AssetClass.METALS
    assert gold.pip_size == Decimal("0.01")
    assert gold.contract_size == Decimal("100")

    silver = SymbolSpec.for_symbol("XAGUSD")
    assert SymbolSpec.classify_asset_class("XAGUSD") == AssetClass.METALS
    assert silver.contract_size == Decimal("5000")

    nas = SymbolSpec.for_symbol("NAS100")
    assert SymbolSpec.classify_asset_class("NAS100") == AssetClass.INDICES
    assert nas.pip_size == Decimal("1.0")
    assert nas.tick_size == Decimal("0.1")
    assert nas.contract_size == Decimal("1")

    oil = SymbolSpec.for_symbol("USOIL")
    assert SymbolSpec.classify_asset_class("USOIL") == AssetClass.ENERGY
    assert oil.pip_size == Decimal("0.01")
    assert oil.contract_size == Decimal("1000")

    btc = SymbolSpec.for_symbol("BTCUSD")
    assert SymbolSpec.classify_asset_class("BTCUSD") == AssetClass.CRYPTO
    assert btc.pip_size == Decimal("1.0")
    assert btc.contract_size == Decimal("1")


def test_evaluate_symbol_pass_enforces_deterministic_thresholds() -> None:
    assert evaluate_symbol_pass(_metrics(total_trades=10, net_profit="1.00", profit_factor="1.15"))
    assert not evaluate_symbol_pass(
        _metrics(total_trades=9, net_profit="500.00", profit_factor="2.00")
    )
    assert not evaluate_symbol_pass(
        _metrics(total_trades=20, net_profit="0.00", profit_factor="1.50")
    )
    assert not evaluate_symbol_pass(
        _metrics(total_trades=20, net_profit="100.00", profit_factor="1.14")
    )
    assert not evaluate_symbol_pass(
        _metrics(total_trades=20, net_profit="100.00", profit_factor=None)
    )


def test_normalize_and_composite_curve_align_timestamps_equal_weight() -> None:
    t0 = datetime(2026, 1, 1, 0, 0, tzinfo=UTC)
    t1 = t0 + timedelta(hours=1)
    t2 = t0 + timedelta(hours=2)

    eq_a = [
        EquityPoint(
            time=t0, balance=Decimal("10000"), equity=Decimal("10000"), drawdown_pct=Decimal("0")
        ),
        EquityPoint(
            time=t1, balance=Decimal("10500"), equity=Decimal("10500"), drawdown_pct=Decimal("0")
        ),
        EquityPoint(
            time=t2, balance=Decimal("11000"), equity=Decimal("11000"), drawdown_pct=Decimal("0")
        ),
    ]
    eq_b = [
        EquityPoint(
            time=t0, balance=Decimal("10000"), equity=Decimal("10000"), drawdown_pct=Decimal("0")
        ),
        EquityPoint(
            time=t2, balance=Decimal("9800"), equity=Decimal("9800"), drawdown_pct=Decimal("2")
        ),
    ]

    norm_a = normalize_equity_curve(eq_a, Decimal("10000"))
    norm_b = normalize_equity_curve(eq_b, Decimal("10000"))
    assert norm_a == [
        (t0, Decimal("0.00")),
        (t1, Decimal("5.00")),
        (t2, Decimal("10.00")),
    ]
    assert norm_b == [
        (t0, Decimal("0.00")),
        (t2, Decimal("-2.00")),
    ]

    composite = compute_composite_curve({"EURUSD": norm_a, "XAUUSD": norm_b})
    # t0: (0 + 0)/2 = 0.00; t1: (5 + 0)/2 = 2.50; t2: (10 + -2)/2 = 4.00
    assert composite == [
        (t0, Decimal("0.00")),
        (t1, Decimal("2.50")),
        (t2, Decimal("4.00")),
    ]


def test_compute_batch_aggregate_handles_partial_failure_and_ranks_best_worst() -> None:
    t0 = datetime(2026, 1, 1, 0, 0, tzinfo=UTC)
    t1 = t0 + timedelta(hours=1)
    items = [
        BatchSymbolItem(
            symbol="EURUSD",
            run_id="r1",
            asset_class=AssetClass.FOREX,
            spec_source="override",
            status=RunStatus.COMPLETED,
            net_profit=Decimal("1200.00"),
            return_pct=Decimal("12.00"),
            profit_factor=Decimal("1.80"),
            sharpe_ratio=Decimal("1.50"),
            max_drawdown_pct=Decimal("4.20"),
            win_rate_pct=Decimal("58.00"),
            expectancy_r=Decimal("0.40"),
            total_trades=25,
            passed=True,
        ),
        BatchSymbolItem(
            symbol="XAUUSD",
            run_id="r2",
            asset_class=AssetClass.METALS,
            spec_source="default",
            status=RunStatus.COMPLETED,
            net_profit=Decimal("-300.00"),
            return_pct=Decimal("-3.00"),
            profit_factor=Decimal("0.85"),
            sharpe_ratio=Decimal("-0.40"),
            max_drawdown_pct=Decimal("9.80"),
            win_rate_pct=Decimal("41.00"),
            expectancy_r=Decimal("-0.10"),
            total_trades=18,
            passed=False,
        ),
        BatchSymbolItem(
            symbol="BTCUSD",
            run_id="r3",
            asset_class=AssetClass.CRYPTO,
            spec_source="default",
            status=RunStatus.FAILED,
            error_message="Insufficient candles",
        ),
    ]
    curves = {
        "EURUSD": [
            EquityPoint(
                time=t0,
                balance=Decimal("10000"),
                equity=Decimal("10000"),
                drawdown_pct=Decimal("0"),
            ),
            EquityPoint(
                time=t1,
                balance=Decimal("11200"),
                equity=Decimal("11200"),
                drawdown_pct=Decimal("0"),
            ),
        ],
        "XAUUSD": [
            EquityPoint(
                time=t0,
                balance=Decimal("10000"),
                equity=Decimal("10000"),
                drawdown_pct=Decimal("0"),
            ),
            EquityPoint(
                time=t1, balance=Decimal("9700"), equity=Decimal("9700"), drawdown_pct=Decimal("3")
            ),
        ],
    }

    agg = compute_batch_aggregate(items, curves, Decimal("10000"))
    assert agg.total_symbols == 3
    assert agg.completed_symbols == 2
    assert agg.failed_symbols == 1
    assert agg.passed_symbols == 1
    assert agg.pass_rate_pct == Decimal("50.00")
    assert agg.median_profit_factor == Decimal("1.33")
    assert agg.mean_expectancy_r == Decimal("0.15")
    assert agg.mean_return_pct == Decimal("4.50")
    assert agg.worst_max_drawdown_pct == Decimal("9.80")
    assert agg.best_symbol == "EURUSD"
    assert agg.worst_symbol == "XAUUSD"
    assert len(agg.symbol_curves) == 2
    assert agg.composite_curve[-1] == (t1, Decimal("4.50"))
