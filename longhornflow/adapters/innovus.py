"""Innovus adapter — floorplan → PDN → place → CCOpt CTS → NanoRoute → fill → ECO
(PLAN.md §0.2, §5.3). One adapter, many engines; the recipe picks the commands."""

from __future__ import annotations

from pathlib import Path

from longhornflow.core.models import DbFormat, Direction, ToolFamily
from longhornflow.adapters.base import MetricSpec, StageContext, ToolAdapter

L, H, I = Direction.LOWER_BETTER, Direction.HIGHER_BETTER, Direction.INFORMATIONAL


class InnovusAdapter(ToolAdapter):
    name = "innovus"
    tool_family = ToolFamily.PNR
    binary = "innovus"
    default_pin = "innovus/211/21.18.000"
    db_format = DbFormat.INNOVUS_DB

    specs = [
        # timing (pre-signoff estimates)
        MetricSpec("timing.wns", "timing.rpt", r"WNS\s*:\s*(-?[\d.]+)\s*ns",
                   "WNS : {v} ns", "ns", H, "float", 0.142),
        MetricSpec("timing.whs", "timing.rpt", r"WHS\s*:\s*(-?[\d.]+)\s*ns",
                   "WHS : {v} ns", "ns", H, "float", 0.058),
        # area / utilization
        MetricSpec("area.total", "area.rpt", r"Total area\s*:\s*([\d.]+)",
                   "Total area : {v} um^2", "um2", L, "float", 15234.8),
        MetricSpec("area.cell", "area.rpt", r"Std cell area\s*:\s*([\d.]+)",
                   "Std cell area : {v} um^2", "um2", L, "float", 9876.5),
        MetricSpec("area.macro", "area.rpt", r"Macro area\s*:\s*([\d.]+)",
                   "Macro area : {v} um^2", "um2", I, "float", 0.0),
        MetricSpec("area.util", "area.rpt", r"Core utilization\s*:\s*([\d.]+)",
                   "Core utilization : {v}", "%", I, "float", 0.65),
        # placement
        MetricSpec("place.hpwl", "place.rpt", r"Total half-perimeter wirelength\s*:\s*([\d.]+)",
                   "Total half-perimeter wirelength : {v} um", "um", L, "float", 123456.7),
        MetricSpec("place.density", "place.rpt", r"Placement density\s*:\s*([\d.]+)",
                   "Placement density : {v}", "%", I, "float", 0.68),
        MetricSpec("place.displacement", "place.rpt", r"Average displacement\s*:\s*([\d.]+)",
                   "Average displacement : {v} um", "um", L, "float", 0.42),
        MetricSpec("place.legalized", "place.rpt", r"All instances legalized\s*:\s*(\w+)",
                   "All instances legalized : YES", "", I, "bool", 1),
        # clock tree
        MetricSpec("cts.skew", "cts.rpt", r"Global skew\s*:\s*([\d.]+)\s*ns",
                   "Global skew : {v} ns", "ns", L, "float", 0.032),
        MetricSpec("cts.latency", "cts.rpt", r"Max insertion delay\s*:\s*([\d.]+)\s*ns",
                   "Max insertion delay : {v} ns", "ns", L, "float", 0.35),
        MetricSpec("cts.buffers", "cts.rpt", r"Clock buffers inserted\s*:\s*(\d+)",
                   "Clock buffers inserted : {v}", "count", L, "int", 142),
        MetricSpec("cts.clock_power", "cts.rpt", r"Clock tree power\s*:\s*([\d.]+)\s*mW",
                   "Clock tree power : {v} mW", "mW", L, "float", 1.23),
        # routing / congestion
        MetricSpec("route.overflow_h", "route.rpt", r"Horizontal overflow\s*:\s*([\d.]+)",
                   "Horizontal overflow : {v} %", "%", L, "float", 0.0),
        MetricSpec("route.overflow_v", "route.rpt", r"Vertical overflow\s*:\s*([\d.]+)",
                   "Vertical overflow : {v} %", "%", L, "float", 0.0),
        MetricSpec("route.wirelength", "route.rpt", r"Total wire length\s*:\s*([\d.]+)",
                   "Total wire length : {v} um", "um", L, "float", 234567.8),
        MetricSpec("route.vias", "route.rpt", r"Total via count\s*:\s*(\d+)",
                   "Total via count : {v}", "count", L, "int", 45678),
        MetricSpec("route.drc_count", "route.rpt", r"Verify DRC violations\s*:\s*(\d+)",
                   "Verify DRC violations : {v}", "count", L, "int", 0),
        # antenna / density / early PG
        MetricSpec("antenna.violations", "antenna.rpt", r"Antenna violations\s*:\s*(\d+)",
                   "Antenna violations : {v}", "count", L, "int", 0),
        MetricSpec("density.min", "density.rpt", r"Min metal density\s*:\s*([\d.]+)",
                   "Min metal density : {v}", "%", H, "float", 0.31),
        MetricSpec("density.max", "density.rpt", r"Max metal density\s*:\s*([\d.]+)",
                   "Max metal density : {v}", "%", L, "float", 0.62),
        MetricSpec("ir.static_worst", "power_grid.rpt", r"Worst static IR drop\s*:\s*([\d.]+)\s*mV",
                   "Worst static IR drop : {v} mV", "mV", L, "float", 12.3),
    ]

    def command(self, ctx: StageContext, script: Path) -> list[str]:
        return [
            self.binary, "-stylus", "-no_gui", "-batch",
            "-files", str(script.relative_to(ctx.rundir)),
            "-log", "logs/innovus",
        ]
