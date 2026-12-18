"""HTTP schemas for the strategies service."""

from __future__ import annotations

from datetime import UTC, datetime
from decimal import Decimal
from typing import Any

from pydantic import AwareDatetime, BaseModel, Field

from strategies_service.domain.models import (
    Bar,
    CausalSignal,
    OpenPositionView,
    OrderIntent,
    Side,
    StrategyTemplate,
    StrategyVersion,
    UserStrategy,
)


class TemplateOut(BaseModel):
    key: str
    name: str
    description: str
    default_params: dict[str, Any]
    param_schema: dict[str, Any]
    supported_timeframes: list[str]
    market_regime: str = "trend"
    recommended_risk_config: dict[str, Any] | None = None

    @classmethod
    def from_domain(cls, tpl: StrategyTemplate) -> TemplateOut:
        return cls(
            key=tpl.key,
            name=tpl.name,
            description=tpl.description,
            default_params=tpl.default_params,
            param_schema=tpl.param_schema,
            supported_timeframes=list(tpl.supported_timeframes),
            market_regime=tpl.market_regime,
            recommended_risk_config=(
                dict(tpl.recommended_risk_config) if tpl.recommended_risk_config else None
            ),
        )


class CatalogOut(BaseModel):
    items: list[TemplateOut]


class CreateStrategyIn(BaseModel):
    name: str = Field(min_length=1, max_length=120)
    template_key: str = Field(min_length=1, max_length=64)
    params: dict[str, Any] = Field(default_factory=dict)
    description: str | None = Field(default=None, max_length=400)
    notes: str | None = Field(default=None, max_length=400)
    risk_config: dict[str, Any] | None = None
    execution_guards: dict[str, Any] | None = None


class AddVersionIn(BaseModel):
    params: dict[str, Any] = Field(default_factory=dict)
    notes: str | None = Field(default=None, max_length=400)
    risk_config: dict[str, Any] | None = None
    execution_guards: dict[str, Any] | None = None


class StrategyOut(BaseModel):
    id: str
    name: str
    template_key: str
    description: str | None
    active_version: int
    created_at: datetime
    updated_at: datetime

    @classmethod
    def from_domain(cls, strategy: UserStrategy) -> StrategyOut:
        return cls(
            id=strategy.id,
            name=strategy.name,
            template_key=strategy.template_key,
            description=strategy.description,
            active_version=strategy.active_version,
            created_at=strategy.created_at,
            updated_at=strategy.updated_at,
        )


class StrategyVersionOut(BaseModel):
    id: str
    strategy_id: str
    version_number: int
    template_key: str
    params: dict[str, Any]
    causality_mode: str
    notes: str | None
    created_at: datetime
    risk_config: dict[str, Any] | None = None
    execution_guards: dict[str, Any] | None = None

    @classmethod
    def from_domain(cls, version: StrategyVersion) -> StrategyVersionOut:
        return cls(
            id=version.id,
            strategy_id=version.strategy_id,
            version_number=version.version_number,
            template_key=version.template_key,
            params=version.params,
            causality_mode=version.causality_mode,
            notes=version.notes,
            created_at=version.created_at,
            risk_config=version.risk_config,
            execution_guards=version.execution_guards,
        )


class StrategyCreatedOut(BaseModel):
    strategy: StrategyOut
    version: StrategyVersionOut


class StrategyDetailOut(BaseModel):
    strategy: StrategyOut
    versions: list[StrategyVersionOut]


class VersionEnvelope(BaseModel):
    version: StrategyVersionOut


class BarIn(BaseModel):
    time: AwareDatetime
    open: Decimal
    high: Decimal
    low: Decimal
    close: Decimal
    volume: int = Field(default=0, ge=0)
    spread_points: int = Field(default=0, ge=0)

    def to_domain(self) -> Bar:
        return Bar(
            time=self.time.astimezone(UTC),
            open=self.open,
            high=self.high,
            low=self.low,
            close=self.close,
            volume=self.volume,
            spread_points=self.spread_points,
        )


class OpenPositionIn(BaseModel):
    ticket: int = Field(ge=1)
    symbol: str = Field(min_length=1, max_length=32)
    side: Side
    volume_lots: Decimal = Field(gt=0)
    open_price: Decimal = Field(gt=0)
    sl: Decimal | None = None
    tp: Decimal | None = None

    def to_domain(self) -> OpenPositionView:
        return OpenPositionView(
            ticket=self.ticket,
            symbol=self.symbol,
            side=self.side,
            volume_lots=self.volume_lots,
            open_price=self.open_price,
            sl=self.sl,
            tp=self.tp,
        )


class EvaluateIn(BaseModel):
    symbol: str = Field(min_length=1, max_length=32)
    bars: list[BarIn] = Field(min_length=1, max_length=5000)
    open_positions: list[OpenPositionIn] = Field(default_factory=list)


class OrderIntentOut(BaseModel):
    intent_id: str
    symbol: str
    action: str
    side: str
    volume_lots: str
    sl: str | None
    tp: str | None
    position_ticket: int | None
    reduce_only: bool
    reason: str
    context: dict[str, str]

    @classmethod
    def from_domain(cls, intent: OrderIntent) -> OrderIntentOut:
        return cls(
            intent_id=intent.intent_id,
            symbol=intent.symbol,
            action=intent.action.value,
            side=intent.side.value,
            volume_lots=str(intent.volume_lots),
            sl=None if intent.sl is None else str(intent.sl),
            tp=None if intent.tp is None else str(intent.tp),
            position_ticket=intent.position_ticket,
            reduce_only=intent.reduce_only,
            reason=intent.reason,
            context=intent.context,
        )


class EvaluateOut(BaseModel):
    intents: list[OrderIntentOut]


class InternalEvaluateIn(EvaluateIn):
    user_id: str = Field(min_length=1)
    strategy_id: str = Field(min_length=1)
    version_id: str = Field(min_length=1)


class InternalSignalsIn(BaseModel):
    user_id: str = Field(min_length=1)
    strategy_id: str = Field(min_length=1)
    version_id: str = Field(min_length=1)
    bars: list[BarIn] = Field(min_length=1, max_length=100_000)
    params_override: dict[str, Any] | None = None


class CausalSignalOut(BaseModel):
    bar_index: int
    time: datetime
    desired_side: str | None
    volume_lots: str
    sl_distance: str | None
    tp_distance: str | None
    reason: str
    context: dict[str, str]

    @classmethod
    def from_domain(cls, sig: CausalSignal) -> CausalSignalOut:
        return cls(
            bar_index=sig.bar_index,
            time=sig.time,
            desired_side=None if sig.desired_side is None else sig.desired_side.value,
            volume_lots=str(sig.volume_lots),
            sl_distance=None if sig.sl_distance is None else str(sig.sl_distance),
            tp_distance=None if sig.tp_distance is None else str(sig.tp_distance),
            reason=sig.reason,
            context=sig.context,
        )


class InternalSignalsOut(BaseModel):
    signals: list[CausalSignalOut]
