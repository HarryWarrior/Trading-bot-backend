"""In-memory StrategyRepository for fast unit tests."""

from __future__ import annotations

from dataclasses import replace
from datetime import datetime

from strategies_service.domain.models import StrategyVersion, UserStrategy
from trading_shared.envelope import PageParams


class InMemoryStrategyRepository:
    def __init__(self) -> None:
        self._strategies: dict[str, UserStrategy] = {}
        self._versions: dict[str, StrategyVersion] = {}

    async def create_strategy(
        self, strategy: UserStrategy, initial_version: StrategyVersion
    ) -> None:
        self._strategies[strategy.id] = strategy
        self._versions[initial_version.id] = initial_version

    async def get_strategy(self, user_id: str, strategy_id: str) -> UserStrategy | None:
        strategy = self._strategies.get(strategy_id)
        if strategy is None or strategy.user_id != user_id:
            return None
        return strategy

    async def find_by_name(self, user_id: str, name: str) -> UserStrategy | None:
        target = name.strip().lower()
        return next(
            (
                s
                for s in self._strategies.values()
                if s.user_id == user_id and s.name.strip().lower() == target
            ),
            None,
        )

    async def list_strategies(
        self,
        user_id: str,
        params: PageParams,
        *,
        favorites_only: bool = False,
        locked_only: bool = False,
    ) -> tuple[list[UserStrategy], int]:
        rows = [s for s in self._strategies.values() if s.user_id == user_id]
        if favorites_only:
            rows = [s for s in rows if s.is_favorite]
        if locked_only:
            rows = [s for s in rows if s.is_locked]
        if params.q:
            needle = params.q.strip().lower()
            rows = [
                s
                for s in rows
                if needle in s.name.lower()
                or needle in (s.template_key or "").lower()
                or needle in (s.blueprint_key or "").lower()
                or needle in s.kind.lower()
            ]
        reverse = params.sort_dir == "desc"
        sort_key = params.sort_by or "created_at"
        if sort_key == "name":
            rows.sort(key=lambda s: s.name.lower(), reverse=reverse)
        else:
            rows.sort(key=lambda s: (s.created_at, s.id), reverse=reverse)
        total = len(rows)
        start = (params.page - 1) * params.page_size
        return rows[start : start + params.page_size], total

    async def set_favorite(
        self,
        user_id: str,
        strategy_id: str,
        *,
        is_favorite: bool,
        updated_at: datetime,
    ) -> UserStrategy | None:
        strategy = await self.get_strategy(user_id, strategy_id)
        if strategy is None:
            return None
        updated = replace(strategy, is_favorite=bool(is_favorite), updated_at=updated_at)
        self._strategies[strategy_id] = updated
        return updated

    async def set_lock(
        self,
        user_id: str,
        strategy_id: str,
        *,
        is_locked: bool,
        locked_at: datetime | None,
        locked_reason: str | None,
        updated_at: datetime,
    ) -> UserStrategy | None:
        strategy = await self.get_strategy(user_id, strategy_id)
        if strategy is None:
            return None
        updated = replace(
            strategy,
            is_locked=bool(is_locked),
            locked_at=locked_at,
            locked_reason=locked_reason,
            updated_at=updated_at,
        )
        self._strategies[strategy_id] = updated
        return updated

    async def add_version(self, user_id: str, version: StrategyVersion) -> None:
        strategy = self._strategies.get(version.strategy_id)
        if strategy is None or strategy.user_id != user_id:
            return
        self._versions[version.id] = version
        self._strategies[strategy.id] = replace(
            strategy,
            active_version=version.version_number,
            active_version_id=version.id,
            updated_at=version.created_at,
        )

    async def list_versions(self, user_id: str, strategy_id: str) -> list[StrategyVersion]:
        rows = [
            v
            for v in self._versions.values()
            if v.user_id == user_id and v.strategy_id == strategy_id
        ]
        return sorted(rows, key=lambda v: v.version_number, reverse=True)

    async def get_version(
        self, user_id: str, strategy_id: str, version_id: str
    ) -> StrategyVersion | None:
        version = self._versions.get(version_id)
        if version is None or version.user_id != user_id or version.strategy_id != strategy_id:
            return None
        return version

    async def update_last_rigor_run_id(
        self, user_id: str, strategy_id: str, version_id: str, run_id: str
    ) -> None:
        version = await self.get_version(user_id, strategy_id, version_id)
        if version is None:
            return
        self._versions[version.id] = replace(version, last_rigor_run_id=run_id)
