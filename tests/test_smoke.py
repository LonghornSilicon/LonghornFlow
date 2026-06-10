"""End-to-end smoke test: a full mock rtl2gds run on the bundled example design.

Runs the whole flow in an isolated temp workspace with no Cadence tools installed, so every engine
executes as an explicit mock. Asserts the run passes, the GDS is published to the release contract,
per-stage canonical QoR is emitted, and a second identical run is served from the incremental cache.

This is the one-command confidence check after pulling the repo on a fresh machine:

    pip install -e ".[dev]" && pytest
"""

from __future__ import annotations

import shutil
from pathlib import Path

import pytest

from longhornflow.sdk import Project, RunRequest

REPO_ROOT = Path(__file__).resolve().parent.parent
# Project data directories the resolver/manager read from the workspace.
PROJECT_DIRS = ("flows", "recipes", "tech", "designs", "profiles", "site")
DESIGN = "example_core"


@pytest.fixture()
def workspace(tmp_path: Path) -> Path:
    """An isolated copy of the project's data dirs, so the test never touches the real work area."""
    for name in PROJECT_DIRS:
        src = REPO_ROOT / name
        if not src.is_dir():
            pytest.skip(f"missing project dir: {src}")
        shutil.copytree(src, tmp_path / name)
    return tmp_path


def _run(workspace: Path):
    lines: list[str] = []
    project = Project.open(workspace, site="local")
    handle = project.design(DESIGN).run(RunRequest(), console=lines.append)
    return handle, lines


def test_full_mock_rtl2gds_run(workspace: Path):
    handle, _ = _run(workspace)

    # 1. The run passes end to end.
    assert handle.exit_code == 0, f"run exited {handle.exit_code} ({handle.state})"
    assert handle.state.value == "passed"

    # 2. The GDS lands in the release contract.
    gds = handle.work_root / DESIGN / "release" / f"{DESIGN}.routed.gds"
    assert gds.exists(), f"GDS not published: {gds}"

    # 3. Canonical per-stage QoR is emitted (the platform's first-class promise).
    assert handle.metric("synth", "area.cell") is not None
    assert handle.metric("cts", "cts.skew") is not None
    assert handle.metric("detail_route", "timing.wns") is not None


def test_incremental_cache_hits_on_rerun(workspace: Path):
    first, _ = _run(workspace)
    assert first.exit_code == 0

    # A second identical run must be served from the content-hash cache, not re-executed.
    _, lines = _run(workspace)
    cache_hits = [ln for ln in lines if "[CACHE]" in ln]
    assert cache_hits, "expected at least one [CACHE] hit on an identical re-run"
