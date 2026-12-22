"""HTTP gateways to strategies and mt5-bridge services."""

from __future__ import annotations

import logging
import uuid
from datetime import UTC, datetime
from decimal import Decimal
from typing import Any

import httpx

from backtester_service.domain.errors import (
    InvalidBacktestRequest,
    SyncCommandNotFound,
    UpstreamUnavailable,
)
from backtester_service.domain.models import Bar, CausalSignal
from trading_shared.http_client import create_async_client, outbound_trace_headers

logger = logging.getLogger(__name__)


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
        return create_async_client(
            base_url=self._base_url,
            headers=outbound_trace_headers(self._headers),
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
        self,
        user_id: str,
        strategy_id: str,
        version_id: str,
        bars: list[Bar],
        params_override: dict[str, Any] | None = None,
    ) -> list[CausalSignal]:
        payload: dict[str, Any] = {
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
        if params_override is not None:
            payload["params_override"] = params_override
        try:
            async with self._client() as client:
                resp = await client.post("/api/v1/strategies/internal/signals", json=payload)
        except httpx.HTTPError as exc:
            raise UpstreamUnavailable(f"strategies service unavailable: {exc}") from exc
        if resp.status_code in (400, 404, 422):
            detail = resp.json().get("error", {}).get("message", "Invalid strategy parameters")
            raise InvalidBacktestRequest(detail)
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
                exit_long=bool(s.get("exit_long", False)),
                exit_short=bool(s.get("exit_short", False)),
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
            "limit": 50000,
        }
        if start is not None:
            params["start"] = start.astimezone(UTC).isoformat().replace("+00:00", "Z")
        if end is not None:
            params["end"] = end.astimezone(UTC).isoformat().replace("+00:00", "Z")
        try:
            async with create_async_client(
                base_url=self._base_url,
                headers=outbound_trace_headers(self._headers),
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

    async def list_available_symbols(
        self, user_id: str
    ) -> list[tuple[str, str, int, datetime | None, datetime | None]]:
        try:
            async with create_async_client(
                base_url=self._base_url,
                headers=outbound_trace_headers(self._headers),
                timeout=self._timeout,
                transport=self._transport,
            ) as client:
                resp = await client.get(
                    "/api/v1/mt5-bridge/internal/market/symbols",
                    params={"user_id": user_id},
                )
        except httpx.HTTPError as exc:
            logger.warning("mt5-bridge symbols unavailable for user %s: %s", user_id, exc)
            return []
        if resp.status_code != 200:
            logger.warning(
                "mt5-bridge symbols returned HTTP %s for user %s", resp.status_code, user_id
            )
            return []
        try:
            items = resp.json()["data"]["items"]
            return [
                (
                    str(item["symbol"]),
                    str(item["timeframe"]),
                    int(item["count"]),
                    _parse_iso(item["first_time"]) if item.get("first_time") else None,
                    _parse_iso(item["last_time"]) if item.get("last_time") else None,
                )
                for item in items
            ]
        except (ValueError, KeyError, TypeError) as exc:
            logger.warning("mt5-bridge symbols payload invalid for user %s: %s", user_id, exc)
            return []

    async def request_candle_sync(
        self,
        user_id: str,
        *,
        symbol: str,
        timeframe: str,
        start: datetime,
        end: datetime,
        account_ref: str | None = None,
    ) -> dict[str, Any]:
        try:
            async with create_async_client(
                base_url=self._base_url,
                headers=outbound_trace_headers(self._headers),
                timeout=self._timeout,
                transport=self._transport,
            ) as client:
                acct_resp = await client.get(
                    "/api/v1/mt5-bridge/internal/accounts",
                    params={"user_id": user_id},
                )
        except httpx.HTTPError as exc:
            raise UpstreamUnavailable(f"mt5-bridge unavailable: {exc}") from exc
        if acct_resp.status_code != 200:
            raise UpstreamUnavailable(f"mt5-bridge returned HTTP {acct_resp.status_code}")

        accounts = acct_resp.json().get("data", {}).get("items", [])
        connected = [a for a in accounts if a.get("status") == "connected"]
        if account_ref and account_ref.strip():
            clean_ref = account_ref.strip()
            selected = next((a for a in connected if a.get("account_ref") == clean_ref), None)
            if selected is None:
                raise InvalidBacktestRequest(f"Connected MT5 account {clean_ref!r} not found")
        else:
            if not connected:
                raise InvalidBacktestRequest("No connected MT5 account found")
            connected.sort(key=lambda a: str(a.get("last_heartbeat") or ""), reverse=True)
            selected = connected[0]

        target_ref = str(selected["account_ref"])
        payload = {
            "user_id": user_id,
            "account_ref": target_ref,
            "command_id": f"sync-{uuid.uuid4().hex}",
            "deployment_id": "backtester-sync",
            "action": "FETCH_CANDLES",
            "symbol": symbol.strip().upper(),
            "timeframe": timeframe.strip().upper(),
            "start_time": start.astimezone(UTC).isoformat().replace("+00:00", "Z"),
            "end_time": end.astimezone(UTC).isoformat().replace("+00:00", "Z"),
            "ttl_seconds": 300,
        }
        try:
            async with create_async_client(
                base_url=self._base_url,
                headers=outbound_trace_headers(self._headers),
                timeout=self._timeout,
                transport=self._transport,
            ) as client:
                cmd_resp = await client.post("/api/v1/mt5-bridge/commands", json=payload)
        except httpx.HTTPError as exc:
            raise UpstreamUnavailable(f"mt5-bridge unavailable: {exc}") from exc
        if cmd_resp.status_code in (400, 404, 422):
            detail = cmd_resp.json().get("error", {}).get("message", "Invalid candle sync request")
            raise InvalidBacktestRequest(detail)
        if cmd_resp.status_code not in (200, 201):
            raise UpstreamUnavailable(f"mt5-bridge returned HTTP {cmd_resp.status_code}")

        cmd = cmd_resp.json()["data"]["command"]
        return {
            "command_id": cmd["id"],
            "account_ref": cmd["account_ref"],
            "status": cmd["status"],
            "symbol": cmd["symbol"],
            "timeframe": cmd["timeframe"],
        }

    async def get_candle_sync_status(self, user_id: str, command_id: str) -> dict[str, Any]:
        try:
            async with create_async_client(
                base_url=self._base_url,
                headers=outbound_trace_headers(self._headers),
                timeout=self._timeout,
                transport=self._transport,
            ) as client:
                resp = await client.get(
                    f"/api/v1/mt5-bridge/internal/commands/{command_id}",
                    params={"user_id": user_id},
                )
        except httpx.HTTPError as exc:
            raise UpstreamUnavailable(f"mt5-bridge unavailable: {exc}") from exc
        if resp.status_code == 404:
            raise SyncCommandNotFound(command_id)
        if resp.status_code != 200:
            raise UpstreamUnavailable(f"mt5-bridge returned HTTP {resp.status_code}")
        cmd = resp.json()["data"]["command"]
        return {
            "command_id": cmd["id"],
            "status": cmd["status"],
            "message": cmd.get("message", ""),
            "account_ref": cmd["account_ref"],
        }
