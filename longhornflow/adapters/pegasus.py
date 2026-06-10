"""Pegasus adapter — signoff DRC / LVS / GDS merge+fill for tapeout (PLAN.md §5.3)."""

from __future__ import annotations

from pathlib import Path

from longhornflow.core.models import DbFormat, Direction, ToolFamily
from longhornflow.adapters.base import MetricSpec, StageContext, ToolAdapter

L, H = Direction.LOWER_BETTER, Direction.HIGHER_BETTER


class PegasusAdapter(ToolAdapter):
    name = "pegasus"
    tool_family = ToolFamily.PV
    binary = "pegasus"
    default_pin = "pegasus/232/23.24.000"
    db_format = DbFormat.DEF_ONLY

    specs = [
        MetricSpec("drc.violations", "drc.rpt", r"Total DRC results\s*:\s*(\d+)",
                   "Total DRC results : {v}", "count", L, "int", 0),
        MetricSpec("lvs.clean", "lvs.rpt", r"LVS comparison result\s*:\s*(\w+)",
                   "LVS comparison result : CORRECT", "", H, "bool", 1),
    ]

    def command(self, ctx: StageContext, script: Path) -> list[str]:
        mode = {"drc": "-drc", "lvs": "-lvs", "tapeout": "-merge"}.get(ctx.stage, "-drc")
        return [
            self.binary, mode,
            "-rsf", str(script.relative_to(ctx.rundir)),
            "-log_dir", "logs",
        ]
