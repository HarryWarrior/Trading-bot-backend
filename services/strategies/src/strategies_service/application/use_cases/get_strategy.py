from strategies_service.application.ports.strategy_repository import StrategyRepository
from strategies_service.domain.errors import StrategyNotFound
from strategies_service.domain.models import StrategyVersion, UserStrategy


class GetStrategy:
    def __init__(self, repository: StrategyRepository) -> None:
        self._repository = repository

    async def execute(
        self, user_id: str, strategy_id: str
    ) -> tuple[UserStrategy, list[StrategyVersion]]:
        strategy = await self._repository.get_strategy(user_id, strategy_id)
        if strategy is None:
            raise StrategyNotFound(f"Strategy {strategy_id} not found")
        versions = await self._repository.list_versions(user_id, strategy_id)
        return strategy, versions
