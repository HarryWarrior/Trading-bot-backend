"""SHA-256 hash-chained SessionRecord audit ledger (ai-hedge-fund clean-room pattern)."""

from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any

from execution_service.domain.errors import LedgerTampered

GENESIS_HASH = "GENESIS"


def compute_record_hash(
    *,
    user_id: str,
    deployment_id: str,
    seq: int,
    event_type: str,
    payload: dict[str, Any],
    prev_hash: str,
    created_at: datetime,
) -> str:
    canonical = json.dumps(
        {
            "user_id": user_id,
            "deployment_id": deployment_id,
            "seq": seq,
            "event_type": event_type,
            "payload": payload,
            "prev_hash": prev_hash,
            "created_at": created_at.astimezone(UTC)
            .isoformat(timespec="milliseconds")
            .replace("+00:00", "Z"),
        },
        sort_keys=True,
        separators=(",", ":"),
    )
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


@dataclass(frozen=True)
class SessionRecord:
    id: str
    user_id: str
    deployment_id: str
    seq: int
    event_type: str
    payload: dict[str, Any]
    prev_hash: str
    record_hash: str
    created_at: datetime


def build_session_record(
    *,
    id: str,
    user_id: str,
    deployment_id: str,
    seq: int,
    event_type: str,
    payload: dict[str, Any],
    prev_hash: str,
    created_at: datetime,
) -> SessionRecord:
    rec_hash = compute_record_hash(
        user_id=user_id,
        deployment_id=deployment_id,
        seq=seq,
        event_type=event_type,
        payload=payload,
        prev_hash=prev_hash,
        created_at=created_at,
    )
    return SessionRecord(
        id=id,
        user_id=user_id,
        deployment_id=deployment_id,
        seq=seq,
        event_type=event_type,
        payload=dict(payload),
        prev_hash=prev_hash,
        record_hash=rec_hash,
        created_at=created_at,
    )


def verify_ledger_chain(records: list[SessionRecord]) -> bool:
    expected_prev = GENESIS_HASH
    for idx, rec in enumerate(records, start=1):
        if rec.seq != idx:
            raise LedgerTampered(
                f"Sequence mismatch at record {rec.id}: expected {idx}, got {rec.seq}"
            )
        if rec.prev_hash != expected_prev:
            raise LedgerTampered(f"Broken prev_hash link at seq {rec.seq}")
        expected_hash = compute_record_hash(
            user_id=rec.user_id,
            deployment_id=rec.deployment_id,
            seq=rec.seq,
            event_type=rec.event_type,
            payload=rec.payload,
            prev_hash=rec.prev_hash,
            created_at=rec.created_at,
        )
        if rec.record_hash != expected_hash:
            raise LedgerTampered(f"Hash mismatch at seq {rec.seq}: ledger record modified")
        expected_prev = rec.record_hash
    return True
