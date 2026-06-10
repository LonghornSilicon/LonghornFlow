"""Voltus adapter — power-grid IR drop + EM analysis (PLAN.md §5.3, SSV)."""

from __future__ import annotations

from pathlib import Path

from longhornflow.core.models import DbFormat, Direction, ToolFamily
from longhornflow.adapters.base import MetricSpec, StageContext, ToolAdapter

L = Direction.LOWER_BETTER


class VoltusAdapter(ToolAdapter):
    name = "voltus"
    tool_family = ToolFamily.POWER
    binary = "voltus"
    default_pin = "ssv/251/25.12.000"
    db_format = DbFormat.DEF_ONLY

    specs = [
        MetricSpec("ir.static_worst", "ir.rpt", r"Worst static IR drop\s*:\s*([\d.]+)\s*mV",
                   "Worst static IR drop : {v} mV", "mV", L, "float", 12.3),
        MetricSpec("ir.dynamic_worst", "ir.rpt", r"Worst dynamic IR drop\s*:\s*([\d.]+)\s*mV",
                   "Worst dynamic IR drop : {v} mV", "mV", L, "float", 28.4),
        MetricSpec("em.violations", "em.rpt", r"EM violations\s*:\s*(\d+)",
                   "EM violations : {v}", "count", L, "int", 0),
        MetricSpec("power.total", "power.rpt", r"Total power\s*:\s*([\d.]+)\s*mW",
                   "Total power : {v} mW", "mW", L, "float", 3.51),
    ]

    def command(self, ctx: StageContext, script: Path) -> list[str]:
        return [
            self.binary, "-no_gui", "-batch",
            "-files", str(script.relative_to(ctx.rundir)),
            "-log", "logs/voltus",
        ]
