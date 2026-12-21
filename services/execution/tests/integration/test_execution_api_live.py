"""Integration tests for Spec 018 live disclaimer, 8-check preflight, cross-account promote-live, and resume-live."""

from __future__ import annotations

import uuid
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from decimal import Decimal

import httpx
import jwt
import pytest
from motor.motor_asyncio import AsyncIOMotorClient
from pymongo import MongoClient

from execution_service.adapters.outbound.mongo_repositories import MongoExecutionStore
from execution_service.domain.deployment import (
    Deployment,
    DeploymentMode,
    DeploymentStatus,
    PendingSettlement,
)
from execution_service.domain.models import (
    AccountInfo,
    BarData,
    MarketFeedContext,
    QuoteData,
)
from execution_service.domain.reconcile import ExpectedPositionView
from execution_service.main import create_app
from execution_service.settings import ExecutionSettings
from trading_shared.audit import AuditEventDraft

MONGO_URL = "mongodb://localhost:27017"
SECRET = "test-secret-key-with-enough-length-0123456789"
SERVICE_KEY = "test-ingest-service-key-with-enough-length-0123456789"
BASE = "/api/v1/execution"


def _auth(user_id: str, *, account_kind: str = "standard") -> dict[str, str]:
    now = datetime.now(UTC)
    claims = {
        "sub": user_id,
        "email": f"{user_id}@mail.com",
        "role": "trader",
        "account_kind": account_kind,
        "iat": now,
        "exp": now + timedelta(minutes=15),
    }
    return {"Authorization": f"Bearer {jwt.encode(claims, SECRET, algorithm='HS256')}"}


class _CaptureAudit:
    def __init__(self) -> None:
        self.events: list[AuditEventDraft] = []

    async def record(self, event: AuditEventDraft) -> None:
        self.events.append(event)


class _StubStrategies:
    def __init__(self) -> None:
        self.paper_ready = True

    async def resolve_version(self, user_id, strategy_id, version_id):
        return {
            "id": version_id or "v1",
            "strategy_id": strategy_id,
            "template_key": "ema_atr_trend",
            "kind": "template",
            "params": {"fast_period": 10},
            "warmup_bars": 20,
        }

    async def check_promotion_readiness(self, user_id, strategy_id, version_id):
        return {
            "paper_ready": self.paper_ready,
            "blocking_reasons": [] if self.paper_ready else ["rigor gate not passed"],
        }

    async def evaluate(self, user_id, strategy_id, version_id, symbol, bars, open_positions):
        return []


class _StubBacktester:
    def __init__(self, *, return_baseline: bool = True) -> None:
        self.return_baseline = return_baseline

    async def get_run(self, user_id, run_id):
        if not self.return_baseline:
            return None
        return {
            "id": run_id,
            "status": "completed",
            "spread_points": 12,
            "slippage_points": 2,
            "metrics": {
                "total_trades": 30,
                "win_rate_pct": 55.0,
                "avg_r": 0.4,
                "expectancy_r": 0.4,
                "profit_factor": 1.6,
                "cagr_pct": 12.0,
                "max_drawdown_pct": 6.0,
            },
        }


class _StubFeed:
    def __init__(self, now: datetime) -> None:
        self._now = now

    async def load_context(self, user_id, account_ref, symbol, timeframe):
        bars = [
            BarData(
                time=self._now - timedelta(hours=i),
                open=Decimal("2600.00"),
                high=Decimal("2605.00"),
                low=Decimal("2595.00"),
                close=Decimal("2600.00"),
            )
            for i in range(40, 0, -1)
        ]
        quote = QuoteData(
            symbol=symbol,
            bid=Decimal("2600.00"),
            ask=Decimal("2600.20"),
            point=Decimal("0.01"),
            volume_min=Decimal("0.01"),
            volume_step=Decimal("0.01"),
            volume_max=Decimal("10.00"),
            tick_time=self._now,
            tick_size=Decimal("0.01"),
            tick_value=Decimal("1.00"),
            contract_size=Decimal("100"),
            market_open=True,
        )
        return MarketFeedContext(bars=bars, quote=quote)


class _StubBroker:
    def __init__(self, now: datetime) -> None:
        self.accounts: dict[str, AccountInfo] = {
            "demo-01": AccountInfo(
                account_ref="demo-01",
                trade_mode="demo",
                margin_mode="hedging",
                balance=Decimal("5000.00"),
                equity=Decimal("5000.00"),
                status="connected",
                order_execution_enabled=True,
                allow_real_execution=False,
                last_heartbeat_at=now,
            ),
            "real-01": AccountInfo(
                account_ref="real-01",
                trade_mode="real",
                margin_mode="hedging",
                balance=Decimal("5000.00"),
                equity=Decimal("5000.00"),
                status="connected",
                order_execution_enabled=True,
                allow_real_execution=True,
                last_heartbeat_at=now,
            ),
        }
        self.armed: list[tuple[str, bool]] = []

    async def get_account(self, user_id, account_ref):
        return self.accounts.get(account_ref)

    async def arm_account(self, user_id, account_ref, armed):
        self.armed.append((account_ref, armed))

    async def list_symbols(self, user_id, account_ref):
        now = datetime.now(UTC)
        sym = "XAUUSD.pro" if account_ref == "real-01" else "XAUUSD"
        return [
            QuoteData(
                symbol=sym,
                bid=Decimal("2600.00"),
                ask=Decimal("2600.20"),
                point=Decimal("0.01"),
                volume_min=Decimal("0.01"),
                volume_step=Decimal("0.01"),
                volume_max=Decimal("10.00"),
                tick_time=now,
                tick_size=Decimal("0.01"),
                tick_value=Decimal("1.00"),
                contract_size=Decimal("100"),
            )
        ]

    async def list_open_positions(self, user_id, account_ref):
        return []

    async def place_market_order(self, **kwargs):
        raise NotImplementedError

    async def close_position(self, **kwargs):
        raise NotImplementedError


@pytest.fixture
async def live_env():
    sync_client = MongoClient(MONGO_URL, serverSelectionTimeoutMS=1000)
    try:
        sync_client.admin.command("ping")
    except Exception:
        sync_client.close()
        pytest.skip("MongoDB is not reachable at localhost:27017")
    db_name = f"test_exec_live_{uuid.uuid4().hex}"
    now = datetime.now(UTC)
    settings = ExecutionSettings(
        _env_file=None,
        environment="test",
        mongodb_url=MONGO_URL,
        database_name=db_name,
        jwt_secret_key=SECRET,
        ingest_service_key=SERVICE_KEY,
        runner_enabled=False,
    )
    motor_client = AsyncIOMotorClient(MONGO_URL, tz_aware=True)
    db = motor_client[db_name]
    store = MongoExecutionStore(db)
    broker = _StubBroker(now)
    strategies = _StubStrategies()
    backtester = _StubBacktester()
    feed = _StubFeed(now)
    audit = _CaptureAudit()
    app = create_app(
        settings,
        store=store,
        strategies=strategies,
        backtester=backtester,
        feed=feed,
        live_broker=broker,
        audit=audit,
    )
    container = app.state.container
    try:
        async with app.router.lifespan_context(app):
            async with httpx.AsyncClient(
                transport=httpx.ASGITransport(app=app), base_url="http://testserver"
            ) as client:
                yield client, container, store, broker, audit, now
    finally:
        motor_client.close()
        sync_client.drop_database(db_name)
        sync_client.close()


@pytest.mark.asyncio
async def test_live_disclaimer_preflight_promote_cross_account_and_resume(live_env) -> None:
    client, container, store, broker, audit, now = live_env
    alice = _auth("alice")
    bob = _auth("bob")
    sandbox = _auth("sandbox-u", account_kind="discovery_sandbox")

    # Sandbox forbidden -> 403
    assert (await client.get(f"{BASE}/live-disclaimer", headers=sandbox)).status_code == 403

    # 1. GET /live-disclaimer
    disc_resp = await client.get(f"{BASE}/live-disclaimer", headers=alice)
    assert disc_resp.status_code == 200
    disc = disc_resp.json()["data"]
    assert disc["version"] == "2026-12-v1"
    assert len(disc["sha256"]) == 64
    assert len(disc["required_clauses"]) == 4
    clause_keys = [c["key"] for c in disc["required_clauses"]]

    # Seed a broker_demo deployment with 2 completed trades matching baseline
    dep = Deployment.create(
        id="dep-demo-ready",
        user_id="alice",
        name="Gold Ready",
        strategy_id="s1",
        strategy_version_id="v1",
        template_key="ema_atr_trend",
        symbol="XAUUSD",
        timeframe="H1",
        account_ref="demo-01",
        mode_target=DeploymentMode.BROKER_DEMO,
        broker_symbol="XAUUSD",
        baseline_backtest_run_id="bt-1",
        min_paper_trades=2,
        now=now,
    )
    dep = replace(
        dep,
        status=DeploymentStatus.DEMO_RUNNING,
        paper_trades_count=2,
        daily_realized_loss_usd=Decimal("120.00"),
        consecutive_losses=2,
        open_positions=(
            ExpectedPositionView(
                position_ticket=101,
                symbol="XAUUSD",
                side="BUY",
                volume_lots=Decimal("0.10"),
            ),
        ),
        pending_settlements=(
            PendingSettlement(
                position_ticket=99, entry_price=Decimal("2600.00"), volume_lots=Decimal("0.10")
            ),
        ),
    )
    await store.create_deployment(dep)
    for i in range(2):
        await store.append_event(
            record_id=f"ev-q-{i}",
            user_id="alice",
            deployment_id=dep.id,
            event_type="ORDER_QUEUED",
            payload={"command_id": f"c-{i}"},
            created_at=now,
        )
        await store.append_event(
            record_id=f"ev-f-{i}",
            user_id="alice",
            deployment_id=dep.id,
            event_type="ORDER_FILLED",
            payload={"command_id": f"c-{i}", "position_ticket": 10 + i},
            created_at=now,
        )
        await store.append_event(
            record_id=f"ev-c-{i}",
            user_id="alice",
            deployment_id=dep.id,
            event_type="POSITION_CLOSED",
            payload={
                "command_id": f"c-{i}",
                "position_ticket": 10 + i,
                "net_pnl_usd": "40.00" if i == 0 else "-40.00",
                "r_multiple": "0.40" if i == 0 else "-0.40",
                "spread_points": "12",
                "slippage_points": "2",
            },
            created_at=now,
        )

    # Cross-tenant live-preflight -> 404
    assert (
        await client.get(f"{BASE}/deployments/{dep.id}/live-preflight", headers=bob)
    ).status_code == 404

    # 2. GET /live-preflight with cross-account target & broker symbol alias -> checks is a list!
    pf_resp = await client.get(
        f"{BASE}/deployments/{dep.id}/live-preflight",
        params={"target_account_ref": "real-01", "target_broker_symbol": "XAUUSD.pro"},
        headers=alice,
    )
    assert pf_resp.status_code == 200
    pf = pf_resp.json()["data"]
    assert pf["ready"] is True
    assert pf["target_account_ref"] == "real-01"
    assert pf["target_broker_symbol"] == "XAUUSD.PRO"
    assert isinstance(pf["checks"], list)
    assert len(pf["checks"]) == 8

    # 3. Missing disclaimer -> 400 RISK_DISCLAIMER_REQUIRED
    base_promote = {
        "expected_trade_mode": "real",
        "target_account_ref": "real-01",
        "target_broker_symbol": "XAUUSD.pro",
        "max_daily_loss_usd": "500.00",
        "max_position_lots": "1.00",
        "max_open_positions": 2,
        "max_consecutive_losses": 4,
        "allowed_symbols": ["XAUUSD.pro", "XAUUSD"],
        "expires_at": (now + timedelta(days=7)).isoformat().replace("+00:00", "Z"),
        "consent_phrase": "LIVE real-01",
    }
    miss_disc = await client.post(
        f"{BASE}/deployments/{dep.id}/promote-live", json=base_promote, headers=alice
    )
    assert miss_disc.status_code == 400
    assert miss_disc.json()["error"]["code"] == "RISK_DISCLAIMER_REQUIRED"

    # 4. Stale hash -> 409 DISCLAIMER_VERSION_MISMATCH
    stale_disc = await client.post(
        f"{BASE}/deployments/{dep.id}/promote-live",
        json={
            **base_promote,
            "disclaimer_acceptance": {
                "disclaimer_version": disc["version"],
                "disclaimer_sha256": "f" * 64,
                "accepted_clauses": clause_keys,
                "acknowledged_account_ref": "real-01",
            },
        },
        headers=alice,
    )
    assert stale_disc.status_code == 409
    assert stale_disc.json()["error"]["code"] == "DISCLAIMER_VERSION_MISMATCH"

    # 5. Locked EA -> 409 LIVE_PREFLIGHT_FAILED
    broker.accounts["real-01"] = replace(broker.accounts["real-01"], allow_real_execution=False)
    valid_disc = {
        "disclaimer_version": disc["version"],
        "disclaimer_sha256": disc["sha256"],
        "accepted_clauses": clause_keys,
        "acknowledged_account_ref": "real-01",
    }
    locked_resp = await client.post(
        f"{BASE}/deployments/{dep.id}/promote-live",
        json={**base_promote, "disclaimer_acceptance": valid_disc},
        headers=alice,
    )
    assert locked_resp.status_code == 409
    assert locked_resp.json()["error"]["code"] == "LIVE_PREFLIGHT_FAILED"

    # Unlock EA and promote successfully!
    broker.accounts["real-01"] = replace(broker.accounts["real-01"], allow_real_execution=True)
    ok_resp = await client.post(
        f"{BASE}/deployments/{dep.id}/promote-live",
        json={**base_promote, "disclaimer_acceptance": valid_disc},
        headers=alice,
    )
    assert ok_resp.status_code == 200
    out_dep = ok_resp.json()["data"]["deployment"]
    assert out_dep["mode"] == "live"
    assert out_dep["status"] == "live_running"
    assert out_dep["source_demo_account_ref"] == "demo-01"
    assert out_dep["account_ref"] == "real-01"
    assert out_dep["broker_symbol"] == "XAUUSD.PRO"
    assert out_dep["magic_number"] == dep.magic_number
    assert out_dep["open_positions"] == []
    assert out_dep["pending_commands"] == []
    assert out_dep["pending_settlements"] == []
    assert out_dep["daily_realized_loss_usd"] == 0.0
    assert out_dep["consecutive_losses"] == 0
    assert out_dep["allow_min_lot_floor_override"] is False
    assert out_dep["requires_manual_resume"] is False
    assert out_dep["live_disclaimer_version"] == "2026-12-v1"
    assert out_dep["live_disclaimer_accepted_at"] is not None
    assert out_dep["live_max_consecutive_losses"] == 4

    # Immutable DisclaimerAcceptance persisted + audit emitted
    acceptances = await store.list_disclaimer_acceptances("alice", dep.id)
    assert len(acceptances) == 1
    assert acceptances[0].disclaimer_sha256 == disc["sha256"]
    assert acceptances[0].acknowledged_account_ref == "real-01"
    assert any(e.action == "execution.live_disclaimer_accepted" for e in audit.events)

    # 6. Pause -> manual resume-live -> cross-tenant 404
    pause_resp = await client.post(f"{BASE}/deployments/{dep.id}/pause", headers=alice)
    assert pause_resp.status_code == 200
    assert pause_resp.json()["data"]["deployment"]["requires_manual_resume"] is True

    assert (
        await client.post(f"{BASE}/deployments/{dep.id}/resume-live", headers=bob)
    ).status_code == 404
    resume_resp = await client.post(f"{BASE}/deployments/{dep.id}/resume-live", headers=alice)
    assert resume_resp.status_code == 200
    resumed = resume_resp.json()["data"]["deployment"]
    assert resumed["status"] == "live_running"
    assert resumed["requires_manual_resume"] is False
    assert any(e.action == "execution.live_resumed" for e in audit.events)
