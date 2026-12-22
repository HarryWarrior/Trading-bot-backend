from datetime import datetime
from typing import Protocol

from strategies_service.domain.models import StrategyVersion, UserStrategy
from trading_shared.envelope import PageParams


class StrategyRepository(Protocol):
    async def create_strategy(
        self, strategy: UserStrategy, initial_version: StrategyVersion
    ) -> None: ...

    async def get_strategy(self, user_id: str, strategy_id: str) -> UserStrategy | None: ...

    async def find_by_name(self, user_id: str, name: str) -> UserStrategy | None: ...

    async def list_strategies(
        self,
        user_id: str,
        params: PageParams,
        *,
        favorites_only: bool = False,
        locked_only: bool = False,
    ) -> tuple[list[UserStrategy], int]: ...

    async def set_favorite(
        self,
        user_id: str,
        strategy_id: str,
        *,
        is_favorite: bool,
        updated_at: datetime,
    ) -> UserStrategy | None: ...

    async def set_lock(
        self,
        user_id: str,
        strategy_id: str,
        *,
        is_locked: bool,
        locked_at: datetime | None,
        locked_reason: str | None,
        updated_at: datetime,
    ) -> UserStrategy | None: ...

    async def add_version(self, user_id: str, version: StrategyVersion) -> None: ...

    async def list_versions(self, user_id: str, strategy_id: str) -> list[StrategyVersion]: ...

    async def get_version(
        self, user_id: str, strategy_id: str, version_id: str
    ) -> StrategyVersion | None: ...

    async def update_last_rigor_run_id(
        self, user_id: str, strategy_id: str, version_id: str, run_id: str
    ) -> None: ...
