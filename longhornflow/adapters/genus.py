"""Genus adapter — synthesis + RTL lint via HAL (PLAN.md §5.3)."""

from __future__ import annotations

from pathlib import Path

from longhornflow.core.models import DbFormat, Direction, ToolFamily
from longhornflow.adapters.base import MetricSpec, StageContext, ToolAdapter

L, H, I = Direction.LOWER_BETTER, Direction.HIGHER_BETTER, Direction.INFORMATIONAL


class GenusAdapter(ToolAdapter):
    name = "genus"
    tool_family = ToolFamily.SYNTH
    binary = "genus"
    default_pin = "genus/211/21.18.000"
    db_format = DbFormat.GENUS_DB

    specs = [
        MetricSpec("area.cell", "area.rpt",
                   r"Total cell area\s*:\s*([\d.]+)",
                   "Total cell area : {v} um^2", "um2", L, "float", 9876.5),
        MetricSpec("area.instances", "gates.rpt",
                   r"Total instances\s*:\s*(\d+)",
                   "Total instances : {v}", "count", I, "int", 1247),
        MetricSpec("timing.wns", "timing.rpt",
                   r"Worst negative slack\s*:\s*(-?[\d.]+)\s*ns",
                   "Worst negative slack : {v} ns", "ns", H, "float", 0.142),
        MetricSpec("timing.tns", "timing.rpt",
                   r"Total negative slack\s*:\s*(-?[\d.]+)\s*ns",
                   "Total negative slack : {v} ns", "ns", H, "float", 0.0),
        MetricSpec("power.total", "power.rpt",
                   r"Total power\s*:\s*([\d.]+)\s*mW",
                   "Total power : {v} mW", "mW", L, "float", 3.42),
        MetricSpec("power.leakage", "power.rpt",
                   r"Leakage power\s*:\s*([\d.]+)\s*mW",
                   "Leakage power : {v} mW", "mW", L, "float", 0.21),
    ]

    def command(self, ctx: StageContext, script: Path) -> list[str]:
        return [
            self.binary, "-no_gui", "-abort_on_error",
            "-log", "logs/genus",
            "-files", str(script.relative_to(ctx.rundir)),
        ]
