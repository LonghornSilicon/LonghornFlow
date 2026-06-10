"""Python SDK (PLAN.md §12.3).

A thin, object-returning facade over the control plane. The CLI is a shim over this SDK — every
CLI capability is reachable programmatically.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable

from longhornflow.core.config import ConfigResolver, ProjectPaths, ResolvedConfig
from longhornflow.core.flow import FlowCompiler, FlowGraph
from longhornflow.core.tech import discover_techs, load_tech
from longhornflow.core.models import MetricSet, Technology


@dataclass
class RunRequest:
    """A request to run a contiguous stage range for a design (PLAN.md §10.2)."""

    from_: str | None = None
    to: str | None = None
    only: str | None = None  # --stage
    resume: str | None = None
    checkpoint: str | None = None
    profile: str | None = None
    adapter: str | None = None
    scenarios: list[str] = field(default_factory=list)
    overrides: list[str] = field(default_factory=list)
    label: str | None = None
    dry_run: bool = False


@dataclass
class ExecutionPlan:
    """The compiled, range-selected plan for a request (the dry-run product)."""

    design: str
    flow: str
    config_hash: str
    targets: list[str]
    waves: list[list[str]]
    graph: FlowGraph
    cfg: ResolvedConfig


class Design:
    """A design handle bound to a project."""

    def __init__(self, project: "Project", name: str):
        self.project = project
        self.name = name

    def resolve(self, req: RunRequest | None = None) -> ResolvedConfig:
        req = req or RunRequest()
        return self.project.resolver.resolve(
            self.name, profile=req.profile, overrides=req.overrides
        )

    def plan(self, req: RunRequest) -> ExecutionPlan:
        cfg = self.resolve(req)
        graph = FlowCompiler().compile(cfg, adapter_override=req.adapter)
        only = req.only or req.resume  # resume targets a single entry point in M0 planning
        targets = sorted(graph.select_range(req.from_, req.to, only))
        waves = graph.waves(set(targets))
        return ExecutionPlan(
            design=self.name,
            flow=cfg.flow.name,
            config_hash=cfg.config_hash,
            targets=targets,
            waves=waves,
            graph=graph,
            cfg=cfg,
        )

    def run(self, req: RunRequest, console: Callable[[str], None] | None = None) -> "RunHandle":
        """Execute a stage range (PLAN.md §12.3). Returns a handle exposing per-stage QoR."""
        from longhornflow.core.manager import FlowManager
        from longhornflow.store.db import open_db

        plan = self.plan(req)
        db = open_db(self.project.db_path)
        try:
            outcome = FlowManager(plan, self.project.workspace, db, console=console).execute(
                label=req.label
            )
        finally:
            db.close()
        return RunHandle(outcome)

    def stage(self, name: str, **kw) -> "RunHandle":
        return self.run(RunRequest(only=name, **kw))

    def resume(self, name: str, **kw) -> "RunHandle":
        return self.run(RunRequest(resume=name, **kw))


class RunHandle:
    """Result of a `Design.run()`: run state + per-stage canonical QoR (PLAN.md §12.3)."""

    def __init__(self, outcome):
        self._outcome = outcome
        self.run_id = outcome.run.run_id
        self.state = outcome.run.state
        self.exit_code = outcome.exit_code
        self.work_root = outcome.work_root

    def metrics(self, stage: str) -> MetricSet:
        from longhornflow.store.artifacts import RunStore

        store = RunStore(self.work_root, self._outcome.run.design)
        rundir = store.stage_rundir(stage, self.run_id, create=False)
        ms = store.read_metrics(rundir)
        if ms is None:  # stage was CACHED this run — read through `latest`
            link = store.root / stage / "latest"
            ms = store.read_metrics(link.resolve()) if link.exists() else None
        return ms or MetricSet()

    def metric(self, stage: str, key: str):
        m = self.metrics(stage).get(key)
        return None if m is None else m.value


class Project:
    """The entry point: a workspace + site binding over the control plane."""

    def __init__(self, workspace: Path, site: str = "local"):
        self.workspace = Path(workspace).resolve()
        self.site = site
        self.paths = ProjectPaths(self.workspace)
        self.resolver = ConfigResolver(self.workspace, site=site)

    @classmethod
    def open(cls, workspace: str | Path = ".", site: str = "local") -> "Project":
        return cls(Path(workspace), site=site)

    # ── discovery ─────────────────────────────────────────────────────────
    def designs(self) -> list[str]:
        return self.paths.list_designs()

    def techs(self) -> list[str]:
        return sorted(discover_techs(self.paths.tech_dir))

    def tech(self, name: str) -> Technology:
        return load_tech(self.paths.tech_dir, name)

    def design(self, name: str) -> Design:
        return Design(self, name)

    @property
    def db_path(self) -> Path:
        return self.workspace / ".lhsflow" / "meta.db"
