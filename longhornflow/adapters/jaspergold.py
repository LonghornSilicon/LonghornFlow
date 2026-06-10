"""JasperGold adapter — CDC/RDC structural checks (PLAN.md §5.3, optional front-end stage)."""

from __future__ import annotations

from pathlib import Path

from longhornflow.core.models import DbFormat, Direction, ToolFamily
from longhornflow.adapters.base import MetricSpec, StageContext, ToolAdapter


class JasperGoldAdapter(ToolAdapter):
    name = "jaspergold"
    tool_family = ToolFamily.LINT
    binary = "jg"
    default_pin = "jasper/241/24.12.000"
    db_format = DbFormat.DEF_ONLY

    specs = [
        MetricSpec("cdc.violations", "cdc.rpt", r"CDC violations\s*:\s*(\d+)",
                   "CDC violations : {v}", "count", Direction.LOWER_BETTER, "int", 0),
    ]

    def command(self, ctx: StageContext, script: Path) -> list[str]:
        return [self.binary, "-batch", "-tcl", str(script.relative_to(ctx.rundir))]
