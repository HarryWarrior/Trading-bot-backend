"""HTTP gateways to strategies and mt5-bridge services."""

from __future__ import annotations

from datetime import UTC, datetime
from decimal import Decimal
from typing import Any

import httpx

from backtester_service.domain.errors import InvalidBacktestRequest, UpstreamUnavailable
from backtester_service.domain.models import Bar, CausalSignal


def _parse_iso(raw: str) -> datetime:
    cleaned = raw[:-1] + "+00:00" if raw.endswith("Z") else raw
    return datetime.fromisoformat(cleaned).astimezone(UTC)


class StrategiesHttpGateway:
    def __init__(
        self,
        base_url: str,
        service_key: str,
        timeout: float = 15.0,
        transport: httpx.AsyncBaseTransport | None = None,
    ) -> None:
        self._base_url = base_url.rstrip("/")
        self._headers = {"X-Service-Key": service_key}
        self._timeout = timeout
        self._transport = transport

    def _client(self) -> httpx.AsyncClient:
        return httpx.AsyncClient(
            base_url=self._base_url,
            headers=self._headers,
            timeout=self._timeout,
            transport=self._transport,
        )

    async def resolve_version(
        self, user_id: str, strategy_id: str, version_id: str | None
    ) -> dict[str, Any]:
        params: dict[str, str] = {"user_id": user_id, "strategy_id": strategy_id}
        if version_id is not None:
            params["version_id"] = version_id
        try:
            async with self._client() as client:
                resp = await client.get("/api/v1/strategies/internal/resolve", params=params)
        except httpx.HTTPError as exc:
            raise UpstreamUnavailable(f"strategies service unavailable: {exc}") from exc
        if resp.status_code in (400, 404, 422):
            detail = resp.json().get("error", {}).get("message", "Strategy not found")
            raise InvalidBacktestRequest(detail)
        if resp.status_code >= 500 or resp.status_code != 200:
            raise UpstreamUnavailable(f"strategies service returned HTTP {resp.status_code}")
        return resp.json()["data"]["version"]

    async def compute_signals(
        self, user_id: str, strategy_id: str, version_id: str, bars: list[Bar]
    ) -> list[CausalSignal]:
        payload = {
            "user_id": user_id,
            "strategy_id": strategy_id,
            "version_id": version_id,
            "bars": [
                {
                    "time": b.time.astimezone(UTC).isoformat().replace("+00:00", "Z"),
                    "open": str(b.open),
                    "high": str(b.high),
                    "low": str(b.low),
                    "close": str(b.close),
                    "volume": b.volume,
                    "spread_points": b.spread_points,
                }
                for b in bars
            ],
        }
        try:
            async with self._client() as client:
                resp = await client.post("/api/v1/strategies/internal/signals", json=payload)
        except httpx.HTTPError as exc:
            raise UpstreamUnavailable(f"strategies service unavailable: {exc}") from exc
        if resp.status_code != 200:
            raise UpstreamUnavailable(f"strategies signals failed with HTTP {resp.status_code}")
        raw_signals = resp.json()["data"]["signals"]
        return [
            CausalSignal(
                bar_index=s["bar_index"],
                time=_parse_iso(s["time"]),
                desired_side=s.get("desired_side"),
                volume_lots=Decimal(str(s["volume_lots"])),
                sl_distance=(
                    None if s.get("sl_distance") is None else Decimal(str(s["sl_distance"]))
                ),
                tp_distance=(
                    None if s.get("tp_distance") is None else Decimal(str(s["tp_distance"]))
                ),
                reason=s.get("reason", ""),
                context=dict(s.get("context", {})),
            )
            for s in raw_signals
        ]


class BridgeCandlesSource:
    def __init__(
        self,
        base_url: str,
        service_key: str,
        timeout: float = 15.0,
        transport: httpx.AsyncBaseTransport | None = None,
    ) -> None:
        self._base_url = base_url.rstrip("/")
        self._headers = {"X-Service-Key": service_key}
        self._timeout = timeout
        self._transport = transport

    async def load_candles(
        self,
        user_id: str,
        *,
        symbol: str,
        timeframe: str,
        start: datetime | None = None,
        end: datetime | None = None,
    ) -> list[Bar]:
        params: dict[str, Any] = {
            "user_id": user_id,
            "symbol": symbol.upper(),
            "timeframe": timeframe.upper(),
            "limit": 5000,
        }
        if start is not None:
            params["start"] = start.astimezone(UTC).isoformat().replace("+00:00", "Z")
        if end is not None:
            params["end"] = end.astimezone(UTC).isoformat().replace("+00:00", "Z")
        try:
            async with httpx.AsyncClient(
                base_url=self._base_url,
                headers=self._headers,
                timeout=self._timeout,
                transport=self._transport,
            ) as client:
                resp = await client.get("/api/v1/mt5-bridge/internal/market/candles", params=params)
        except httpx.HTTPError as exc:
            raise UpstreamUnavailable(f"mt5-bridge unavailable: {exc}") from exc
        if resp.status_code != 200:
            raise UpstreamUnavailable(f"mt5-bridge returned HTTP {resp.status_code}")
        items = resp.json()["data"]["items"]
        return [
            Bar(
                time=_parse_iso(c["time"]),
                open=Decimal(str(c["open"])),
                high=Decimal(str(c["high"])),
                low=Decimal(str(c["low"])),
                close=Decimal(str(c["close"])),
                volume=int(c.get("tick_volume", 0)),
                spread_points=int(c.get("spread_points", 0)),
            )
            for c in items
        ]
