from strategies_service.application.ports.strategy_repository import StrategyRepository
from strategies_service.domain.models import UserStrategy
from trading_shared.envelope import PageParams


class ListStrategies:
    def __init__(self, repository: StrategyRepository) -> None:
        self._repository = repository

    async def execute(
        self,
        user_id: str,
        params: PageParams,
        *,
        favorites_only: bool = False,
        locked_only: bool = False,
    ) -> tuple[list[UserStrategy], int]:
        return await self._repository.list_strategies(
            user_id,
            params,
            favorites_only=favorites_only,
            locked_only=locked_only,
        )
