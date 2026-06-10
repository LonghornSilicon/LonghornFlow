"""Artifact store: run dirs, content-addressed storage, release contract (PLAN.md §8.1).

Layout under `<work_root>/<design>/`:

    <stage>/<run-id>/{scripts,logs,reports,out,checkpoint}/ + STATUS + metrics.json + MANIFEST
    <stage>/latest -> <run-id>
    release/<canonical artifact names> + MANIFEST     (the cross-stage handoff contract)
    cas/sha256/ab/cd/<hash>                            (immutable dedup blobs)

The next stage reads from `release/`, never from a sibling's run dir. The MANIFESTs on disk are
authoritative; the DB is an index over them.
"""

from __future__ import annotations

import json
import shutil
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import yaml

from longhornflow.core.models import ArtifactKind, MetricSet
from longhornflow.core.provenance import file_sha256

# Canonical release filenames per artifact kind (PLAN.md §8.1). `{d}` = design name.
RELEASE_NAMES: dict[ArtifactKind, str] = {
    ArtifactKind.RTL_FILELIST: "{d}.f",
    ArtifactKind.MAPPED_NETLIST: "{d}.mapped.v",
    ArtifactKind.FLOORPLAN_DEF: "{d}.floorplan.def",
    ArtifactKind.PDN_DEF: "{d}.pdn.def",
    ArtifactKind.PLACED_DEF: "{d}.placed.def",
    ArtifactKind.PLACED_NETLIST: "{d}.placed.v",
    ArtifactKind.CTS_DEF: "{d}.cts.def",
    ArtifactKind.ROUTED_DEF: "{d}.routed.def",
    ArtifactKind.ROUTED_NETLIST: "{d}.routed.v",
    ArtifactKind.SPEF: "{d}.routed.spef",
    ArtifactKind.SDC: "{d}.signoff.sdc",
    ArtifactKind.GDS: "{d}.routed.gds",
    ArtifactKind.LEF: "{d}.lef",
    ArtifactKind.UPF: "{d}.upf",
    ArtifactKind.DRC_REPORT: "{d}.drc.rpt",
    ArtifactKind.LVS_REPORT: "{d}.lvs.rpt",
    ArtifactKind.TIMING_REPORT: "{d}.sta.rpt",
    ArtifactKind.IR_MAP: "{d}.ir.rpt",
}


def utc_now() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


class RunStore:
    """Per-design artifact store rooted at `<work_root>/<design>`."""

    def __init__(self, work_root: Path, design: str):
        self.root = Path(work_root) / design
        self.design = design

    # ── paths ──────────────────────────────────────────────────────────────
    @property
    def release_dir(self) -> Path:
        return self.root / "release"

    def release_name(self, kind: ArtifactKind) -> str:
        return RELEASE_NAMES[kind].format(d=self.design)

    def release_path(self, kind: ArtifactKind) -> Path:
        return self.release_dir / self.release_name(kind)

    def stage_rundir(self, stage: str, run_id: str, create: bool = True) -> Path:
        rundir = self.root / stage / run_id
        if create:
            for sub in ("scripts", "logs", "reports", "out", "checkpoint"):
                (rundir / sub).mkdir(parents=True, exist_ok=True)
        return rundir

    def update_latest(self, stage: str, run_id: str) -> None:
        link = self.root / stage / "latest"
        link.unlink(missing_ok=True)
        link.symlink_to(run_id)

    # ── content-addressed store ────────────────────────────────────────────
    def cas_put(self, src: Path) -> tuple[str, Path]:
        """Store a blob by content hash (no-op if present). Returns (sha256, cas path)."""
        sha = file_sha256(src)
        dst = self.root / "cas" / "sha256" / sha[:2] / sha[2:4] / sha
        if not dst.exists():
            dst.parent.mkdir(parents=True, exist_ok=True)
            tmp = dst.with_suffix(".tmp")
            shutil.copy2(src, tmp)
            tmp.rename(dst)
        return sha, dst

    # ── release contract ───────────────────────────────────────────────────
    def publish(self, src: Path, kind: ArtifactKind, record: dict[str, Any]) -> str:
        """CAS the artifact, point `release/<canonical name>` at it, append to MANIFEST."""
        sha, blob = self.cas_put(src)
        rel = self.release_path(kind)
        rel.parent.mkdir(parents=True, exist_ok=True)
        rel.unlink(missing_ok=True)
        rel.symlink_to(blob)
        self.manifest_append(
            self.release_dir / "MANIFEST",
            {
                "artifact": rel.name,
                "kind": kind.value,
                "sha256": sha,
                "bytes": blob.stat().st_size,
                "utc": utc_now(),
                **record,
            },
        )
        return sha

    @staticmethod
    def manifest_append(manifest: Path, record: dict[str, Any]) -> None:
        manifest.parent.mkdir(parents=True, exist_ok=True)
        with open(manifest, "a") as f:
            yaml.safe_dump([record], f, sort_keys=True, default_flow_style=False)

    # ── per-stage finalization ────────────────────────────────────────────
    @staticmethod
    def write_status(rundir: Path, state: str, rc: int | None) -> None:
        (rundir / "STATUS").write_text(f"{state} {utc_now()} rc={'-' if rc is None else rc}\n")

    @staticmethod
    def write_metrics(rundir: Path, metrics: MetricSet) -> None:
        (rundir / "metrics.json").write_text(metrics.model_dump_json(indent=2) + "\n")

    @staticmethod
    def read_metrics(rundir: Path) -> MetricSet | None:
        f = Path(rundir) / "metrics.json"
        if not f.is_file():
            return None
        return MetricSet.model_validate(json.loads(f.read_text()))
