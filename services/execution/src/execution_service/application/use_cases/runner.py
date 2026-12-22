"""Autonomous closed-bar execution runner loop with distributed lease locking and LIVE no-auto-resume."""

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
from execution_service.application.use_cases.demo_step import pause_live_siblings_and_disarm
from execution_service.domain.deployment import DeploymentMode
from execution_service.domain.errors import (
    AccountModeMismatch,
    DomainError,
    KillSwitchActive,
    StaleMarketData,
)
from trading_shared.audit import AuditEventDraft, AuditRecorder, NoOpAuditRecorder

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

    async def _pause_live_on_error(self, dep_user_id: str, dep_id: str, exc: Exception) -> None:
        now = self._clock.now()
        latest = await self._store.get_deployment(dep_user_id, dep_id)
        if latest is None:
            return
        reason = str(exc) or exc.__class__.__name__
        paused = replace(
            latest.pause(now),
            requires_manual_resume=True,
            last_error=reason,
            runner_error=reason,
            circuit_breaker=latest.circuit_breaker.record_failure(now),
        )
        await self._store.save_deployment(paused)
        await self._store.append_event(
            record_id=self._ids.new_id(),
            user_id=dep_user_id,
            deployment_id=dep_id,
            event_type="LIVE_CIRCUIT_BREAKER_PAUSED",
            payload={
                "reason": reason,
                "error_type": exc.__class__.__name__,
                "requires_manual_resume": True,
            },
            created_at=now,
        )
        audit_action = (
            "execution.live_mode_violation"
            if isinstance(exc, AccountModeMismatch)
            else "execution.live_circuit_breaker_paused"
        )
        await self._audit.record(
            AuditEventDraft(
                action=audit_action,
                service="execution",
                resource_type="deployment",
                resource_id=dep_id,
                outcome="denied" if isinstance(exc, AccountModeMismatch) else "success",
                actor_role="system",
                user_id=dep_user_id,
                metadata={
                    "deployment_id": dep_id,
                    "account_ref": latest.account_ref,
                    "reason": reason,
                    "requires_manual_resume": True,
                },
            )
        )
        await pause_live_siblings_and_disarm(
            store=self._store,
            broker=self._broker,
            ids=self._ids,
            audit=self._audit,
            user_id=dep_user_id,
            account_ref=latest.account_ref,
            trigger_deployment_id=dep_id,
            reason=f"Sibling deployment {dep_id} paused: {reason}",
            now=now,
            audit_action=audit_action,
        )

    async def run_once(self) -> int:
        """Process one cycle across all active deployments; returns count stepped."""
        active = await self._store.list_active_deployments()
        stepped = 0
        for dep in active:
            if dep.mode == DeploymentMode.LIVE and dep.requires_manual_resume:
                continue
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
                if dep.mode in (DeploymentMode.BROKER_DEMO, DeploymentMode.LIVE):
                    reconciled, mismatches = await self._reconcile.execute(
                        dep.user_id, dep.id, settle_broker_closures=True
                    )
                    if mismatches:
                        continue
                    if reconciled.status != dep.status:
                        continue
                    if reconciled.mode == DeploymentMode.LIVE and reconciled.requires_manual_resume:
                        continue
                await self._step.execute(dep.user_id, dep.id)
                stepped += 1
            except (AccountModeMismatch, KillSwitchActive, StaleMarketData) as exc:
                logger.info("Runner skipped/paused %s: %s", dep.id, exc)
                if dep.mode == DeploymentMode.LIVE and isinstance(exc, AccountModeMismatch):
                    latest = await self._store.get_deployment(dep.user_id, dep.id)
                    if latest is not None and not latest.requires_manual_resume:
                        await self._pause_live_on_error(dep.user_id, dep.id, exc)
            except DomainError as exc:
                logger.warning("Runner domain error for deployment %s: %s", dep.id, exc)
                if dep.mode == DeploymentMode.LIVE:
                    await self._pause_live_on_error(dep.user_id, dep.id, exc)
                else:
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
            except Exception as exc:
                logger.exception("Runner cycle error for deployment %s", dep.id)
                if dep.mode == DeploymentMode.LIVE:
                    await self._pause_live_on_error(dep.user_id, dep.id, exc)
                else:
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
