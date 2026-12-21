"""Use case: look up a settled MT5 trade by (user_id, account_ref, position_id)."""

from journal_service.application.ports.repositories import TradeRepository
from journal_service.domain.errors import TradeNotFound
from journal_service.domain.trade import Trade


class GetTradeByPosition:
    def __init__(self, trades: TradeRepository) -> None:
        self._trades = trades

    async def execute(self, user_id: str, account_ref: str, position_id: str) -> Trade:
        trade = await self._trades.get_by_position(user_id, account_ref, position_id)
        if trade is None:
            raise TradeNotFound(f"Trade for position {position_id} not found")
        return trade
