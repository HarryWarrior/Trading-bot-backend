"""HTTP contract tests for Spec 020 /api/v1/backtester/batches endpoints."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from decimal import Decimal
from typing import Any

import httpx
import jwt
import pytest

from backtester_service.adapters.outbound.memory_repositories import (
    InMemoryBacktestBatchRepository,
    InMemoryBacktestBenchmarkRepository,
    InMemoryBacktestRepository,
    InMemoryBacktestTradeRepository,
    InMemoryCandleRepository,
)
from backtester_service.domain.models import Bar, CausalSignal
from backtester_service.main import create_app
from backtester_service.settings import BacktesterSettings

SECRET = "test-secret-key-with-enough-length-0123456789"
SERVICE_KEY = "test-service-key-with-enough-length-0123456789"
BASE = "/api/v1/backtester"


def _auth(user_id: str = "alice") -> dict[str, str]:
    now = datetime.now(UTC)
    claims = {
        "sub": user_id,
        "email": f"{user_id}@mail.com",
        "role": "user",
        "iat": now,
        "exp": now + timedelta(minutes=15),
    }
    return {"Authorization": f"Bearer {jwt.encode(claims, SECRET, algorithm='HS256')}"}


class _StubStrategies:
    async def resolve_version(self, user_id: str, strategy_id: str, version_id: str | None):
        return {
            "id": version_id or "ver-1",
            "strategy_id": strategy_id,
            "strategy_name": "London Breakout",
            "template_key": "ema_atr_trend",
            "kind": "template",
            "params": {"fast_period": 5, "slow_period": 12},
        }

    async def compute_signals(
        self,
        user_id: str,
        strategy_id: str,
        version_id: str,
        bars: list[Bar],
        params_override: dict[str, Any] | None = None,
    ) -> list[CausalSignal]:
        return [
            CausalSignal(
                bar_index=i,
                time=b.time,
                desired_side="BUY" if i % 10 == 1 else None,
                volume_lots=Decimal("0.10"),
                sl_distance=Decimal("0.0040"),
                tp_distance=Decimal("0.0060"),
            )
            for i, b in enumerate(bars)
        ]


class _StubMarketSource:
    async def load_candles(
        self, user_id: str, symbol: str, timeframe: str, *, start=None, end=None
    ):
        return []

    async def list_stored_symbols(self, user_id: str):
        return []

    async def request_candles(self, *args, **kwargs):
        raise RuntimeError("bridge offline")

    async def get_sync_status(self, user_id: str, command_id: str):
        return {"command_id": command_id, "status": "failed", "message": "offline"}


def _seed_bars(start_price: Decimal, count: int = 80) -> list[Bar]:
    t0 = datetime(2026, 2, 1, 0, 0, tzinfo=UTC)
    bars: list[Bar] = []
    price = start_price
    for i in range(count):
        step = Decimal("0.0010") if (i // 8) % 2 == 0 else Decimal("-0.0006")
        o = price
        c = max(Decimal("0.5000"), price + step)
        bars.append(
            Bar(
                time=t0 + timedelta(minutes=15 * i),
                open=o,
                high=max(o, c) + Decimal("0.0004"),
                low=min(o, c) - Decimal("0.0004"),
                close=c,
                volume=120,
            )
        )
        price = c
    return bars


@pytest.mark.asyncio
async def test_batches_http_lifecycle_validation_and_tenant_isolation() -> None:
    settings = BacktesterSettings(
        jwt_secret_key=SECRET,
        ingest_service_key=SERVICE_KEY,
        batch_max_concurrency=2,
    )
    candles = InMemoryCandleRepository()
    await candles.upsert_candles("alice", "EURUSD", "M15", _seed_bars(Decimal("1.1000")))
    await candles.upsert_candles("alice", "XAUUSD", "M15", _seed_bars(Decimal("2050.00")))

    app = create_app(
        settings,
        runs=InMemoryBacktestRepository(),
        candles=candles,
        trades_repo=InMemoryBacktestTradeRepository(),
        benchmarks_repo=InMemoryBacktestBenchmarkRepository(),
        batches_repo=InMemoryBacktestBatchRepository(),
        strategies=_StubStrategies(),
        market_source=_StubMarketSource(),
    )

    async with httpx.AsyncClient(app=app, base_url="http://test") as client:
        # 1. Validation: 0 symbols -> 422
        bad = await client.post(
            f"{BASE}/batches",
            headers=_auth("alice"),
            json={
                "strategy_id": "strat-1",
                "symbols": [],
                "timeframe": "M15",
                "initial_balance": "10000",
            },
        )
        assert bad.status_code == 422

        # 2. Create & run_sync multi-market batch with 2 ready + 1 missing symbol
        resp = await client.post(
            f"{BASE}/batches",
            headers=_auth("alice"),
            json={
                "strategy_id": "strat-1",
                "strategy_version_id": "ver-1",
                "symbols": ["EURUSD", "XAUUSD", "NAS100"],
                "timeframe": "M15",
                "initial_balance": "10000",
                "run_sync": True,
                "per_symbol_specs": {
                    "EURUSD": {"pip_size": 0.0001, "contract_size": 100000},
                },
            },
        )
        assert resp.status_code == 201, resp.text
        body = resp.json()["data"]["batch"]
        batch_id = body["id"]
        assert body["status"] == "partial_failed"
        assert body["aggregate"]["total_symbols"] == 3
        assert body["aggregate"]["completed_symbols"] == 2
        assert body["aggregate"]["failed_symbols"] == 1
        assert len(body["aggregate"]["symbol_curves"]) == 2
        assert len(body["aggregate"]["composite_curve"]) > 0

        # 3. GET batch detail
        detail = await client.get(f"{BASE}/batches/{batch_id}", headers=_auth("alice"))
        assert detail.status_code == 200
        assert detail.json()["data"]["batch"]["id"] == batch_id

        # 4. Cross-tenant isolation -> 404
        other = await client.get(f"{BASE}/batches/{batch_id}", headers=_auth("bob"))
        assert other.status_code == 404

        # 5. Favorite toggle & paginated list
        fav = await client.patch(
            f"{BASE}/batches/{batch_id}/favorite",
            headers=_auth("alice"),
            json={"is_favorite": True},
        )
        assert fav.status_code == 200
        assert fav.json()["data"]["batch"]["is_favorite"] is True

        listed = await client.get(
            f"{BASE}/batches",
            headers=_auth("alice"),
            params={"favorites_only": "true", "strategy_id": "strat-1"},
        )
        assert listed.status_code == 200
        items = listed.json()["data"]["items"]
        assert len(items) == 1
        assert items[0]["id"] == batch_id
        assert items[0]["passed_symbols"] is not None
