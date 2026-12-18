"""Deterministic simulated paper broker adapter (isolated per user, never sends real commands)."""

from __future__ import annotations

from decimal import Decimal

from execution_service.domain.models import AccountInfo, BrokerPlacementResult
from execution_service.domain.reconcile import BrokerPositionView


class PaperBrokerGateway:
    def __init__(self) -> None:
        self._ticket_seq = 500000
        self._positions: dict[tuple[str, str], dict[int, BrokerPositionView]] = {}

    async def get_account(self, user_id: str, account_ref: str) -> AccountInfo | None:
        return AccountInfo(
            account_ref=account_ref,
            trade_mode="demo",
            margin_mode="hedging",
            balance=Decimal("5000.00"),
            equity=Decimal("5000.00"),
            status="connected",
        )

    async def arm_account(self, user_id: str, account_ref: str, armed: bool) -> None:
        return None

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
        magic: int = 3001,
    ) -> BrokerPlacementResult:
        self._ticket_seq += 1
        ticket = self._ticket_seq
        book = self._positions.setdefault((user_id, account_ref), {})
        book[ticket] = BrokerPositionView(
            ticket=ticket,
            symbol=symbol.upper(),
            side=side.upper(),
            volume_lots=volume_lots,
            open_price=Decimal("1.10000"),
            sl=sl,
            tp=tp,
            magic=magic,
            comment=f"TB:{command_id[:20]}",
        )
        return BrokerPlacementResult(
            command_id=command_id,
            broker_command_id=f"paper-{ticket}",
            position_ticket=ticket,
            deal_ticket=ticket,
            fill_price=Decimal("1.10000"),
            retcode=10009,
            message="Paper order simulated",
        )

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
        magic: int = 3001,
    ) -> BrokerPlacementResult:
        book = self._positions.setdefault((user_id, account_ref), {})
        book.pop(position_ticket, None)
        return BrokerPlacementResult(
            command_id=command_id,
            broker_command_id=f"paper-close-{position_ticket}",
            position_ticket=position_ticket,
            deal_ticket=position_ticket,
            fill_price=Decimal("1.10050"),
            retcode=10009,
            message="Paper close simulated",
        )

    async def list_open_positions(self, user_id: str, account_ref: str) -> list[BrokerPositionView]:
        book = self._positions.get((user_id, account_ref), {})
        return list(book.values())
