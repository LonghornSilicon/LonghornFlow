"""Quantus adapter — QRC parasitic extraction → SPEF (PLAN.md §5.3)."""

from __future__ import annotations

from pathlib import Path

from longhornflow.core.models import DbFormat, Direction, ToolFamily
from longhornflow.adapters.base import MetricSpec, StageContext, ToolAdapter


class QuantusAdapter(ToolAdapter):
    name = "quantus"
    tool_family = ToolFamily.EXTRACT
    binary = "quantus"
    default_pin = "ssv/251/25.12.000"
    db_format = DbFormat.DEF_ONLY

    specs = [
        MetricSpec("route.wirelength", "extract.rpt",
                   r"Total extracted net length\s*:\s*([\d.]+)",
                   "Total extracted net length : {v} um", "um",
                   Direction.LOWER_BETTER, "float", 234567.8),
        MetricSpec("extract.nets", "extract.rpt",
                   r"Nets extracted\s*:\s*(\d+)",
                   "Nets extracted : {v}", "count",
                   Direction.INFORMATIONAL, "int", 1582),
    ]

    def command(self, ctx: StageContext, script: Path) -> list[str]:
        return [self.binary, "-cmd", str(script.relative_to(ctx.rundir))]
