"""Adapter parsers — verify the canonical-summary contract holds for real-tool output.

Each adapter's `parse_metrics` reads a single canonical summary file the recipe writes (so the
parser is the same code path for real-tool and mock runs). These tests fabricate that file with
realistic content and confirm every required canonical key is extracted.
"""

from __future__ import annotations

from pathlib import Path

from longhornflow.adapters import GenusAdapter, InnovusAdapter


def _stage_rundir(tmp_path: Path) -> Path:
    rd = tmp_path / "rundir"
    (rd / "reports").mkdir(parents=True)
    return rd


def test_genus_parser_reads_canonical_summary(tmp_path: Path):
    rd = _stage_rundir(tmp_path)
    (rd / "reports" / "synth.summary").write_text(
        # Layout produced by recipes/genus/synth.tcl.j2 — keep formats in sync if either changes.
        "Total cell area : 12345.6 um^2\n"
        "Total instances : 1842\n"
        "Worst negative slack : -0.0420 ns\n"
        "Total negative slack : -0.1280 ns\n"
        "Total power : 2.3400 mW\n"
        "Leakage power : 0.1100 mW\n"
    )
    metrics = GenusAdapter().parse_metrics(rd)
    v = {k: m.value for k, m in metrics.values.items()}
    assert v["area.cell"] == 12345.6
    assert v["area.instances"] == 1842
    assert v["timing.wns"] == -0.042
    assert v["timing.tns"] == -0.128
    assert v["power.total"] == 2.34
    assert v["power.leakage"] == 0.11


def test_genus_parser_tolerates_missing_lines(tmp_path: Path):
    """A property rename in a future Genus release loses one metric — never the run.

    The recipe's `catch {}` skips a failing summary line; the parser must accept that and still
    return whatever lines did make it.
    """
    rd = _stage_rundir(tmp_path)
    (rd / "reports" / "synth.summary").write_text(
        "Total cell area : 9876.5 um^2\n"
        "Total instances : 1247\n"
        # power lines deliberately absent
    )
    metrics = GenusAdapter().parse_metrics(rd)
    keys = set(metrics.values)
    assert "area.cell" in keys
    assert "area.instances" in keys
    assert "power.total" not in keys


def test_genus_parser_handles_missing_summary_file(tmp_path: Path):
    """A crash before the summary block leaves the file absent — parser returns empty, not raises."""
    rd = _stage_rundir(tmp_path)  # no synth.summary
    metrics = GenusAdapter().parse_metrics(rd)
    assert metrics.values == {}


def test_innovus_parser_reads_per_stage_reports(tmp_path: Path):
    rd = _stage_rundir(tmp_path)
    # Innovus distributes canonical lines across per-engine .rpt files (PLAN.md §11.2).
    (rd / "reports" / "timing.rpt").write_text(
        "WNS : 0.1420 ns\nWHS : 0.0580 ns\n"
    )
    (rd / "reports" / "area.rpt").write_text(
        "Total area : 15234.8 um^2\n"
        "Std cell area : 9876.5 um^2\n"
        "Macro area : 0.0 um^2\n"
        "Core utilization : 0.7100\n"
    )
    (rd / "reports" / "place.rpt").write_text(
        "Total half-perimeter wirelength : 1828374.6 um\n"
        "Placement density : 0.7100\n"
        "Average displacement : 0.4200 um\n"
        "All instances legalized : YES\n"
    )
    (rd / "reports" / "route.rpt").write_text(
        "Verify DRC violations : 0\n"
        "Total wire length : 234567.8 um\n"
        "Total via count : 45678\n"
    )
    metrics = InnovusAdapter().parse_metrics(rd)
    v = {k: m.value for k, m in metrics.values.items()}
    assert v["timing.wns"] == 0.142
    assert v["timing.whs"] == 0.058
    assert v["area.util"] == 0.71
    assert v["place.hpwl"] == 1828374.6
    assert v["place.legalized"] is True
    assert v["route.drc_count"] == 0
