"""In-memory ExecutionStore for fast deterministic unit testing."""

from __future__ import annotations

from datetime import datetime, timedelta
from typing import Any

from execution_service.domain.deployment import Deployment, DeploymentStatus
from execution_service.domain.disclaimer import DisclaimerAcceptance
from execution_service.domain.kill_switch import KillSwitchState
from execution_service.domain.ledger import GENESIS_HASH, SessionRecord, build_session_record
from execution_service.domain.mandate import Mandate


class InMemoryExecutionStore:
    def __init__(self) -> None:
        self.deployments: dict[str, Deployment] = {}
        self.mandates: dict[str, Mandate] = {}
        self.events: dict[tuple[str, str], list[SessionRecord]] = {}
        self.kill_switches: dict[str, KillSwitchState] = {}
        self.disclaimer_acceptances: list[DisclaimerAcceptance] = []

    async def create_deployment(self, deployment: Deployment) -> None:
        self.deployments[deployment.id] = deployment

    async def save_deployment(self, deployment: Deployment) -> None:
        self.deployments[deployment.id] = deployment

    async def get_deployment(self, user_id: str, deployment_id: str) -> Deployment | None:
        dep = self.deployments.get(deployment_id)
        return dep if dep is not None and dep.user_id == user_id else None

    async def list_deployments(self, user_id: str) -> list[Deployment]:
        mine = [d for d in self.deployments.values() if d.user_id == user_id]
        mine.sort(key=lambda d: d.created_at or datetime.min, reverse=True)
        return mine

    async def list_active_deployments(self) -> list[Deployment]:
        active = {DeploymentStatus.DEMO_RUNNING, DeploymentStatus.LIVE_RUNNING}
        return [d for d in self.deployments.values() if d.status in active]

    async def save_mandate(self, mandate: Mandate) -> None:
        self.mandates[mandate.id] = mandate

    async def get_mandate(self, user_id: str, mandate_id: str) -> Mandate | None:
        m = self.mandates.get(mandate_id)
        return m if m is not None and m.user_id == user_id else None

    async def append_event(
        self,
        *,
        record_id: str,
        user_id: str,
        deployment_id: str,
        event_type: str,
        payload: dict[str, Any],
        created_at: datetime,
    ) -> SessionRecord:
        key = (user_id, deployment_id)
        chain = self.events.setdefault(key, [])
        seq = len(chain) + 1
        prev_hash = chain[-1].record_hash if chain else GENESIS_HASH
        rec = build_session_record(
            id=record_id,
            user_id=user_id,
            deployment_id=deployment_id,
            seq=seq,
            event_type=event_type,
            payload=payload,
            prev_hash=prev_hash,
            created_at=created_at,
        )
        chain.append(rec)
        return rec

    async def list_events(self, user_id: str, deployment_id: str) -> list[SessionRecord]:
        return list(self.events.get((user_id, deployment_id), []))

    async def get_kill_switch(self, user_id: str) -> KillSwitchState | None:
        return self.kill_switches.get(user_id)

    async def save_kill_switch(self, state: KillSwitchState) -> None:
        self.kill_switches[state.user_id] = state

    async def save_disclaimer_acceptance(self, acceptance: DisclaimerAcceptance) -> None:
        self.disclaimer_acceptances.append(acceptance)

    async def list_disclaimer_acceptances(
        self, user_id: str, deployment_id: str
    ) -> list[DisclaimerAcceptance]:
        return [
            a
            for a in self.disclaimer_acceptances
            if a.user_id == user_id and a.deployment_id == deployment_id
        ]


class InMemoryLeaseRepository:
    def __init__(self) -> None:
        self._leases: dict[str, tuple[str, datetime]] = {}

    async def try_acquire(self, key: str, owner_id: str, ttl_seconds: int, now: datetime) -> bool:
        existing = self._leases.get(key)
        if existing is not None:
            cur_owner, exp = existing
            if cur_owner != owner_id and exp > now:
                return False
        self._leases[key] = (owner_id, now + timedelta(seconds=ttl_seconds))
        return True

    async def release(self, key: str, owner_id: str) -> None:
        existing = self._leases.get(key)
        if existing is not None and existing[0] == owner_id:
            self._leases.pop(key, None)
