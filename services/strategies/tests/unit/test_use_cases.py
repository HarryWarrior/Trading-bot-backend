"""Unit tests for strategy CRUD, versioning, evaluation, and multi-tenant isolation."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from decimal import Decimal

import pytest

from strategies_service.adapters.outbound.memory_strategy_repository import (
    InMemoryStrategyRepository,
)
from strategies_service.application.use_cases.add_version import AddStrategyVersion
from strategies_service.application.use_cases.check_promotion_readiness import (
    CheckPromotionReadiness,
)
from strategies_service.application.use_cases.create_strategy import CreateStrategy
from strategies_service.application.use_cases.evaluate_version import EvaluateVersion
from strategies_service.application.use_cases.export_strategy_version import (
    ExportStrategyVersion,
)
from strategies_service.application.use_cases.get_builder_catalog import GetBuilderCatalog
from strategies_service.application.use_cases.get_strategy import GetStrategy
from strategies_service.application.use_cases.list_catalog import ListCatalog
from strategies_service.application.use_cases.list_strategies import ListStrategies
from strategies_service.application.use_cases.validate_dsl import ValidateDsl
from strategies_service.domain.blueprints import get_blueprint
from strategies_service.domain.errors import (
    DuplicateStrategyName,
    InvalidDslDefinition,
    InvalidStrategyName,
    InvalidStrategyParams,
    StrategyNotFound,
)
from strategies_service.domain.models import Bar
from trading_shared.envelope import PageParams


class FixedClock:
    def __init__(self) -> None:
        self.current = datetime(2026, 3, 2, 12, 0, tzinfo=UTC)

    def now(self) -> datetime:
        return self.current

    def advance(self, delta: timedelta) -> None:
        self.current += delta


class SeqIds:
    def __init__(self) -> None:
        self.n = 0

    def new_id(self) -> str:
        self.n += 1
        return f"id-{self.n}"


async def test_create_version_list_and_isolate_by_user():
    repo = InMemoryStrategyRepository()
    clock = FixedClock()
    ids = SeqIds()

    assert len(ListCatalog().execute()) >= 2

    created_a, v1 = await CreateStrategy(repo, clock, ids).execute(
        "user-a",
        name="London EMA",
        template_key="ema_atr_trend",
        params={"fast_period": 12, "slow_period": 26},
        description="Core trend",
    )
    assert created_a.active_version == 1
    assert v1.version_number == 1
    assert v1.params["fast_period"] == 12

    clock.advance(timedelta(minutes=5))
    v2 = await AddStrategyVersion(repo, clock, ids).execute(
        "user-a",
        strategy_id=created_a.id,
        params={"fast_period": 10, "slow_period": 30},
        notes="Faster crossover",
    )
    assert v2.version_number == 2

    items_a, total_a = await ListStrategies(repo).execute("user-a", PageParams())
    items_b, total_b = await ListStrategies(repo).execute("user-b", PageParams())
    assert total_a == 1 and items_a[0].active_version == 2
    assert total_b == 0 and items_b == []

    with pytest.raises(StrategyNotFound):
        await GetStrategy(repo).execute("user-b", created_a.id)

    with pytest.raises(StrategyNotFound):
        await AddStrategyVersion(repo, clock, ids).execute(
            "user-b", strategy_id=created_a.id, params={"fast_period": 8, "slow_period": 21}
        )


async def test_duplicate_name_blank_name_and_invalid_params_fail():
    repo = InMemoryStrategyRepository()
    create = CreateStrategy(repo, FixedClock(), SeqIds())

    with pytest.raises(InvalidStrategyName):
        await create.execute("user-a", name="   ", template_key="ema_atr_trend", params={})

    await create.execute("user-a", name="Trend 1", template_key="ema_atr_trend", params={})
    with pytest.raises(DuplicateStrategyName):
        await create.execute("user-a", name="Trend 1", template_key="ema_atr_trend", params={})

    # Same name is allowed for another tenant
    other, _ = await create.execute(
        "user-b", name="Trend 1", template_key="ema_atr_trend", params={}
    )
    assert other.user_id == "user-b"

    with pytest.raises(InvalidStrategyParams):
        await create.execute(
            "user-a",
            name="Bad Params",
            template_key="ema_atr_trend",
            params={"fast_period": 40, "slow_period": 10},
        )


async def test_evaluate_version_enforces_ownership_and_runs_causally():
    repo = InMemoryStrategyRepository()
    clock = FixedClock()
    ids = SeqIds()
    strat, ver = await CreateStrategy(repo, clock, ids).execute(
        "user-a",
        name="Eval",
        template_key="ema_atr_trend",
        params={"fast_period": 3, "slow_period": 6, "atr_period": 4},
    )
    t0 = datetime(2026, 3, 2, 8, 0, tzinfo=UTC)
    closes = ["1.10500"] * 10 + ["1.10100", "1.09900", "1.10300", "1.10900"]
    bars = [
        Bar(
            time=t0 + timedelta(minutes=15 * i),
            open=Decimal(c),
            high=Decimal(c) + Decimal("0.00050"),
            low=Decimal(c) - Decimal("0.00050"),
            close=Decimal(c),
            volume=100,
        )
        for i, c in enumerate(closes)
    ]

    intents = await EvaluateVersion(repo).execute(
        "user-a", strategy_id=strat.id, version_id=ver.id, symbol="EURUSD", bars=bars
    )
    assert len(intents) == 1 and intents[0].side.value == "BUY"

    with pytest.raises(StrategyNotFound):
        await EvaluateVersion(repo).execute(
            "user-b", strategy_id=strat.id, version_id=ver.id, symbol="EURUSD", bars=bars
        )


async def test_risk_config_execution_guards_and_signals_params_override():
    repo = InMemoryStrategyRepository()
    clock = FixedClock()
    ids = SeqIds()
    risk_cfg = {"sl_mode": "pips", "sl_pips": 20.0, "tp_mode": "rr_multiple", "target_rr": 2.5}
    guards = {"session_start_utc": 7, "session_end_utc": 16, "max_spread_pips": 2.5}

    strat, v1 = await CreateStrategy(repo, clock, ids).execute(
        "user-a",
        name="Override Strat",
        template_key="ema_atr_trend",
        params={"fast_period": 5, "slow_period": 12, "atr_period": 4},
        risk_config=risk_cfg,
        execution_guards=guards,
    )
    assert v1.risk_config == risk_cfg
    assert v1.execution_guards == guards

    v2 = await AddStrategyVersion(repo, clock, ids).execute(
        "user-a",
        strategy_id=strat.id,
        params={"fast_period": 6, "slow_period": 14, "atr_period": 4},
        risk_config={"sl_mode": "atr_multiple", "sl_atr_mult": 1.5},
        execution_guards={"max_spread_to_sl_ratio": 0.15},
    )
    assert v2.risk_config == {"sl_mode": "atr_multiple", "sl_atr_mult": 1.5}
    assert v2.execution_guards == {"max_spread_to_sl_ratio": 0.15}

    t0 = datetime(2026, 3, 2, 8, 0, tzinfo=UTC)
    closes = ["1.10500"] * 10 + ["1.10100", "1.09900", "1.10300", "1.10900"]
    bars = [
        Bar(
            time=t0 + timedelta(minutes=15 * i),
            open=Decimal(c),
            high=Decimal(c) + Decimal("0.00050"),
            low=Decimal(c) - Decimal("0.00050"),
            close=Decimal(c),
            volume=100,
        )
        for i, c in enumerate(closes)
    ]

    evaluator = EvaluateVersion(repo)
    base_signals = await evaluator.signals_for_series(
        "user-a", strategy_id=strat.id, version_id=v1.id, bars=bars
    )
    override_signals = await evaluator.signals_for_series(
        "user-a",
        strategy_id=strat.id,
        version_id=v1.id,
        bars=bars,
        params_override={"fast_period": 3, "slow_period": 6},
    )
    assert len(override_signals) == len(bars)
    assert [s.desired_side for s in override_signals] != [s.desired_side for s in base_signals]

    with pytest.raises(InvalidStrategyParams):
        await evaluator.signals_for_series(
            "user-a",
            strategy_id=strat.id,
            version_id=v1.id,
            bars=bars,
            params_override={"fast_period": 20, "slow_period": 10},
        )

    with pytest.raises(InvalidStrategyParams):
        await evaluator.signals_for_series(
            "user-a",
            strategy_id=strat.id,
            version_id=v1.id,
            bars=bars,
            params_override={"non_existent_param": 1},
        )


async def test_custom_dsl_builder_validate_create_version_evaluate_and_promotion_readiness():
    repo = InMemoryStrategyRepository()
    clock = FixedClock()
    ids = SeqIds()

    catalog = GetBuilderCatalog().execute()
    assert len(catalog["indicators"]) == 14
    assert len(catalog["operators"]) == 10
    assert len(catalog["blueprints"]) == 7

    bp = get_blueprint("ema_pullback_rsi")
    val_res = ValidateDsl().execute(
        definition=bp.definition,
        risk_config=bp.risk_config,
        execution_guards=bp.execution_guards,
    )
    assert val_res.valid is True
    assert val_res.warmup_bars == 400
    assert val_res.definition_sha256 is not None

    # Create custom_dsl strategy from blueprint + custom small definition for quick signal check
    small_def = {
        "schema_version": 1,
        "base_timeframe": "M15",
        "supported_symbols": ["EURUSD"],
        "indicators": [{"id": "sma_3", "type": "SMA", "params": {"period": 3, "source": "close"}}],
        "rules": {
            "long_entry": {
                "op": "PRICE_RELATION",
                "price_field": "close",
                "price_offset": 0,
                "comparator": "GT",
                "target": {
                    "kind": "indicator",
                    "indicator_id": "sma_3",
                    "output": "value",
                    "offset": 0,
                },
            },
            "short_entry": None,
            "long_exit": {
                "op": "PRICE_RELATION",
                "price_field": "close",
                "price_offset": 0,
                "comparator": "LT",
                "target": {
                    "kind": "indicator",
                    "indicator_id": "sma_3",
                    "output": "value",
                    "offset": 0,
                },
            },
        },
        "conflict_policy": "skip",
    }
    strat, v1 = await CreateStrategy(repo, clock, ids).execute(
        "user-a",
        name="My Custom DSL",
        kind="custom_dsl",
        blueprint_key="ema_pullback_rsi",
        definition=small_def,
        risk_config={
            "sl_mode": "pips",
            "sl_pips": 15.0,
            "tp_mode": "rr_multiple",
            "target_rr": 2.0,
        },
    )
    assert strat.kind == "custom_dsl"
    assert strat.template_key is None
    assert strat.blueprint_key == "ema_pullback_rsi"
    assert v1.warmup_bars == 3
    assert v1.definition_sha256 is not None

    # Invalid DSL rejected with InvalidDslDefinition
    with pytest.raises(InvalidDslDefinition):
        await CreateStrategy(repo, clock, ids).execute(
            "user-a",
            name="Bad DSL",
            kind="custom_dsl",
            definition={
                "schema_version": 1,
                "base_timeframe": "D1",
                "supported_symbols": ["EURUSD"],
                "indicators": [
                    {
                        "id": "box",
                        "type": "SessionRangeBox",
                        "params": {"session_start_utc": 0, "session_end_utc": 7},
                    }
                ],
                "rules": {
                    "long_entry": {"op": "IN_SESSION_UTC", "start_hour_utc": 7, "end_hour_utc": 16}
                },
            },
        )

    # Add v2
    v2_def = dict(small_def)
    v2 = await AddStrategyVersion(repo, clock, ids).execute(
        "user-a",
        strategy_id=strat.id,
        definition=v2_def,
        notes="v2 immutable",
    )
    assert v2.version_number == 2
    assert v2.definition_sha256 is not None

    # Evaluate series on custom_dsl
    t0 = datetime(2026, 3, 2, 8, 0, tzinfo=UTC)
    bars = [
        Bar(
            time=t0 + timedelta(minutes=15 * i),
            open=Decimal(c),
            high=Decimal(c) + Decimal("0.00050"),
            low=Decimal(c) - Decimal("0.00050"),
            close=Decimal(c),
            volume=100,
        )
        for i, c in enumerate(["1.10000", "1.10000", "1.10500", "1.09500"])
    ]
    sigs = await EvaluateVersion(repo).signals_for_series(
        "user-a", strategy_id=strat.id, version_id=v2.id, bars=bars
    )
    assert sigs[2].desired_side.value == "BUY"
    assert sigs[3].exit_long is True

    # Promotion readiness: blocked if no rigor run or mismatched sha, passes when all 5 checks pass
    class StubBacktester:
        def __init__(self, run_payload):
            self.payload = run_payload

        async def get_rigor_run_for_version(self, user_id, strategy_id, version_id, run_id=None):
            return self.payload

    blocked = await CheckPromotionReadiness(repo, StubBacktester(None)).execute(
        "user-a", strategy_id=strat.id, version_id=v2.id
    )
    assert blocked.paper_ready is False
    assert blocked.live_ready is False

    passing_run = {
        "run_id": "run-rigor-1",
        "strategy_id": strat.id,
        "strategy_version_id": v2.id,
        "definition_sha256": v2.definition_sha256,
        "data_integrity_passed": True,
        "validation_mode": "is_oos_split",
        "has_period_stability": True,
        "has_benchmark_suite": True,
        "cost_sensitivity_multipliers": [0.0, 1.0, 1.5, 2.0],
    }
    ready = await CheckPromotionReadiness(repo, StubBacktester(passing_run)).execute(
        "user-a", strategy_id=strat.id, version_id=v2.id
    )
    assert ready.paper_ready is True
    assert ready.matched_run_id == "run-rigor-1"
    updated_v2 = await repo.get_version("user-a", strat.id, v2.id)
    assert updated_v2 is not None and updated_v2.last_rigor_run_id == "run-rigor-1"

    # Negative coverage: failing each of the 5 promotion checks individually must block paper_ready
    failing_mutations = [
        ("definition_sha256_match", {"definition_sha256": "deadbeef" * 8}),
        ("data_integrity_passed", {"data_integrity_passed": False}),
        ("validation_mode_non_single", {"validation_mode": "single"}),
        ("benchmark_suite_present", {"has_benchmark_suite": False}),
        ("cost_sensitivity_1_5x_tested", {"cost_sensitivity_multipliers": [0.0, 1.0]}),
    ]
    for expected_key, patch in failing_mutations:
        bad_run = {**passing_run, **patch}
        result = await CheckPromotionReadiness(repo, StubBacktester(bad_run)).execute(
            "user-a", strategy_id=strat.id, version_id=v2.id
        )
        assert result.paper_ready is False
        check_map = {c.key: c.passed for c in result.checks}
        assert check_map[expected_key] is False
        assert len(result.blocking_reasons) >= 1

    # Export custom_dsl version and verify cross-tenant 404 + template export
    exp_dsl = await ExportStrategyVersion(repo, clock).execute(
        "user-a", strategy_id=strat.id, version_id=v2.id
    )
    assert exp_dsl.export_schema_version == 1
    assert exp_dsl.definition is not None
    assert exp_dsl.definition_sha256 == v2.definition_sha256
    assert exp_dsl.rule_summary_en
    assert exp_dsl.rule_summary_es

    with pytest.raises(StrategyNotFound):
        await ExportStrategyVersion(repo, clock).execute(
            "user-b", strategy_id=strat.id, version_id=v2.id
        )

    tmpl_s, tmpl_v1 = await CreateStrategy(repo, clock, ids).execute(
        "user-a",
        name="Template Export Test",
        template_key="ema_atr_trend",
        params={"fast_period": 20, "slow_period": 50, "atr_period": 14},
    )
    exp_tmpl = await ExportStrategyVersion(repo, clock).execute(
        "user-a", strategy_id=tmpl_s.id, version_id=tmpl_v1.id
    )
    assert exp_tmpl.kind == "template"
    assert exp_tmpl.template_key == "ema_atr_trend"
    assert exp_tmpl.definition is None
    assert "ema_atr_trend" in exp_tmpl.rule_summary_en
