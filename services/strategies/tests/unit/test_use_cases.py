"""Unit tests for strategy CRUD, versioning, evaluation, and multi-tenant isolation."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from decimal import Decimal

import pytest

from strategies_service.adapters.outbound.memory_strategy_repository import (
    InMemoryStrategyRepository,
)
from strategies_service.application.use_cases.add_version import AddStrategyVersion
from strategies_service.application.use_cases.create_strategy import CreateStrategy
from strategies_service.application.use_cases.evaluate_version import EvaluateVersion
from strategies_service.application.use_cases.get_strategy import GetStrategy
from strategies_service.application.use_cases.list_catalog import ListCatalog
from strategies_service.application.use_cases.list_strategies import ListStrategies
from strategies_service.domain.errors import (
    DuplicateStrategyName,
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
