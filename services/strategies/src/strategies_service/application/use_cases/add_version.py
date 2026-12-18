from typing import Any

from strategies_service.application.ports.clock import Clock
from strategies_service.application.ports.ids import IdGenerator
from strategies_service.application.ports.strategy_repository import StrategyRepository
from strategies_service.domain.catalog import validate_template_params
from strategies_service.domain.errors import StrategyNotFound
from strategies_service.domain.models import StrategyVersion


class AddStrategyVersion:
    def __init__(self, repository: StrategyRepository, clock: Clock, ids: IdGenerator) -> None:
        self._repository = repository
        self._clock = clock
        self._ids = ids

    async def execute(
        self,
        user_id: str,
        *,
        strategy_id: str,
        params: dict[str, Any],
        notes: str | None = None,
        risk_config: dict[str, Any] | None = None,
        execution_guards: dict[str, Any] | None = None,
    ) -> StrategyVersion:
        strategy = await self._repository.get_strategy(user_id, strategy_id)
        if strategy is None:
            raise StrategyNotFound(f"Strategy {strategy_id} not found")

        clean_params = validate_template_params(strategy.template_key, params)
        existing = await self._repository.list_versions(user_id, strategy_id)
        next_num = max((v.version_number for v in existing), default=0) + 1
        version = StrategyVersion(
            id=self._ids.new_id(),
            user_id=user_id,
            strategy_id=strategy_id,
            version_number=next_num,
            template_key=strategy.template_key,
            params=clean_params,
            causality_mode="closed_bar",
            notes=(notes.strip() if notes else None) or None,
            created_at=self._clock.now(),
            risk_config=dict(risk_config) if risk_config is not None else None,
            execution_guards=dict(execution_guards) if execution_guards is not None else None,
        )
        await self._repository.add_version(user_id, version)
        return version
