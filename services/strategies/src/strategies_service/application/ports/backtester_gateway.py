"""Outbound port for querying Spec 010 backtest rigor status from backtester."""

from __future__ import annotations

from typing import Any, Protocol


class BacktesterGateway(Protocol):
    async def get_rigor_run_for_version(
        self,
        user_id: str,
        strategy_id: str,
        version_id: str,
        run_id: str | None = None,
    ) -> dict[str, Any] | None: ...
