"""Autonomous closed-bar execution runner loop with distributed lease locking."""

from __future__ import annotations

import asyncio
import contextlib
import logging
from dataclasses import replace

from execution_service.application.ports.execution_ports import (
    BrokerGateway,
    Clock,
    ExecutionStore,
    IdGenerator,
    LeaseRepository,
)
from execution_service.application.use_cases.coordinator import (
    ReconcileDeployment,
    StepDeployment,
)
from execution_service.domain.deployment import DeploymentMode
from execution_service.domain.errors import (
    AccountModeMismatch,
    KillSwitchActive,
    StaleMarketData,
)
from trading_shared.audit import AuditRecorder, NoOpAuditRecorder

logger = logging.getLogger(__name__)


class ExecutionRunnerLoop:
    """Background worker iterating DEMO_RUNNING and LIVE_RUNNING deployments."""

    def __init__(
        self,
        *,
        store: ExecutionStore,
        leases: LeaseRepository,
        step_deployment: StepDeployment,
        reconcile_deployment: ReconcileDeployment,
        broker: BrokerGateway,
        clock: Clock,
        ids: IdGenerator,
        audit: AuditRecorder | None = None,
        owner_id: str | None = None,
        tick_seconds: float = 10.0,
        lease_ttl_seconds: int = 25,
    ) -> None:
        self._store = store
        self._leases = leases
        self._step = step_deployment
        self._reconcile = reconcile_deployment
        self._broker = broker
        self._clock = clock
        self._ids = ids
        self._audit = audit or NoOpAuditRecorder()
        self._owner_id = owner_id or f"runner-{ids.new_id()[:8]}"
        self._tick_seconds = tick_seconds
        self._lease_ttl_seconds = lease_ttl_seconds
        self._task: asyncio.Task[None] | None = None
        self._stop_event = asyncio.Event()

    async def run_once(self) -> int:
        """Process one cycle across all active deployments; returns count stepped."""
        active = await self._store.list_active_deployments()
        stepped = 0
        for dep in active:
            now = self._clock.now()
            ks = await self._store.get_kill_switch(dep.user_id)
            if ks is not None and ks.active:
                continue
            lease_key = f"dep:{dep.id}"
            acquired = await self._leases.try_acquire(
                lease_key, self._owner_id, self._lease_ttl_seconds, now
            )
            if not acquired:
                continue
            try:
                if dep.mode == DeploymentMode.BROKER_DEMO:
                    reconciled, mismatches = await self._reconcile.execute(
                        dep.user_id, dep.id, settle_broker_closures=True
                    )
                    if mismatches:
                        continue
                    if reconciled.status != dep.status:
                        continue
                await self._step.execute(dep.user_id, dep.id)
                stepped += 1
            except (AccountModeMismatch, KillSwitchActive, StaleMarketData) as exc:
                logger.info("Runner skipped/paused %s: %s", dep.id, exc)
            except Exception as exc:
                logger.exception("Runner cycle error for deployment %s", dep.id)
                latest = await self._store.get_deployment(dep.user_id, dep.id)
                if latest is not None:
                    await self._store.save_deployment(
                        replace(
                            latest,
                            runner_error=str(exc),
                            circuit_breaker=latest.circuit_breaker.record_failure(
                                self._clock.now()
                            ),
                            updated_at=self._clock.now(),
                        )
                    )
            finally:
                await self._leases.release(lease_key, self._owner_id)
        return stepped

    def start(self) -> None:
        if self._task is not None and not self._task.done():
            return
        self._stop_event.clear()
        self._task = asyncio.create_task(self._loop(), name="execution-runner-loop")

    async def stop(self) -> None:
        self._stop_event.set()
        if self._task is not None:
            self._task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await self._task
            self._task = None

    async def _loop(self) -> None:
        while not self._stop_event.is_set():
            try:
                await self.run_once()
            except Exception:
                logger.exception("ExecutionRunnerLoop top-level iteration error")
            try:
                await asyncio.wait_for(self._stop_event.wait(), timeout=self._tick_seconds)
            except TimeoutError:
                continue
