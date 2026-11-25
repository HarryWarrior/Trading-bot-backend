"""Delta WebSocket quote hub inspired by metatrader-mcp-server QuoteServer."""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from typing import Any


@dataclass(frozen=True)
class QuoteSnapshotMsg:
    account_ref: str
    symbol: str
    bid: float
    ask: float
    spread_points: int
    tick_time: str


class QuoteHub:
    """Tracks per-user quote snapshots and broadcasts only changed deltas to subscribers."""

    def __init__(self) -> None:
        self._subscribers: dict[str, set[Callable[[dict[str, Any]], Awaitable[None]]]] = {}
        self._last_sent: dict[tuple[str, str, str], QuoteSnapshotMsg] = {}

    def subscribe(
        self, user_id: str, callback: Callable[[dict[str, Any]], Awaitable[None]]
    ) -> None:
        self._subscribers.setdefault(user_id, set()).add(callback)

    def unsubscribe(
        self, user_id: str, callback: Callable[[dict[str, Any]], Awaitable[None]]
    ) -> None:
        subs = self._subscribers.get(user_id)
        if subs is not None:
            subs.discard(callback)
            if not subs:
                self._subscribers.pop(user_id, None)

    def compute_deltas(self, user_id: str, quotes: list[QuoteSnapshotMsg]) -> list[dict[str, Any]]:
        deltas: list[dict[str, Any]] = []
        for q in quotes:
            key = (user_id, q.account_ref, q.symbol)
            prev = self._last_sent.get(key)
            if prev is None:
                deltas.append(
                    {
                        "type": "quote",
                        "account_ref": q.account_ref,
                        "symbol": q.symbol,
                        "bid": q.bid,
                        "ask": q.ask,
                        "spread_points": q.spread_points,
                        "tick_time": q.tick_time,
                    }
                )
                self._last_sent[key] = q
                continue
            diff: dict[str, Any] = {
                "type": "quote_delta",
                "account_ref": q.account_ref,
                "symbol": q.symbol,
            }
            changed = False
            if q.bid != prev.bid:
                diff["bid"] = q.bid
                changed = True
            if q.ask != prev.ask:
                diff["ask"] = q.ask
                changed = True
            if q.spread_points != prev.spread_points:
                diff["spread_points"] = q.spread_points
                changed = True
            if q.tick_time != prev.tick_time:
                diff["tick_time"] = q.tick_time
                changed = True
            if changed:
                deltas.append(diff)
                self._last_sent[key] = q
        return deltas

    async def publish_quotes(
        self, user_id: str, quotes: list[QuoteSnapshotMsg]
    ) -> list[dict[str, Any]]:
        deltas = self.compute_deltas(user_id, quotes)
        subs = list(self._subscribers.get(user_id, ()))
        if not subs or not deltas:
            return deltas
        for msg in deltas:
            for cb in subs:
                try:
                    await cb(msg)
                except Exception:
                    self.unsubscribe(user_id, cb)
        return deltas
