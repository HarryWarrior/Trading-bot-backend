"""HTTP client calling backtester internal rigor summary endpoint."""

from __future__ import annotations

from typing import Any

import httpx

from strategies_service.domain.errors import UpstreamUnavailable
from trading_shared.http_client import create_async_client, outbound_trace_headers


class HttpBacktesterGateway:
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

    async def get_rigor_run_for_version(
        self,
        user_id: str,
        strategy_id: str,
        version_id: str,
        run_id: str | None = None,
    ) -> dict[str, Any] | None:
        params: dict[str, str] = {
            "user_id": user_id,
            "strategy_id": strategy_id,
            "version_id": version_id,
        }
        if run_id is not None:
            params["run_id"] = run_id
        try:
            async with self._client() as client:
                resp = await client.get("/api/v1/backtester/internal/runs/rigor", params=params)
        except httpx.HTTPError as exc:
            raise UpstreamUnavailable(f"backtester service unavailable: {exc}") from exc
        if resp.status_code == 404:
            return None
        if resp.status_code != 200:
            raise UpstreamUnavailable(f"backtester service returned HTTP {resp.status_code}")
        return resp.json().get("data", {}).get("run")
