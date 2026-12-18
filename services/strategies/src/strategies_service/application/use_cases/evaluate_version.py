"""Causal evaluation use case shared across template and custom_dsl strategy versions."""

from __future__ import annotations

from typing import Any

from strategies_service.application.ports.strategy_repository import StrategyRepository
from strategies_service.domain.catalog import (
    compute_causal_signals,
    evaluate_template,
    validate_template_params,
)
from strategies_service.domain.dsl import parse_strategy_definition
from strategies_service.domain.dsl_evaluator import CausalDslEvaluator
from strategies_service.domain.errors import StrategyNotFound, VersionNotFound
from strategies_service.domain.models import (
    Bar,
    CausalMarketView,
    CausalSignal,
    OpenPositionView,
    OrderIntent,
)


class EvaluateVersion:
    def __init__(self, repository: StrategyRepository) -> None:
        self._repository = repository
        self._dsl_evaluator = CausalDslEvaluator()

    async def execute(
        self,
        user_id: str,
        *,
        strategy_id: str,
        version_id: str,
        symbol: str,
        bars: list[Bar],
        open_positions: list[OpenPositionView] | None = None,
    ) -> list[OrderIntent]:
        strategy = await self._repository.get_strategy(user_id, strategy_id)
        if strategy is None:
            raise StrategyNotFound(f"Strategy {strategy_id} not found")
        version = await self._repository.get_version(user_id, strategy_id, version_id)
        if version is None:
            raise VersionNotFound(f"Strategy version {version_id} not found")
        if not bars:
            return []
        view = CausalMarketView(bars, end_idx=len(bars) - 1)
        if version.kind == "custom_dsl" or version.definition is not None:
            assert version.definition is not None
            defn = parse_strategy_definition(version.definition)
            return self._dsl_evaluator.on_bar(
                defn,
                symbol,
                view,
                open_positions or [],
                risk_config=version.risk_config,
            )
        assert version.template_key is not None
        return evaluate_template(
            version.template_key,
            version.params,
            symbol,
            view,
            open_positions or [],
        )

    async def signals_for_series(
        self,
        user_id: str,
        *,
        strategy_id: str,
        version_id: str,
        bars: list[Bar],
        params_override: dict[str, Any] | None = None,
    ) -> list[CausalSignal]:
        strategy = await self._repository.get_strategy(user_id, strategy_id)
        if strategy is None:
            raise StrategyNotFound(f"Strategy {strategy_id} not found")
        version = await self._repository.get_version(user_id, strategy_id, version_id)
        if version is None:
            raise VersionNotFound(f"Strategy version {version_id} not found")
        if version.kind == "custom_dsl" or version.definition is not None:
            assert version.definition is not None
            defn = parse_strategy_definition(version.definition)
            return self._dsl_evaluator.signals_for_series(
                defn, bars, risk_config=version.risk_config
            )
        assert version.template_key is not None
        effective_params = version.params
        if params_override:
            merged = {**version.params, **params_override}
            effective_params = validate_template_params(version.template_key, merged)
        return compute_causal_signals(version.template_key, effective_params, bars)
