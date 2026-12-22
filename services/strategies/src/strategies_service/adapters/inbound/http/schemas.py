"""HTTP schemas for the strategies service."""

from __future__ import annotations

from datetime import UTC, datetime
from decimal import Decimal
from typing import Any, Literal

from pydantic import AwareDatetime, BaseModel, Field

from strategies_service.application.use_cases.check_promotion_readiness import (
    PromotionGateCheck,
    PromotionReadinessResult,
)
from strategies_service.application.use_cases.export_strategy_version import StrategyConfigExport
from strategies_service.domain.blueprints import (
    BuilderIndicatorCatalogItem,
    BuilderOperatorCatalogItem,
    StarterBlueprint,
)
from strategies_service.domain.dsl import DslValidationIssue, DslValidationResult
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
    kind: Literal["template", "custom_dsl"] = "template"
    template_key: str | None = Field(default=None, max_length=64)
    params: dict[str, Any] = Field(default_factory=dict)
    blueprint_key: str | None = Field(default=None, max_length=64)
    definition: dict[str, Any] | None = None
    description: str | None = Field(default=None, max_length=400)
    notes: str | None = Field(default=None, max_length=400)
    risk_config: dict[str, Any] | None = None
    execution_guards: dict[str, Any] | None = None


class AddVersionIn(BaseModel):
    params: dict[str, Any] = Field(default_factory=dict)
    definition: dict[str, Any] | None = None
    notes: str | None = Field(default=None, max_length=400)
    risk_config: dict[str, Any] | None = None
    execution_guards: dict[str, Any] | None = None


class StrategyOut(BaseModel):
    id: str
    name: str
    kind: str = "template"
    template_key: str | None = None
    blueprint_key: str | None = None
    description: str | None
    active_version: int
    active_version_id: str | None = None
    is_favorite: bool = False
    is_locked: bool = False
    locked_at: datetime | None = None
    locked_reason: str | None = None
    created_at: datetime
    updated_at: datetime

    @classmethod
    def from_domain(cls, strategy: UserStrategy) -> StrategyOut:
        return cls(
            id=strategy.id,
            name=strategy.name,
            kind=strategy.kind,
            template_key=strategy.template_key,
            blueprint_key=strategy.blueprint_key,
            description=strategy.description,
            active_version=strategy.active_version,
            active_version_id=strategy.active_version_id,
            is_favorite=strategy.is_favorite,
            is_locked=strategy.is_locked,
            locked_at=strategy.locked_at,
            locked_reason=strategy.locked_reason,
            created_at=strategy.created_at,
            updated_at=strategy.updated_at,
        )


class SetStrategyFavoriteIn(BaseModel):
    is_favorite: bool


class SetStrategyLockIn(BaseModel):
    is_locked: bool
    reason: str | None = Field(default=None, max_length=240)


class StrategyVersionOut(BaseModel):
    id: str
    strategy_id: str
    version_number: int
    kind: str = "template"
    template_key: str | None = None
    params: dict[str, Any]
    causality_mode: str
    notes: str | None
    created_at: datetime
    risk_config: dict[str, Any] | None = None
    execution_guards: dict[str, Any] | None = None
    definition: dict[str, Any] | None = None
    definition_sha256: str | None = None
    warmup_bars: int = 0
    last_rigor_run_id: str | None = None

    @classmethod
    def from_domain(cls, version: StrategyVersion) -> StrategyVersionOut:
        return cls(
            id=version.id,
            strategy_id=version.strategy_id,
            version_number=version.version_number,
            kind=version.kind,
            template_key=version.template_key,
            params=version.params,
            causality_mode=version.causality_mode,
            notes=version.notes,
            created_at=version.created_at,
            risk_config=version.risk_config,
            execution_guards=version.execution_guards,
            definition=version.definition,
            definition_sha256=version.definition_sha256,
            warmup_bars=version.warmup_bars,
            last_rigor_run_id=version.last_rigor_run_id,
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
    exit_long: bool = False
    exit_short: bool = False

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
            exit_long=sig.exit_long,
            exit_short=sig.exit_short,
        )


class InternalSignalsOut(BaseModel):
    signals: list[CausalSignalOut]


class BuilderIndicatorSpecOut(BaseModel):
    type: str
    label: str
    help_topic_id: str
    params_schema: dict[str, Any]
    outputs: list[str]
    warmup_formula_desc: str

    @classmethod
    def from_domain(cls, item: BuilderIndicatorCatalogItem) -> BuilderIndicatorSpecOut:
        return cls(
            type=item.type,
            label=item.label,
            help_topic_id=item.help_topic_id,
            params_schema=item.params_schema,
            outputs=list(item.outputs),
            warmup_formula_desc=item.warmup_formula_desc,
        )


class BuilderOperatorSpecOut(BaseModel):
    op: str
    label: str
    category: Literal["logical", "comparison", "temporal"]
    help_topic_id: str
    arity: str

    @classmethod
    def from_domain(cls, item: BuilderOperatorCatalogItem) -> BuilderOperatorSpecOut:
        return cls(
            op=item.op,
            label=item.label,
            category=item.category,
            help_topic_id=item.help_topic_id,
            arity=item.arity,
        )


class BuilderLimitsOut(BaseModel):
    max_indicators: int
    max_ast_depth: int
    max_ast_nodes: int
    max_lookback_offset: int


class StarterBlueprintOut(BaseModel):
    key: str
    name: str
    description: str
    market_regime: str
    recommended_symbols: list[str]
    recommended_timeframe: str
    rationale: str
    definition: dict[str, Any]
    risk_config: dict[str, Any]
    execution_guards: dict[str, Any]

    @classmethod
    def from_domain(cls, bp: StarterBlueprint) -> StarterBlueprintOut:
        return cls(
            key=bp.key,
            name=bp.name,
            description=bp.description,
            market_regime=bp.market_regime,
            recommended_symbols=list(bp.recommended_symbols),
            recommended_timeframe=bp.recommended_timeframe,
            rationale=bp.rationale,
            definition=bp.definition,
            risk_config=bp.risk_config,
            execution_guards=bp.execution_guards,
        )


class BuilderCatalogOut(BaseModel):
    indicators: list[BuilderIndicatorSpecOut]
    operators: list[BuilderOperatorSpecOut]
    timeframes: list[str]
    limits: BuilderLimitsOut
    blueprints: list[StarterBlueprintOut]


class ValidateDslIn(BaseModel):
    definition: dict[str, Any]
    risk_config: dict[str, Any] | None = None
    execution_guards: dict[str, Any] | None = None


class DslValidationIssueOut(BaseModel):
    path: str
    code: str
    message: str

    @classmethod
    def from_domain(cls, issue: DslValidationIssue) -> DslValidationIssueOut:
        return cls(path=issue.path, code=issue.code, message=issue.message)


class ValidateDslOut(BaseModel):
    valid: bool
    warmup_bars: int
    definition_sha256: str | None
    node_count: int
    ast_depth: int
    warnings: list[str]
    errors: list[DslValidationIssueOut]
    rule_summary_en: str
    rule_summary_es: str

    @classmethod
    def from_domain(cls, res: DslValidationResult) -> ValidateDslOut:
        return cls(
            valid=res.valid,
            warmup_bars=res.warmup_bars,
            definition_sha256=res.definition_sha256,
            node_count=res.node_count,
            ast_depth=res.ast_depth,
            warnings=list(res.warnings),
            errors=[DslValidationIssueOut.from_domain(e) for e in res.errors],
            rule_summary_en=res.rule_summary_en,
            rule_summary_es=res.rule_summary_es,
        )


class PromotionReadinessIn(BaseModel):
    run_id: str | None = Field(default=None, max_length=128)


class PromotionGateCheckOut(BaseModel):
    key: str
    label: str
    passed: bool
    detail: str

    @classmethod
    def from_domain(cls, c: PromotionGateCheck) -> PromotionGateCheckOut:
        return cls(key=c.key, label=c.label, passed=c.passed, detail=c.detail)


class PromotionReadinessOut(BaseModel):
    strategy_id: str
    version_id: str
    definition_sha256: str | None
    matched_run_id: str | None
    paper_ready: bool
    live_ready: bool
    checks: list[PromotionGateCheckOut]
    blocking_reasons: list[str]

    @classmethod
    def from_domain(cls, res: PromotionReadinessResult) -> PromotionReadinessOut:
        return cls(
            strategy_id=res.strategy_id,
            version_id=res.version_id,
            definition_sha256=res.definition_sha256,
            matched_run_id=res.matched_run_id,
            paper_ready=res.paper_ready,
            live_ready=res.live_ready,
            checks=[PromotionGateCheckOut.from_domain(c) for c in res.checks],
            blocking_reasons=list(res.blocking_reasons),
        )


class ExportStrategyMetaOut(BaseModel):
    id: str
    name: str
    description: str | None
    kind: str
    template_key: str | None
    blueprint_key: str | None


class ExportVersionMetaOut(BaseModel):
    id: str
    version_number: int
    causality_mode: str
    notes: str | None
    params: dict[str, Any]
    definition: dict[str, Any] | None
    definition_sha256: str | None
    warmup_bars: int
    risk_config: dict[str, Any] | None
    execution_guards: dict[str, Any] | None


class StrategyConfigExportOut(BaseModel):
    export_schema_version: int
    exported_at: datetime
    strategy: ExportStrategyMetaOut
    version: ExportVersionMetaOut
    rule_summary_en: str
    rule_summary_es: str

    @classmethod
    def from_domain(cls, exp: StrategyConfigExport) -> StrategyConfigExportOut:
        return cls(
            export_schema_version=exp.export_schema_version,
            exported_at=exp.exported_at,
            strategy=ExportStrategyMetaOut(
                id=exp.strategy_id,
                name=exp.strategy_name,
                description=exp.strategy_description,
                kind=exp.kind,
                template_key=exp.template_key,
                blueprint_key=exp.blueprint_key,
            ),
            version=ExportVersionMetaOut(
                id=exp.version_id,
                version_number=exp.version_number,
                causality_mode=exp.causality_mode,
                notes=exp.notes,
                params=exp.params,
                definition=exp.definition,
                definition_sha256=exp.definition_sha256,
                warmup_bars=exp.warmup_bars,
                risk_config=exp.risk_config,
                execution_guards=exp.execution_guards,
            ),
            rule_summary_en=exp.rule_summary_en,
            rule_summary_es=exp.rule_summary_es,
        )
