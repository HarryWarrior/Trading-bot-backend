from dataclasses import dataclass
from datetime import UTC, datetime
from decimal import Decimal

from mt5_bridge_service.application.ports.clock import Clock
from mt5_bridge_service.application.ports.markets import MarketRepository
from mt5_bridge_service.domain.account import account_ref
from mt5_bridge_service.domain.errors import InvalidMarketPayload
from mt5_bridge_service.domain.market import OpenPositionSnapshot

MAX_POSITIONS_PER_SNAPSHOT = 500


@dataclass(frozen=True)
class RawPositionInput:
    ticket: int
    symbol: str
    side: str
    volume_lots: Decimal
    open_price: Decimal
    sl: Decimal | None
    tp: Decimal | None
    profit: Decimal
    magic: int
    comment: str
    opened_at: datetime


class IngestPositions:
    def __init__(self, markets: MarketRepository, clock: Clock) -> None:
        self._markets = markets
        self._clock = clock

    async def execute(
        self,
        user_id: str,
        account_login: int,
        server: str,
        positions: list[RawPositionInput],
    ) -> int:
        clean_server = server.strip()
        if account_login <= 0 or not clean_server:
            raise InvalidMarketPayload("account_login and server are required")
        if len(positions) > MAX_POSITIONS_PER_SNAPSHOT:
            raise InvalidMarketPayload(
                f"At most {MAX_POSITIONS_PER_SNAPSHOT} open positions per snapshot"
            )
        ref = account_ref(account_login, clean_server)
        now = self._clock.now().astimezone(UTC)
        try:
            domain_positions = [
                OpenPositionSnapshot(
                    user_id=user_id,
                    account_ref=ref,
                    ticket=p.ticket,
                    symbol=p.symbol.strip().upper(),
                    side=p.side.strip().upper(),
                    volume_lots=p.volume_lots,
                    open_price=p.open_price,
                    sl=p.sl,
                    tp=p.tp,
                    profit=p.profit,
                    magic=p.magic,
                    comment=p.comment,
                    opened_at=p.opened_at.astimezone(UTC),
                    updated_at=now,
                )
                for p in positions
            ]
        except ValueError as exc:
            raise InvalidMarketPayload(str(exc)) from exc

        await self._markets.replace_open_positions(user_id, ref, domain_positions)
        return len(domain_positions)
