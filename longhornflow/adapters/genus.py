"""Genus adapter — synthesis + RTL lint via HAL (PLAN.md §5.3).

Drives Cadence Genus in the Stylus Common UI. Every canonical metric is parsed from a single
`synth.summary` file the recipe writes — same source of truth for the real tool and the mock
harness. Each summary line is `catch`-guarded inside the Tcl so a property rename in a future
Genus release loses one metric instead of failing the whole synthesis run.
"""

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

    # Single canonical summary file → robust across Genus versions and across mock/real runs.
    # Lines come from `puts $fh ...` blocks the synth recipe wraps in `catch {}`.
    specs = [
        MetricSpec("area.cell", "synth.summary",
                   r"Total cell area\s*:\s*([\d.]+)",
                   "Total cell area : {v} um^2", "um2", L, "float", 9876.5),
        MetricSpec("area.instances", "synth.summary",
                   r"Total instances\s*:\s*(\d+)",
                   "Total instances : {v}", "count", I, "int", 1247),
        MetricSpec("timing.wns", "synth.summary",
                   r"Worst negative slack\s*:\s*(-?[\d.]+)\s*ns",
                   "Worst negative slack : {v} ns", "ns", H, "float", 0.142),
        MetricSpec("timing.tns", "synth.summary",
                   r"Total negative slack\s*:\s*(-?[\d.]+)\s*ns",
                   "Total negative slack : {v} ns", "ns", H, "float", 0.0),
        MetricSpec("power.total", "synth.summary",
                   r"Total power\s*:\s*([\d.]+)\s*mW",
                   "Total power : {v} mW", "mW", L, "float", 3.42),
        MetricSpec("power.leakage", "synth.summary",
                   r"Leakage power\s*:\s*([\d.]+)\s*mW",
                   "Leakage power : {v} mW", "mW", L, "float", 0.21),
    ]

    def command(self, ctx: StageContext, script: Path) -> list[str]:
        # `-stylus` forces the Stylus Common UI (locked-in syntax across versions);
        # `-abort_on_error` fails the run on the first hard error rather than racing on;
        # `-log` makes Genus write its native log to a known location for our log capture.
        return [
            self.binary, "-stylus", "-no_gui", "-abort_on_error",
            "-log", "logs/genus",
            "-files", str(script.relative_to(ctx.rundir)),
        ]
