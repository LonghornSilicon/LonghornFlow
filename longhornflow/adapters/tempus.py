"""Tempus adapter — signoff STA over SPEF (PLAN.md §5.3, SSV)."""

from __future__ import annotations

from pathlib import Path

from longhornflow.core.models import DbFormat, Direction, ToolFamily
from longhornflow.adapters.base import MetricSpec, StageContext, ToolAdapter

L, H, I = Direction.LOWER_BETTER, Direction.HIGHER_BETTER, Direction.INFORMATIONAL


class TempusAdapter(ToolAdapter):
    name = "tempus"
    tool_family = ToolFamily.STA
    binary = "tempus"
    default_pin = "ssv/251/25.12.000"
    db_format = DbFormat.DEF_ONLY

    specs = [
        MetricSpec("timing.wns", "timing.rpt", r"WNS\s*:\s*(-?[\d.]+)\s*ns",
                   "WNS : {v} ns", "ns", H, "float", 0.118),
        MetricSpec("timing.tns", "timing.rpt", r"TNS\s*:\s*(-?[\d.]+)\s*ns",
                   "TNS : {v} ns", "ns", H, "float", 0.0),
        MetricSpec("timing.whs", "timing.rpt", r"WHS\s*:\s*(-?[\d.]+)\s*ns",
                   "WHS : {v} ns", "ns", H, "float", 0.044),
        MetricSpec("timing.ths", "timing.rpt", r"THS\s*:\s*(-?[\d.]+)\s*ns",
                   "THS : {v} ns", "ns", H, "float", 0.0),
        MetricSpec("timing.failing_endpoints", "timing.rpt", r"Failing endpoints\s*:\s*(\d+)",
                   "Failing endpoints : {v}", "count", L, "int", 0),
        MetricSpec("sta.mcmm_wns", "timing.rpt", r"MCMM WNS\s*:\s*(-?[\d.]+)\s*ns",
                   "MCMM WNS : {v} ns", "ns", H, "float", 0.101),
    ]

    def command(self, ctx: StageContext, script: Path) -> list[str]:
        return [
            self.binary, "-stylus", "-no_gui", "-batch",
            "-files", str(script.relative_to(ctx.rundir)),
            "-log", "logs/tempus",
        ]
