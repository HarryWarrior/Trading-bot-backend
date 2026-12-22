"""Return closed builder catalog: 10 indicators, 10 operators, timeframes, limits, 5 blueprints."""

from __future__ import annotations

from typing import Any

from strategies_service.domain.blueprints import (
    BUILDER_INDICATOR_CATALOG,
    BUILDER_OPERATOR_CATALOG,
    STARTER_BLUEPRINTS,
)
from strategies_service.domain.dsl import (
    MAX_AST_DEPTH,
    MAX_AST_NODES,
    MAX_INDICATORS,
    MAX_LOOKBACK_OFFSET,
    TIMEFRAMES,
)


class GetBuilderCatalog:
    def execute(self) -> dict[str, Any]:
        return {
            "indicators": list(BUILDER_INDICATOR_CATALOG),
            "operators": list(BUILDER_OPERATOR_CATALOG),
            "timeframes": list(TIMEFRAMES),
            "limits": {
                "max_indicators": MAX_INDICATORS,
                "max_ast_depth": MAX_AST_DEPTH,
                "max_ast_nodes": MAX_AST_NODES,
                "max_lookback_offset": MAX_LOOKBACK_OFFSET,
            },
            "blueprints": list(STARTER_BLUEPRINTS),
        }
