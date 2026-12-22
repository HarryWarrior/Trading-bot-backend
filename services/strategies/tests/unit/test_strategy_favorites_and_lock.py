"""Unit tests for strategy favorites, approval lock (409), and export round-trip."""

from __future__ import annotations

from datetime import UTC, datetime

import pytest

from strategies_service.adapters.inbound.http.schemas import StrategyConfigExportOut
from strategies_service.adapters.outbound.memory_strategy_repository import (
    InMemoryStrategyRepository,
)
from strategies_service.application.use_cases.add_version import AddStrategyVersion
from strategies_service.application.use_cases.create_strategy import CreateStrategy
from strategies_service.application.use_cases.export_strategy_version import ExportStrategyVersion
from strategies_service.application.use_cases.list_strategies import ListStrategies
from strategies_service.application.use_cases.update_strategy_flags import (
    SetStrategyFavorite,
    SetStrategyLock,
)
from strategies_service.domain.blueprints import get_blueprint
from strategies_service.domain.errors import StrategyLocked, StrategyNotFound
from trading_shared.envelope import PageParams


class _FixedClock:
    def now(self) -> datetime:
        return datetime(2026, 12, 21, 18, 0, tzinfo=UTC)


class _SeqIds:
    def __init__(self) -> None:
        self._n = 0

    def new_id(self) -> str:
        self._n += 1
        return f"id-{self._n}"


@pytest.mark.asyncio
async def test_favorite_and_lock_enforce_409_and_404_isolation() -> None:
    repo = InMemoryStrategyRepository()
    clock = _FixedClock()
    ids = _SeqIds()
    create = CreateStrategy(repo, clock, ids)
    add_ver = AddStrategyVersion(repo, clock, ids)
    set_fav = SetStrategyFavorite(repo, clock)
    set_lock = SetStrategyLock(repo, clock)
    list_uc = ListStrategies(repo)

    strat, _ = await create.execute(
        "user-a",
        name="Gold Winner",
        kind="template",
        template_key="london_ny_breakout_rr",
        params={"point": 0.01, "target_rr": 2.5},
        risk_config={"sl_mode": "atr_multiple", "sl_atr_mult": 1.5, "risk_pct": 0.75},
    )
    other, _ = await create.execute(
        "user-a",
        name="Draft Strategy",
        kind="template",
        template_key="ema_atr_trend",
        params={},
    )

    assert strat.is_favorite is False
    assert strat.is_locked is False

    fav = await set_fav.execute("user-a", strat.id, is_favorite=True)
    assert fav.is_favorite is True

    fav_rows, fav_total = await list_uc.execute("user-a", PageParams(), favorites_only=True)
    assert fav_total == 1
    assert [r.id for r in fav_rows] == [strat.id]

    locked = await set_lock.execute(
        "user-a", strat.id, is_locked=True, reason="Approved +18.5% EA, 4/4 WF"
    )
    assert locked.is_locked is True
    assert locked.locked_at == clock.now()
    assert locked.locked_reason == "Approved +18.5% EA, 4/4 WF"

    locked_rows, locked_total = await list_uc.execute("user-a", PageParams(), locked_only=True)
    assert locked_total == 1
    assert [r.id for r in locked_rows] == [strat.id]

    # Attempting to add a version to a locked strategy fails with 409 STRATEGY_LOCKED
    with pytest.raises(StrategyLocked) as exc_info:
        await add_ver.execute("user-a", strategy_id=strat.id, params={"point": 0.01})
    assert exc_info.value.http_status == 409
    assert exc_info.value.code == "STRATEGY_LOCKED"

    # Cross-tenant operations return 404 NOT_FOUND
    with pytest.raises(StrategyNotFound):
        await set_fav.execute("user-b", strat.id, is_favorite=False)
    with pytest.raises(StrategyNotFound):
        await set_lock.execute("user-b", strat.id, is_locked=False)

    # Unlocked strategies remain editable
    v2_other = await add_ver.execute("user-a", strategy_id=other.id, params={"fast_period": 10})
    assert v2_other.version_number == 2

    # Unlocking restores editing
    unlocked = await set_lock.execute("user-a", strat.id, is_locked=False)
    assert unlocked.is_locked is False
    assert unlocked.locked_at is None
    assert unlocked.locked_reason is None
    v2 = await add_ver.execute("user-a", strategy_id=strat.id, params={"point": 0.01})
    assert v2.version_number == 2


@pytest.mark.asyncio
async def test_export_includes_full_payload_for_template_and_custom_dsl() -> None:
    repo = InMemoryStrategyRepository()
    clock = _FixedClock()
    ids = _SeqIds()
    create = CreateStrategy(repo, clock, ids)
    export = ExportStrategyVersion(repo, clock)

    tpl_s, tpl_v = await create.execute(
        "user-a",
        name="London Breakout Gold",
        kind="template",
        template_key="london_ny_breakout_rr",
        params={"point": 0.01, "target_rr": 3.0},
        risk_config={
            "sl_mode": "atr_multiple",
            "sl_atr_mult": 1.75,
            "tp_mode": "rr_multiple",
            "target_rr": 3.0,
            "sizing_mode": "risk_pct_equity",
            "risk_pct": 0.75,
            "be_trigger_r": 1.5,
            "be_offset_pips": 0.0,
            "trail_mode": "atr",
            "trail_atr_mult": 2.5,
        },
        execution_guards={"max_spread_to_sl_ratio": 0.15},
    )
    tpl_exp = StrategyConfigExportOut.from_domain(
        await export.execute("user-a", strategy_id=tpl_s.id, version_id=tpl_v.id)
    ).model_dump(mode="json")
    assert tpl_exp["strategy"]["kind"] == "template"
    assert tpl_exp["strategy"]["template_key"] == "london_ny_breakout_rr"
    assert tpl_exp["version"]["params"]["point"] == 0.01
    assert tpl_exp["version"]["risk_config"]["risk_pct"] == 0.75
    assert tpl_exp["version"]["execution_guards"]["max_spread_to_sl_ratio"] == 0.15

    bp = get_blueprint("smc_bos_fvg_pullback")
    dsl_s, dsl_v = await create.execute(
        "user-a",
        name="SMC Gold Champion",
        kind="custom_dsl",
        blueprint_key=bp.key,
        definition=bp.definition,
        risk_config=bp.risk_config,
        execution_guards=bp.execution_guards,
    )
    dsl_exp = StrategyConfigExportOut.from_domain(
        await export.execute("user-a", strategy_id=dsl_s.id, version_id=dsl_v.id)
    ).model_dump(mode="json")
    assert dsl_exp["strategy"]["kind"] == "custom_dsl"
    assert dsl_exp["version"]["definition"] is not None
    assert dsl_exp["version"]["definition_sha256"]
    assert dsl_exp["version"]["risk_config"] is not None
    assert dsl_exp["version"]["execution_guards"] is not None
