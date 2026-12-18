from typing import Any

from strategies_service.application.ports.clock import Clock
from strategies_service.application.ports.ids import IdGenerator
from strategies_service.application.ports.strategy_repository import StrategyRepository
from strategies_service.domain.catalog import validate_template_params
from strategies_service.domain.errors import DuplicateStrategyName, InvalidStrategyName
from strategies_service.domain.models import StrategyVersion, UserStrategy


class CreateStrategy:
    def __init__(self, repository: StrategyRepository, clock: Clock, ids: IdGenerator) -> None:
        self._repository = repository
        self._clock = clock
        self._ids = ids

    async def execute(
        self,
        user_id: str,
        *,
        name: str,
        template_key: str,
        params: dict[str, Any],
        description: str | None = None,
        notes: str | None = None,
        risk_config: dict[str, Any] | None = None,
        execution_guards: dict[str, Any] | None = None,
    ) -> tuple[UserStrategy, StrategyVersion]:
        clean_name = name.strip()
        if not clean_name or len(clean_name) > 80:
            raise InvalidStrategyName("Strategy name must be 1 to 80 characters")

        clean_params = validate_template_params(template_key, params)
        if await self._repository.find_by_name(user_id, clean_name) is not None:
            raise DuplicateStrategyName(f"Strategy {clean_name!r} already exists")

        now = self._clock.now()
        strategy = UserStrategy(
            id=self._ids.new_id(),
            user_id=user_id,
            name=clean_name,
            template_key=template_key,
            description=(description.strip() if description else None) or None,
            active_version=1,
            created_at=now,
            updated_at=now,
        )
        version = StrategyVersion(
            id=self._ids.new_id(),
            user_id=user_id,
            strategy_id=strategy.id,
            version_number=1,
            template_key=template_key,
            params=clean_params,
            causality_mode="closed_bar",
            notes=(notes.strip() if notes else None) or None,
            created_at=now,
            risk_config=dict(risk_config) if risk_config is not None else None,
            execution_guards=dict(execution_guards) if execution_guards is not None else None,
        )
        await self._repository.create_strategy(strategy, version)
        return strategy, version
