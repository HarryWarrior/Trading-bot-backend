from strategies_service.domain.catalog import STRATEGY_CATALOG
from strategies_service.domain.models import StrategyTemplate


class ListCatalog:
    def execute(self) -> list[StrategyTemplate]:
        return list(STRATEGY_CATALOG)
