"""HTTP gateways to strategies and mt5-bridge services."""

from __future__ import annotations

from datetime import UTC, datetime
from decimal import Decimal
from typing import Any

import httpx

from execution_service.application.use_cases.quote_hub import QuoteHub, QuoteSnapshotMsg
from execution_service.domain.errors import (
    BrokerAmbiguousTimeout,
    BrokerUnavailable,
    InvalidExecutionRequest,
)
from execution_service.domain.models import (
    AccountInfo,
    BarData,
    BrokerPlacementResult,
    JournalTradeInfo,
    MarketFeedContext,
    QuoteData,
    StrategyIntent,
)
from execution_service.domain.reconcile import BrokerPositionView, ExpectedPositionView
from trading_shared.http_client import create_async_client, outbound_trace_headers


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
            raise BrokerUnavailable(f"strategies service unavailable: {exc}") from exc
        if resp.status_code in (400, 404, 422):
            detail = resp.json().get("error", {}).get("message", "Strategy version not found")
            raise InvalidExecutionRequest(detail)
        if resp.status_code != 200:
            raise BrokerUnavailable(f"strategies service HTTP {resp.status_code}")
        return resp.json()["data"]["version"]

    async def check_promotion_readiness(
        self, user_id: str, strategy_id: str, version_id: str
    ) -> dict[str, Any]:
        params = {
            "user_id": user_id,
            "strategy_id": strategy_id,
            "version_id": version_id,
        }
        try:
            async with self._client() as client:
                resp = await client.get(
                    "/api/v1/strategies/internal/promotion-readiness", params=params
                )
        except httpx.HTTPError as exc:
            raise BrokerUnavailable(f"strategies service unavailable: {exc}") from exc
        if resp.status_code in (400, 404, 422):
            detail = resp.json().get("error", {}).get("message", "Strategy version not found")
            raise InvalidExecutionRequest(detail)
        if resp.status_code != 200:
            raise BrokerUnavailable(f"strategies service HTTP {resp.status_code}")
        return resp.json()["data"]

    async def evaluate(
        self,
        user_id: str,
        strategy_id: str,
        version_id: str,
        symbol: str,
        bars: list[BarData],
        open_positions: list[ExpectedPositionView],
    ) -> list[StrategyIntent]:
        payload = {
            "user_id": user_id,
            "strategy_id": strategy_id,
            "version_id": version_id,
            "symbol": symbol,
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
            "open_positions": [
                {
                    "ticket": p.position_ticket,
                    "symbol": p.symbol,
                    "side": p.side,
                    "volume_lots": str(p.volume_lots),
                    "open_price": str(max(p.entry_price, Decimal("0.00001"))),
                    "sl": None if p.sl is None else str(p.sl),
                    "tp": None if p.tp is None else str(p.tp),
                }
                for p in open_positions
            ],
        }
        try:
            async with self._client() as client:
                resp = await client.post("/api/v1/strategies/internal/evaluate", json=payload)
        except httpx.HTTPError as exc:
            raise BrokerUnavailable(f"strategies evaluate failed: {exc}") from exc
        if resp.status_code != 200:
            raise BrokerUnavailable(f"strategies evaluate returned HTTP {resp.status_code}")
        return [
            StrategyIntent(
                intent_id=i["intent_id"],
                symbol=i["symbol"],
                action=i["action"],
                side=i["side"],
                volume_lots=Decimal(str(i["volume_lots"])),
                sl=None if i.get("sl") is None else Decimal(str(i["sl"])),
                tp=None if i.get("tp") is None else Decimal(str(i["tp"])),
                position_ticket=i.get("position_ticket"),
                reduce_only=bool(i.get("reduce_only", False)),
                reason=i.get("reason", ""),
            )
            for i in resp.json()["data"]["intents"]
        ]


class BridgeMarketDataFeed:
    def __init__(
        self,
        base_url: str,
        service_key: str,
        quote_hub: QuoteHub | None = None,
        timeout: float = 10.0,
        transport: httpx.AsyncBaseTransport | None = None,
    ) -> None:
        self._base_url = base_url.rstrip("/")
        self._headers = {"X-Service-Key": service_key}
        self._quote_hub = quote_hub
        self._timeout = timeout
        self._transport = transport

    def _client(self) -> httpx.AsyncClient:
        return create_async_client(
            base_url=self._base_url,
            headers=outbound_trace_headers(self._headers),
            timeout=self._timeout,
            transport=self._transport,
        )

    async def load_context(
        self, user_id: str, account_ref: str, symbol: str, timeframe: str
    ) -> MarketFeedContext:
        try:
            async with self._client() as client:
                candles_resp = await client.get(
                    "/api/v1/mt5-bridge/internal/market/candles",
                    params={
                        "user_id": user_id,
                        "symbol": symbol.upper(),
                        "timeframe": timeframe.upper(),
                        "limit": 500,
                    },
                )
                quotes_resp = await client.get(
                    "/api/v1/mt5-bridge/internal/market/quotes",
                    params={
                        "user_id": user_id,
                        "account_ref": account_ref,
                        "symbol": symbol.upper(),
                    },
                )
        except httpx.HTTPError as exc:
            raise BrokerUnavailable(f"mt5-bridge feed error: {exc}") from exc
        if candles_resp.status_code != 200 or quotes_resp.status_code != 200:
            raise BrokerUnavailable("mt5-bridge returned non-200 on market feed")

        bars = [
            BarData(
                time=_parse_iso(c["time"]),
                open=Decimal(str(c["open"])),
                high=Decimal(str(c["high"])),
                low=Decimal(str(c["low"])),
                close=Decimal(str(c["close"])),
                volume=int(c.get("tick_volume", 0)),
                spread_points=int(c.get("spread_points", 0)),
            )
            for c in candles_resp.json()["data"]["items"]
        ]
        quote_items = quotes_resp.json()["data"]["items"]
        quote: QuoteData | None = None
        if quote_items:
            raw_q = quote_items[0]
            quote = _parse_quote(raw_q)
            if self._quote_hub is not None:
                await self._quote_hub.publish_quotes(
                    user_id,
                    [
                        QuoteSnapshotMsg(
                            account_ref=raw_q["account_ref"],
                            symbol=raw_q["symbol"],
                            bid=float(raw_q["bid"]),
                            ask=float(raw_q["ask"]),
                            spread_points=int(raw_q.get("spread_points", 0)),
                            tick_time=raw_q["tick_time"],
                        )
                    ],
                )
        return MarketFeedContext(bars=bars, quote=quote)


def _parse_quote(raw_q: dict[str, Any]) -> QuoteData:
    tick_size_raw = raw_q.get("tick_size")
    tick_val_raw = raw_q.get("tick_value")
    contract_raw = raw_q.get("contract_size")
    return QuoteData(
        symbol=raw_q["symbol"],
        bid=Decimal(str(raw_q["bid"])),
        ask=Decimal(str(raw_q["ask"])),
        point=Decimal(str(raw_q["point"])),
        volume_min=Decimal(str(raw_q["volume_min"])),
        volume_step=Decimal(str(raw_q["volume_step"])),
        volume_max=Decimal(str(raw_q["volume_max"])),
        tick_time=_parse_iso(raw_q["tick_time"]),
        contract_size=Decimal(str(contract_raw)) if contract_raw is not None else Decimal("100000"),
        tick_size=Decimal(str(tick_size_raw)) if tick_size_raw is not None else None,
        tick_value=Decimal(str(tick_val_raw)) if tick_val_raw is not None else None,
        stops_level=int(raw_q.get("stops_level", 0)),
        freeze_level=int(raw_q.get("freeze_level", 0)),
        market_open=bool(raw_q.get("market_open", True)),
        spread_points=(None if raw_q.get("spread_points") is None else int(raw_q["spread_points"])),
    )


class BacktesterHttpGateway:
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

    async def get_run(self, user_id: str, run_id: str) -> dict[str, Any] | None:
        try:
            async with self._client() as client:
                resp = await client.get(
                    f"/api/v1/backtester/internal/runs/{run_id}",
                    params={"user_id": user_id},
                )
        except httpx.HTTPError as exc:
            raise BrokerUnavailable(f"backtester service unavailable: {exc}") from exc
        if resp.status_code == 404:
            return None
        if resp.status_code != 200:
            raise BrokerUnavailable(f"backtester service HTTP {resp.status_code}")
        return resp.json()["data"]["run"]


class JournalHttpGateway:
    """Service-key outbound adapter to journal internal position-trade lookup."""

    def __init__(
        self,
        base_url: str,
        service_key: str,
        timeout: float = 10.0,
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

    async def get_trade_by_position(
        self, user_id: str, account_ref: str, position_id: str
    ) -> JournalTradeInfo | None:
        try:
            async with self._client() as client:
                resp = await client.get(
                    "/api/v1/journal/internal/trades/by-position",
                    params={
                        "user_id": user_id,
                        "account_ref": account_ref,
                        "position_id": str(position_id),
                    },
                )
        except httpx.HTTPError as exc:
            raise BrokerUnavailable(f"journal service unavailable: {exc}") from exc
        if resp.status_code == 404:
            return None
        if resp.status_code != 200:
            raise BrokerUnavailable(f"journal service HTTP {resp.status_code}")
        raw = resp.json()["data"]["trade"]
        sl_raw = raw.get("stop_loss")
        return JournalTradeInfo(
            position_id=str(raw["position_id"]),
            symbol=str(raw["symbol"]),
            side=str(raw["side"]),
            volume_lots=Decimal(str(raw["volume"])),
            open_time=_parse_iso(raw["open_time"]),
            close_time=_parse_iso(raw["close_time"]),
            open_price=Decimal(str(raw["open_price"])),
            close_price=Decimal(str(raw["close_price"])),
            net_pnl_usd=Decimal(str(raw["net"])),
            commission=Decimal(str(raw.get("commission", 0))),
            swap=Decimal(str(raw.get("swap", 0))),
            stop_loss=None if sl_raw is None else Decimal(str(sl_raw)),
            source=str(raw.get("source", "mt5")),
        )


class Mt5BridgeBrokerGateway:
    def __init__(
        self,
        base_url: str,
        service_key: str,
        timeout: float = 10.0,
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

    async def get_account(self, user_id: str, account_ref: str) -> AccountInfo | None:
        try:
            async with self._client() as client:
                resp = await client.get(
                    f"/api/v1/mt5-bridge/internal/accounts/{account_ref}",
                    params={"user_id": user_id},
                )
        except httpx.HTTPError as exc:
            raise BrokerUnavailable(f"mt5-bridge account lookup error: {exc}") from exc
        if resp.status_code == 404:
            return None
        if resp.status_code != 200:
            raise BrokerUnavailable(f"mt5-bridge account returned HTTP {resp.status_code}")
        acc = resp.json()["data"]["account"]
        hb_raw = acc.get("last_heartbeat")
        return AccountInfo(
            account_ref=acc["account_ref"],
            trade_mode=acc.get("trade_mode"),
            margin_mode=acc.get("margin_mode"),
            balance=Decimal(str(acc["balance"])),
            equity=Decimal(str(acc["equity"])),
            status=acc["status"],
            order_execution_enabled=bool(acc.get("order_execution_enabled", True)),
            allow_real_execution=bool(acc.get("allow_real_execution", False)),
            last_heartbeat_at=_parse_iso(hb_raw) if isinstance(hb_raw, str) else None,
        )

    async def arm_account(self, user_id: str, account_ref: str, armed: bool) -> None:
        try:
            async with self._client() as client:
                resp = await client.post(
                    f"/api/v1/mt5-bridge/internal/accounts/{account_ref}/arm",
                    params={"user_id": user_id},
                    json={"armed": armed},
                )
        except httpx.HTTPError as exc:
            if not armed:
                return
            raise BrokerUnavailable(f"mt5-bridge arm failed: {exc}") from exc
        if resp.status_code >= 500 or (armed and resp.status_code != 200):
            raise BrokerUnavailable(f"mt5-bridge arm returned HTTP {resp.status_code}")

    async def _post_command(self, payload: dict[str, Any]) -> BrokerPlacementResult:
        try:
            async with self._client() as client:
                resp = await client.post("/api/v1/mt5-bridge/commands", json=payload)
        except httpx.ReadTimeout as exc:
            # Fail-closed: NEVER blind-retry an ambiguous write!
            raise BrokerAmbiguousTimeout(
                "ReadTimeout while enqueueing order command to mt5-bridge; manual/auto reconcile required"
            ) from exc
        except httpx.HTTPError as exc:
            raise BrokerUnavailable(f"mt5-bridge command error: {exc}") from exc

        if resp.status_code not in (200, 201):
            raise BrokerUnavailable(f"mt5-bridge command returned HTTP {resp.status_code}")
        cmd = resp.json()["data"]["command"]
        if cmd["status"] == "AMBIGUOUS_TIMEOUT":
            raise BrokerAmbiguousTimeout(cmd.get("message") or "EA reported ambiguous timeout")
        if cmd["status"] == "ACKED_REJECTED":
            raise BrokerUnavailable(f"Broker rejected command: {cmd.get('message', '')}")
        fill_raw = cmd.get("fill_price")
        return BrokerPlacementResult(
            command_id=cmd["command_id"],
            broker_command_id=cmd["id"],
            position_ticket=cmd.get("position_ticket"),
            deal_ticket=cmd.get("deal_ticket"),
            fill_price=Decimal(str(fill_raw)) if fill_raw is not None else None,
            retcode=cmd.get("retcode"),
            message=cmd.get("message", ""),
            status=cmd.get("status", "PENDING"),
        )

    async def get_command(self, user_id: str, command_ref: str) -> BrokerPlacementResult | None:
        try:
            async with self._client() as client:
                resp = await client.get(
                    f"/api/v1/mt5-bridge/commands/{command_ref}",
                    params={"user_id": user_id},
                )
        except httpx.HTTPError as exc:
            raise BrokerUnavailable(f"mt5-bridge command lookup error: {exc}") from exc
        if resp.status_code == 404:
            return None
        if resp.status_code != 200:
            raise BrokerUnavailable(f"mt5-bridge command lookup returned HTTP {resp.status_code}")
        cmd = resp.json()["data"]["command"]
        fill_raw = cmd.get("fill_price")
        return BrokerPlacementResult(
            command_id=cmd["command_id"],
            broker_command_id=cmd["id"],
            position_ticket=cmd.get("position_ticket"),
            deal_ticket=cmd.get("deal_ticket"),
            fill_price=Decimal(str(fill_raw)) if fill_raw is not None else None,
            retcode=cmd.get("retcode"),
            message=cmd.get("message", ""),
            status=cmd["status"],
        )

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
        return await self._post_command(
            {
                "user_id": user_id,
                "account_ref": account_ref,
                "command_id": command_id,
                "deployment_id": deployment_id,
                "action": "OPEN_MARKET",
                "symbol": symbol,
                "side": side,
                "volume_lots": str(volume_lots),
                "sl": None if sl is None else str(sl),
                "tp": None if tp is None else str(tp),
                "magic": magic,
                "comment": f"TB:{command_id[:20]}",
            }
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
        return await self._post_command(
            {
                "user_id": user_id,
                "account_ref": account_ref,
                "command_id": command_id,
                "deployment_id": deployment_id,
                "action": "CLOSE_POSITION",
                "symbol": symbol,
                "position_ticket": position_ticket,
                "volume_lots": str(volume_lots),
                "magic": magic,
                "comment": f"TB:close:{position_ticket}",
            }
        )

    async def modify_sl_tp(
        self,
        *,
        user_id: str,
        account_ref: str,
        command_id: str,
        deployment_id: str,
        position_ticket: int,
        symbol: str,
        sl: Decimal | None,
        tp: Decimal | None,
        magic: int = 3001,
    ) -> BrokerPlacementResult:
        return await self._post_command(
            {
                "user_id": user_id,
                "account_ref": account_ref,
                "command_id": command_id,
                "deployment_id": deployment_id,
                "action": "MODIFY_SL_TP",
                "symbol": symbol,
                "position_ticket": position_ticket,
                "sl": None if sl is None else str(sl),
                "tp": None if tp is None else str(tp),
                "magic": magic,
                "comment": f"TB:mod:{position_ticket}",
            }
        )

    async def flatten_all(
        self,
        *,
        user_id: str,
        account_ref: str,
        command_id: str,
        deployment_id: str,
        symbol: str,
        magic: int,
    ) -> BrokerPlacementResult:
        return await self._post_command(
            {
                "user_id": user_id,
                "account_ref": account_ref,
                "command_id": command_id,
                "deployment_id": deployment_id,
                "action": "FLATTEN_ALL",
                "symbol": symbol,
                "magic": magic,
                "comment": f"TB:flat:{magic}",
            }
        )

    async def fetch_candles(
        self,
        *,
        user_id: str,
        account_ref: str,
        command_id: str,
        deployment_id: str,
        symbol: str,
        timeframe: str,
        start_time: datetime,
        end_time: datetime,
    ) -> BrokerPlacementResult:
        return await self._post_command(
            {
                "user_id": user_id,
                "account_ref": account_ref,
                "command_id": command_id,
                "deployment_id": deployment_id,
                "action": "FETCH_CANDLES",
                "symbol": symbol,
                "timeframe": timeframe.upper(),
                "start_time": start_time.astimezone(UTC).isoformat().replace("+00:00", "Z"),
                "end_time": end_time.astimezone(UTC).isoformat().replace("+00:00", "Z"),
                "ttl_seconds": 180,
            }
        )

    async def list_symbols(self, user_id: str, account_ref: str) -> list[QuoteData]:
        try:
            async with self._client() as client:
                resp = await client.get(
                    "/api/v1/mt5-bridge/internal/market/quotes",
                    params={"user_id": user_id, "account_ref": account_ref},
                )
        except httpx.HTTPError as exc:
            raise BrokerUnavailable(f"mt5-bridge quotes failed: {exc}") from exc
        if resp.status_code != 200:
            raise BrokerUnavailable(f"mt5-bridge quotes returned HTTP {resp.status_code}")
        return [_parse_quote(q) for q in resp.json()["data"]["items"]]

    async def list_open_positions(
        self, user_id: str, account_ref: str, *, magic: int | None = None
    ) -> list[BrokerPositionView]:
        params: dict[str, Any] = {"user_id": user_id}
        if magic is not None:
            params["magic"] = magic
        try:
            async with self._client() as client:
                resp = await client.get(
                    f"/api/v1/mt5-bridge/internal/accounts/{account_ref}/positions",
                    params=params,
                )
        except httpx.HTTPError as exc:
            raise BrokerUnavailable(f"mt5-bridge positions failed: {exc}") from exc
        if resp.status_code != 200:
            raise BrokerUnavailable(f"mt5-bridge positions returned HTTP {resp.status_code}")
        return [
            BrokerPositionView(
                ticket=p["ticket"],
                symbol=p["symbol"],
                side=p["side"],
                volume_lots=Decimal(str(p["volume_lots"])),
                open_price=Decimal(str(p["open_price"])),
                sl=None if p.get("sl") is None else Decimal(str(p["sl"])),
                tp=None if p.get("tp") is None else Decimal(str(p["tp"])),
                profit=Decimal(str(p.get("profit", 0))),
                magic=p.get("magic", 3001),
                comment=p.get("comment", ""),
            )
            for p in resp.json()["data"]["items"]
        ]
