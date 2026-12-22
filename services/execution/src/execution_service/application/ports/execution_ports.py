from __future__ import annotations

from datetime import datetime
from decimal import Decimal
from typing import Any, Protocol

from execution_service.domain.deployment import Deployment
from execution_service.domain.disclaimer import DisclaimerAcceptance
from execution_service.domain.kill_switch import KillSwitchState
from execution_service.domain.ledger import SessionRecord
from execution_service.domain.mandate import Mandate
from execution_service.domain.models import (
    AccountInfo,
    BrokerPlacementResult,
    JournalTradeInfo,
    MarketFeedContext,
    StrategyIntent,
)
from execution_service.domain.reconcile import BrokerPositionView, ExpectedPositionView


class ExecutionStore(Protocol):
    async def create_deployment(self, deployment: Deployment) -> None: ...

    async def save_deployment(self, deployment: Deployment) -> None: ...

    async def get_deployment(self, user_id: str, deployment_id: str) -> Deployment | None: ...

    async def list_deployments(self, user_id: str) -> list[Deployment]: ...

    async def list_active_deployments(self) -> list[Deployment]: ...

    async def save_mandate(self, mandate: Mandate) -> None: ...

    async def get_mandate(self, user_id: str, mandate_id: str) -> Mandate | None: ...

    async def append_event(
        self,
        *,
        record_id: str,
        user_id: str,
        deployment_id: str,
        event_type: str,
        payload: dict[str, Any],
        created_at: datetime,
    ) -> SessionRecord: ...

    async def list_events(self, user_id: str, deployment_id: str) -> list[SessionRecord]: ...

    async def get_kill_switch(self, user_id: str) -> KillSwitchState | None: ...

    async def save_kill_switch(self, state: KillSwitchState) -> None: ...

    async def save_disclaimer_acceptance(self, acceptance: DisclaimerAcceptance) -> None: ...

    async def list_disclaimer_acceptances(
        self, user_id: str, deployment_id: str
    ) -> list[DisclaimerAcceptance]: ...


class StrategyGateway(Protocol):
    async def resolve_version(
        self, user_id: str, strategy_id: str, version_id: str | None
    ) -> dict[str, Any]: ...

    async def check_promotion_readiness(
        self, user_id: str, strategy_id: str, version_id: str
    ) -> dict[str, Any]: ...

    async def evaluate(
        self,
        user_id: str,
        strategy_id: str,
        version_id: str,
        symbol: str,
        bars: list[Any],
        open_positions: list[ExpectedPositionView],
    ) -> list[StrategyIntent]: ...


class MarketDataFeed(Protocol):
    async def load_context(
        self, user_id: str, account_ref: str, symbol: str, timeframe: str
    ) -> MarketFeedContext: ...


class BrokerGateway(Protocol):
    async def get_account(self, user_id: str, account_ref: str) -> AccountInfo | None: ...

    async def arm_account(self, user_id: str, account_ref: str, armed: bool) -> None: ...

    async def place_market_order(
        self,
        *,
        user_id: str,
        account_ref: str,
        command_id: str,
        deployment_id: str,
        symbol: str,
        side: str,
        volume_lots: Decimal,
        sl: Decimal | None,
        tp: Decimal | None,
    ) -> BrokerPlacementResult: ...

    async def close_position(
        self,
        *,
        user_id: str,
        account_ref: str,
        command_id: str,
        deployment_id: str,
        position_ticket: int,
        symbol: str,
        volume_lots: Decimal,
    ) -> BrokerPlacementResult: ...

    async def list_open_positions(
        self, user_id: str, account_ref: str
    ) -> list[BrokerPositionView]: ...


class BacktesterGateway(Protocol):
    async def get_run(self, user_id: str, run_id: str) -> dict[str, Any] | None: ...


class JournalGateway(Protocol):
    async def get_trade_by_position(
        self, user_id: str, account_ref: str, position_id: str
    ) -> JournalTradeInfo | None: ...


class LeaseRepository(Protocol):
    async def try_acquire(
        self, key: str, owner_id: str, ttl_seconds: int, now: datetime
    ) -> bool: ...

    async def release(self, key: str, owner_id: str) -> None: ...


class Clock(Protocol):
    def now(self) -> datetime: ...


class IdGenerator(Protocol):
    def new_id(self) -> str: ...
