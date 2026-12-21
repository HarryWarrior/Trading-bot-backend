"""Canonical versioned bilingual legal risk disclaimer for real-money LIVE execution."""

from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass
from datetime import datetime

from execution_service.domain.errors import (
    DisclaimerVersionMismatch,
    MandateRejected,
    RiskDisclaimerRequired,
)

LIVE_RISK_DISCLAIMER_VERSION = "2026-12-v1"

REQUIRED_DISCLAIMER_CLAUSE_KEYS: tuple[str, ...] = (
    "capital_loss_risk",
    "algorithmic_execution_risk",
    "broker_slippage_connectivity_risk",
    "manual_supervision_responsibility",
)


@dataclass(frozen=True)
class DisclaimerClause:
    key: str
    label_en: str
    label_es: str


@dataclass(frozen=True)
class LiveRiskDisclaimer:
    version: str
    sha256: str
    title_en: str
    title_es: str
    body_en: str
    body_es: str
    required_clauses: tuple[DisclaimerClause, ...]


@dataclass(frozen=True)
class DisclaimerAcceptanceInput:
    disclaimer_version: str
    disclaimer_sha256: str
    accepted_clauses: tuple[str, ...]
    acknowledged_account_ref: str


@dataclass(frozen=True)
class DisclaimerAcceptance:
    id: str
    user_id: str
    deployment_id: str
    disclaimer_version: str
    disclaimer_sha256: str
    accepted_clauses: tuple[str, ...]
    acknowledged_account_ref: str
    consent_phrase: str
    accepted_at: datetime


_CANONICAL_TITLE_EN = "Real-Money Automated Trading Risk Disclosure"
_CANONICAL_TITLE_ES = "Divulgacion de Riesgos de Trading Automatizado con Dinero Real"

_CANONICAL_BODY_EN = (
    "Enabling LIVE execution authorizes this deployment to submit real-money orders to your "
    "connected MetaTrader 5 account. Leveraged CFDs, FX, and commodities carry a high risk of "
    "rapid and total capital loss. Historical backtests, sim_paper runs, and broker_demo results "
    "do not guarantee future live performance. Automated software can experience bugs, latency, "
    "requotes, slippage, spread widening, partial fills, platform disconnects, or broker outages. "
    "You remain solely responsible for monitoring open positions, account margin, risk limits, "
    "and invoking the kill switch (HALT) whenever market or system conditions warrant intervention."
)

_CANONICAL_BODY_ES = (
    "Habilitar la ejecucion LIVE autoriza a este despliegue a enviar ordenes con dinero real a su "
    "cuenta MetaTrader 5 conectada. Los CFDs apalancados, divisas y materias primas conllevan un "
    "alto riesgo de perdida rapida y total del capital. Los backtests historicos, ejecuciones "
    "sim_paper y resultados en broker_demo no garantizan rendimientos futuros en real. El software "
    "automatizado puede experimentar fallos, latencia, recotizaciones, deslizamiento (slippage), "
    "ampliacion de spreads, ejecuciones parciales, desconexiones o caidas del broker. Usted sigue "
    "siendo el unico responsable de supervisar las posiciones abiertas, el margen, los limites de "
    "riesgo y activar el interruptor de emergencia (HALT) cuando las condiciones lo requieran."
)

_CANONICAL_CLAUSES: tuple[DisclaimerClause, ...] = (
    DisclaimerClause(
        key="capital_loss_risk",
        label_en=(
            "I understand leveraged real-money trading can result in rapid loss of all capital, "
            "and past backtest or demo results do not guarantee future performance."
        ),
        label_es=(
            "Comprendo que el trading apalancado con dinero real puede provocar la perdida rapida "
            "de todo el capital y que los resultados pasados o en demo no garantizan ganancias futuras."
        ),
    ),
    DisclaimerClause(
        key="algorithmic_execution_risk",
        label_en=(
            "I accept the operational risks of automated order generation, including software "
            "defects, unexpected market regimes, and unintended position sizing."
        ),
        label_es=(
            "Acepto los riesgos operativos de la generacion automatizada de ordenes, incluidos "
            "errores de software, regimenes de mercado inesperados y tamano de posicion."
        ),
    ),
    DisclaimerClause(
        key="broker_slippage_connectivity_risk",
        label_en=(
            "I understand broker slippage, spread widening, requotes, partial fills, VPS/EA "
            "disconnects, and broker outages may cause losses beyond configured stop levels."
        ),
        label_es=(
            "Comprendo que el slippage, ampliacion de spreads, recotizaciones, ejecuciones "
            "parciales, desconexiones del VPS/EA o caidas del broker pueden superar el stop loss."
        ),
    ),
    DisclaimerClause(
        key="manual_supervision_responsibility",
        label_en=(
            "I remain solely responsible for monitoring my live account, margin levels, and "
            "manually activating HALT or resuming execution after any safety pause."
        ),
        label_es=(
            "Sigo siendo el unico responsable de supervisar mi cuenta real, los niveles de margen "
            "y activar manualmente HALT o reanudar la ejecucion tras cualquier pausa de seguridad."
        ),
    ),
)


def compute_disclaimer_sha256(
    *,
    version: str,
    title_en: str,
    title_es: str,
    body_en: str,
    body_es: str,
    required_clauses: tuple[DisclaimerClause, ...],
) -> str:
    """Compute deterministic SHA-256 hex digest over canonical disclaimer content."""
    payload = {
        "version": version,
        "title_en": title_en,
        "title_es": title_es,
        "body_en": body_en,
        "body_es": body_es,
        "required_clauses": [
            {"key": c.key, "label_en": c.label_en, "label_es": c.label_es} for c in required_clauses
        ],
    }
    encoded = json.dumps(payload, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode(
        "utf-8"
    )
    return hashlib.sha256(encoded).hexdigest()


def get_canonical_live_disclaimer() -> LiveRiskDisclaimer:
    """Return the canonical immutable bilingual legal risk disclaimer."""
    digest = compute_disclaimer_sha256(
        version=LIVE_RISK_DISCLAIMER_VERSION,
        title_en=_CANONICAL_TITLE_EN,
        title_es=_CANONICAL_TITLE_ES,
        body_en=_CANONICAL_BODY_EN,
        body_es=_CANONICAL_BODY_ES,
        required_clauses=_CANONICAL_CLAUSES,
    )
    return LiveRiskDisclaimer(
        version=LIVE_RISK_DISCLAIMER_VERSION,
        sha256=digest,
        title_en=_CANONICAL_TITLE_EN,
        title_es=_CANONICAL_TITLE_ES,
        body_en=_CANONICAL_BODY_EN,
        body_es=_CANONICAL_BODY_ES,
        required_clauses=_CANONICAL_CLAUSES,
    )


def validate_disclaimer_acceptance(
    *,
    acceptance_id: str,
    user_id: str,
    deployment_id: str,
    target_account_ref: str,
    consent_phrase: str,
    disclaimer_input: DisclaimerAcceptanceInput | None,
    now: datetime,
) -> DisclaimerAcceptance:
    """Validate legal disclaimer acceptance and consent phrase for real-money promotion."""
    clean_account = target_account_ref.strip()
    if disclaimer_input is None:
        raise RiskDisclaimerRequired(
            "Explicit acceptance of the canonical real-money risk disclaimer is required"
        )

    canonical = get_canonical_live_disclaimer()
    accepted_set = {c.strip() for c in disclaimer_input.accepted_clauses if c.strip()}
    missing = [k for k in REQUIRED_DISCLAIMER_CLAUSE_KEYS if k not in accepted_set]
    if missing:
        raise RiskDisclaimerRequired(
            f"All required risk disclaimer clauses must be accepted; missing: {', '.join(missing)}"
        )

    ack_account = disclaimer_input.acknowledged_account_ref.strip()
    if ack_account != clean_account:
        raise RiskDisclaimerRequired(
            f"acknowledged_account_ref {ack_account!r} must match target account {clean_account!r}"
        )

    if disclaimer_input.disclaimer_version.strip() != canonical.version:
        raise DisclaimerVersionMismatch(
            f"Disclaimer version {disclaimer_input.disclaimer_version!r} does not match "
            f"current version {canonical.version!r}; please reload and re-accept"
        )

    if disclaimer_input.disclaimer_sha256.strip().lower() != canonical.sha256.lower():
        raise DisclaimerVersionMismatch(
            "Disclaimer SHA-256 digest does not match canonical disclosure; "
            "please reload and re-accept"
        )

    cleaned_consent = consent_phrase.strip()
    expected_consent = f"LIVE {clean_account}"
    if cleaned_consent.lower() != expected_consent.lower():
        raise MandateRejected(
            f"Real-money promotion requires consent phrase matching '{expected_consent}'"
        )

    return DisclaimerAcceptance(
        id=acceptance_id,
        user_id=user_id,
        deployment_id=deployment_id,
        disclaimer_version=canonical.version,
        disclaimer_sha256=canonical.sha256,
        accepted_clauses=REQUIRED_DISCLAIMER_CLAUSE_KEYS,
        acknowledged_account_ref=clean_account,
        consent_phrase=cleaned_consent,
        accepted_at=now,
    )
