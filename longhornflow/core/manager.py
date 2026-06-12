"""Flow Manager — orchestration, state machine, incremental cache, ingest (PLAN.md §2, §10).

Executes an `ExecutionPlan` in topological waves: per stage it builds a `StageContext`, computes
the incremental fingerprint, restores from cache or submits a `StageJob`, then ingests results —
metrics, QoR checks, release publication, checkpoint, STATUS, MANIFEST, DB rows. A failed
blocking stage marks its transitive descendants BLOCKED.
"""

from __future__ import annotations

import os
import shutil
import sys
import time
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable

from longhornflow.adapters import AdapterError, AdapterRegistry, StageContext, ToolAdapter
from longhornflow.core import provenance
from longhornflow.core.flow import FlowError, Stage
from longhornflow.core.metrics import blocking_failures, evaluate_checks, missing_required
from longhornflow.core.models import (
    ArtifactKind,
    MetricSet,
    Run,
    RunState,
    StageRange,
    StageState,
)
from longhornflow.exec import LocalExecutor, StageJob, chamber_shell_for
from longhornflow.store.artifacts import RunStore, utc_now
from longhornflow.store.db import Database

# Resource class → thread count (PLAN.md §7.3), capped to the host.
THREADS_BY_CLASS = {
    "report.small": 1,
    "synth.med": 8,
    "place.big": 16,
    "signoff.big": 16,
    "pv.huge": 32,
}

EXIT_OK, EXIT_FLOW, EXIT_QOR = 0, 1, 2

_EXTERNAL_KINDS = {ArtifactKind.SDC, ArtifactKind.UPF, ArtifactKind.LEF}


@dataclass
class RunOutcome:
    run: Run
    exit_code: int
    work_root: Path
    stage_states: dict[str, str] | None = None


class FlowManager:
    def __init__(
        self,
        plan,  # sdk.ExecutionPlan
        workspace: Path,
        db: Database,
        console: Callable[[str], None] | None = None,
    ):
        self.plan = plan
        self.cfg = plan.cfg
        self.graph = plan.graph
        self.workspace = Path(workspace)
        self.db = db
        self.console = console or (lambda s: None)

        site = self.cfg.site or {}
        self.work_root = Path(site.get("work_root") or self.workspace / "work")
        self.mock_allowed = bool(site.get("mock_missing_tools", False))
        self.module_pins: dict[str, str] = site.get("module_pins") or {}
        self.max_parallel = int(site.get("max_parallel_jobs", 4))
        self.recipes_root = self.workspace / "recipes"
        self.design_dir = self.workspace / "designs" / plan.design

        self.store = RunStore(self.work_root, plan.design)
        self.states: dict[str, StageState] = {}
        self.rundirs: dict[str, Path] = {}     # stage → rundir actually used (cache-aware)
        self.qor_failed = False
        self.tool_failed = False

    # ─────────────────────────────────────────────────────────────────────
    # public entry
    # ─────────────────────────────────────────────────────────────────────

    def execute(self, label: str | None = None) -> RunOutcome:
        run_id = self._new_run_id()
        run = Run(
            run_id=run_id,
            design=self.plan.design,
            flow=self.plan.flow,
            config_hash=self.cfg.config_hash,
            range=StageRange(),
            state=RunState.RUNNING,
            started_utc=datetime.now(timezone.utc),
            host=os.uname().nodename,
            user=os.environ.get("USER", ""),
            label=label,
        )
        self._preflight_inputs()
        self._db_open_run(run)
        executor = LocalExecutor(self.max_parallel)
        blocked: set[str] = set()
        try:
            for wave in self.plan.waves:
                jobs: list[tuple[Stage, StageContext, str, Any]] = []
                for name in wave:
                    stage = self.graph.stages[name]
                    if name in blocked:
                        self._record_blocked(stage, run)
                        continue
                    ctx, fingerprint = self._prepare(stage, run_id)
                    if self._try_cache(stage, ctx, fingerprint, run):
                        continue
                    if AdapterRegistry.get(stage.adapter).native:
                        self._run_native(stage, ctx, fingerprint, run, blocked)
                        continue
                    handle = executor.submit(self._make_job(stage, ctx, run_id))
                    jobs.append((stage, ctx, fingerprint, handle))
                for stage, ctx, fingerprint, handle in jobs:
                    result = handle.result()
                    self._ingest(stage, ctx, fingerprint, result.rc, result.wall_sec,
                                 run, blocked, error=result.error)
        finally:
            executor.shutdown()
        run.ended_utc = datetime.now(timezone.utc)
        run.state = self._run_state(blocked)
        self._db_close_run(run)
        code = EXIT_FLOW if self.tool_failed else (EXIT_QOR if self.qor_failed else EXIT_OK)
        return RunOutcome(
            run=run,
            exit_code=code,
            work_root=self.work_root,
            stage_states={k: v.value for k, v in self.states.items()},
        )

    # ─────────────────────────────────────────────────────────────────────
    # preparation
    # ─────────────────────────────────────────────────────────────────────

    def _new_run_id(self) -> str:
        stamp = datetime.now(timezone.utc).strftime("%Y%m%d-%H%M%S")
        nonce = provenance.hash_obj([self.cfg.config_hash, time.time_ns()])[:6]
        return f"{stamp}-{nonce}"

    def _preflight_inputs(self) -> None:
        """Fail fast (before any tool launches) if a target consumes an artifact that neither an
        upstream target produces nor the release contract already holds (PLAN.md §10.3)."""
        targets = set(self.plan.targets)
        for name in self.plan.targets:
            stage = self.graph.stages[name]
            upstream = self.graph.ancestors(name) & targets
            produced_upstream = {
                kind for u in upstream for kind in self.graph.stages[u].defn.produces
            }
            for kind in stage.defn.consumes:
                if kind in _EXTERNAL_KINDS or kind in produced_upstream:
                    continue
                if not self.store.release_path(kind).exists():
                    producers = [
                        s.name for s in self.graph.stages.values() if kind in s.defn.produces
                    ]
                    hint = f" (run `--from {producers[0]}` first)" if producers else ""
                    raise FlowError(
                        f"stage '{name}' consumes {kind.value!r} but "
                        f"{self.store.release_path(kind)} does not exist{hint}"
                    )

    def _prepare(self, stage: Stage, run_id: str) -> tuple[StageContext, str]:
        adapter = AdapterRegistry.get(stage.adapter)
        rundir = self.store.stage_rundir(stage.name, run_id)
        pin = self.module_pins.get(adapter.name, adapter.default_pin)
        mock = (
            not adapter.native
            and shutil.which(adapter.binary) is None
            and self.mock_allowed
        )
        params = {**self.cfg.params, **stage.defn.params}
        ctx = StageContext(
            design=self.plan.design,
            top_module=self.cfg.design.top_module,
            stage=stage.name,
            kind=stage.defn.kind.value,
            adapter=stage.adapter,
            recipe=stage.defn.recipe,
            rundir=rundir,
            release_dir=self.store.release_dir,
            recipes_root=self.recipes_root,
            tech=self.cfg.technology,
            params=params,
            inputs=self._resolve_inputs(stage),
            outputs={
                k.value: f"out/{self.store.release_name(k)}" for k in stage.defn.produces
            },
            scenarios=[s.name for s in self.cfg.scenarios],
            sdc=self._design_sdc(),
            threads=min(THREADS_BY_CLASS.get(stage.defn.resource_class, 4),
                        os.cpu_count() or 4),
            seed=int(params.get("seed", 1)),
            tool_pin=f"mock({pin})" if mock else pin,
            upstream_ckpt=self._upstream_ckpt(stage),
            mock=mock,
        )
        # Render before fingerprinting: the *rendered* recipe is part of the identity (§10.1).
        recipe_hash = ""
        if not adapter.native and ctx.recipe:
            script = adapter.render(ctx)
            recipe_hash = provenance.hash_obj(script.read_text())
        (rundir / "resolved-config.yml").write_text(self.cfg.to_yaml())
        input_hashes = {
            k: provenance.file_sha256(Path(p))
            for k, p in ctx.inputs.items()
            if Path(p).is_file()
        }
        if ctx.sdc and Path(ctx.sdc).is_file():
            input_hashes["constraints:sdc"] = provenance.file_sha256(Path(ctx.sdc))
        if stage.defn.kind.value == "import":
            from longhornflow.adapters.core import CoreAdapter

            for f in CoreAdapter.resolve_sources(self.design_dir, self.cfg.design.rtl_sources):
                if f.is_file():
                    input_hashes[f"rtl:{f}"] = provenance.file_sha256(f)
        fingerprint = provenance.stage_fingerprint(
            stage_cfg={
                "def": stage.defn.model_dump(mode="json"),
                "params": params,
                "top": self.cfg.design.top_module,
            },
            input_hashes=input_hashes,
            recipe_hash=recipe_hash,
            tool_pin=ctx.tool_pin,
            tech_hash=provenance.hash_obj(
                self.cfg.technology.model_dump(mode="json", exclude={"available"})
            ),
            scenario_names=ctx.scenarios,
            adapter=stage.adapter,
        )
        return ctx, fingerprint

    def _design_sdc(self) -> str | None:
        sdcs = self.cfg.design.constraints.sdc
        if not sdcs:
            return None
        return str((self.design_dir / sdcs[0].file).resolve())

    def _resolve_inputs(self, stage: Stage) -> dict[str, str]:
        inputs: dict[str, str] = {}
        for kind in stage.defn.consumes:
            if kind == ArtifactKind.SDC:
                sdc = self._design_sdc()
                if sdc:
                    inputs[kind.value] = sdc
            elif kind == ArtifactKind.LEF:
                if self.cfg.technology.tech_lef:
                    inputs[kind.value] = self.cfg.technology.tech_lef
            elif kind == ArtifactKind.UPF:
                if self.cfg.design.constraints.upf:
                    inputs[kind.value] = str(
                        (self.design_dir / self.cfg.design.constraints.upf.file).resolve()
                    )
            else:
                inputs[kind.value] = str(self.store.release_path(kind))
        return inputs

    def _upstream_ckpt(self, stage: Stage) -> str | None:
        """Native same-tool checkpoint of the nearest hard `needs`, if one exists on disk."""
        for need in stage.needs:
            up = self.graph.stages.get(need)
            if up is None or up.adapter != stage.adapter:
                continue
            rundir = self.rundirs.get(need)
            if rundir is None:  # upstream not run this invocation → try its `latest`
                link = self.store.root / need / "latest"
                rundir = link.resolve() if link.exists() else None
            if rundir is None:
                continue
            ckpt = rundir / "checkpoint" / f"{self.plan.design}.{need}.db"
            if ckpt.exists():
                return str(ckpt)
        return None

    def _make_job(self, stage: Stage, ctx: StageContext, run_id: str) -> StageJob:
        adapter = AdapterRegistry.get(stage.adapter)
        logfile = ctx.logs_dir / f"{adapter.name or 'stage'}.log"
        env = {"LHS_THREADS": str(ctx.threads), "LHS_SEED": str(ctx.seed)}
        if ctx.mock:
            import json as jsonlib

            mockfile = ctx.scripts_dir / "mock.json"
            mockfile.write_text(jsonlib.dumps({
                "adapter": adapter.name,
                "design": ctx.design,
                "stage": ctx.stage,
                "rundir": str(ctx.rundir),
                "outputs": [Path(p).name for p in ctx.outputs.values()],
                "checkpoint": adapter.checkpoint_name(ctx),
            }, indent=2))
            argv = [sys.executable, "-m", "longhornflow.exec.mocktool", str(mockfile)]
            pkg_root = Path(__file__).resolve().parent.parent.parent
            env["PYTHONPATH"] = f"{pkg_root}{os.pathsep}{os.environ.get('PYTHONPATH', '')}"
            self.console(f"  [WARN] {ctx.stage}: '{adapter.binary}' not on PATH — "
                         f"running explicit mock (tool_version={ctx.tool_pin})")
        else:
            script = ctx.scripts_dir / Path(ctx.recipe).name.removesuffix(".j2")
            inner = adapter.command(ctx, script)
            shell = chamber_shell_for(
                self.cfg.site,
                module_pin=self.module_pins.get(adapter.name, adapter.default_pin),
                binary=adapter.binary,
                workdir=ctx.rundir,
            )
            argv = shell.wrap_argv(inner)
            self.console(f"  [EXEC] {ctx.stage:<16} {shell.describe()}")
        return StageJob(
            design=ctx.design, stage=ctx.stage, run_id=run_id,
            argv=argv, rundir=ctx.rundir, logfile=logfile, env=env,
        )

    # ─────────────────────────────────────────────────────────────────────
    # cache / native / ingest
    # ─────────────────────────────────────────────────────────────────────

    def _try_cache(self, stage: Stage, ctx: StageContext, fingerprint: str, run: Run) -> bool:
        row = self.db.conn.execute(
            "SELECT run_id FROM fingerprint_cache WHERE fingerprint=?", (fingerprint,)
        ).fetchone()
        if not row:
            return False
        prior = self.store.stage_rundir(stage.name, row["run_id"], create=False)
        status = prior / "STATUS"
        if not (status.is_file() and status.read_text().startswith("PASSED")):
            return False
        outs = {k: prior / "out" / self.store.release_name(k) for k in stage.defn.produces}
        if not all(p.is_file() for p in outs.values()):
            return False
        # Restore: re-publish the cached artifacts so downstream inputs resolve identically.
        for kind, src in outs.items():
            self.store.publish(src, kind, self._publish_record(stage, ctx, row["run_id"]))
        metrics = self.store.read_metrics(prior) or MetricSet()
        self.states[stage.name] = StageState.CACHED
        self.rundirs[stage.name] = prior
        self.store.write_metrics(ctx.rundir, metrics)
        self.store.write_status(ctx.rundir, "CACHED", 0)
        self._db_stage_row(stage, ctx, run, StageState.CACHED, rc=0, wall=0.0,
                           fingerprint=fingerprint, metrics=metrics,
                           cached_from=row["run_id"])
        self.console(f"  [CACHE] {stage.name:<16} fingerprint hit ← {row['run_id']}")
        return True

    def _run_native(self, stage: Stage, ctx: StageContext, fingerprint: str,
                    run: Run, blocked: set[str]) -> None:
        adapter = AdapterRegistry.get(stage.adapter)
        start = time.monotonic()
        try:
            rc = adapter.run_native(ctx, self.design_dir, self.cfg.design.rtl_sources)
            error = None
        except (AdapterError, OSError) as exc:
            rc, error = 1, str(exc)
        self._ingest(stage, ctx, fingerprint, rc, time.monotonic() - start, run, blocked,
                     error=error)

    def _ingest(self, stage: Stage, ctx: StageContext, fingerprint: str, rc: int,
                wall: float, run: Run, blocked: set[str], error: str | None = None) -> None:
        adapter = AdapterRegistry.get(stage.adapter)
        failures: list[str] = []
        metrics = MetricSet()
        if rc != 0:
            failures.append(error or f"tool exited rc={rc}")
        else:
            metrics = adapter.parse_metrics(ctx.rundir)
            missing = missing_required(stage.defn.metrics, metrics)
            if missing:
                failures.append(f"required metrics not emitted: {', '.join(missing)}")
            for kind in stage.defn.produces:
                src = ctx.out_dir / self.store.release_name(kind)
                if not src.is_file():
                    failures.append(f"declared artifact missing: out/{src.name}")
        check_results = evaluate_checks(stage.defn.checks, metrics) if rc == 0 else []
        qor_fails = blocking_failures(check_results)

        if not failures and not qor_fails:
            for kind in stage.defn.produces:
                src = ctx.out_dir / self.store.release_name(kind)
                self.store.publish(src, kind, self._publish_record(stage, ctx, run.run_id))
            state = StageState.PASSED
        else:
            state = StageState.FAILED
            if failures:
                self.tool_failed = True
            elif qor_fails:
                self.qor_failed = True

        self.store.write_metrics(ctx.rundir, metrics)
        self.store.write_status(ctx.rundir, state.value.upper(), rc)
        self.store.update_latest(stage.name, run.run_id)
        self.states[stage.name] = state
        self.rundirs[stage.name] = ctx.rundir
        self._db_stage_row(stage, ctx, run, state, rc=rc, wall=wall,
                           fingerprint=fingerprint, metrics=metrics,
                           checks=check_results)
        if state == StageState.PASSED:
            self.db.conn.execute(
                "INSERT OR REPLACE INTO fingerprint_cache VALUES (?,?,?,?,?,?)",
                (fingerprint, stage.name, self.plan.design, run.run_id,
                 adapter.checkpoint_name(ctx), utc_now()),
            )
            self.db.conn.commit()
            self.console(f"  [PASS] {stage.name:<16} {wall:6.1f}s  "
                         f"{len(metrics.values)} metric(s)")
        else:
            for f in failures:
                self.console(f"  [FAIL] {stage.name:<16} {f}")
            for r in qor_fails:
                self.console(f"  [QoR ] {stage.name:<16} {r.name}: "
                             f"actual={r.actual} (want {r.op} {r.threshold})")
            abort = stage.defn.policy.abort and not stage.defn.optional
            if abort:
                downstream = self.graph.descendants(stage.name) & set(self.plan.targets)
                blocked |= downstream

    def _record_blocked(self, stage: Stage, run: Run) -> None:
        self.states[stage.name] = StageState.BLOCKED
        self._db_stage_row(stage, None, run, StageState.BLOCKED, rc=None, wall=0.0,
                           fingerprint="", metrics=MetricSet())
        self.console(f"  [BLKD] {stage.name:<16} upstream failed")

    def _publish_record(self, stage: Stage, ctx: StageContext, run_id: str) -> dict:
        return {
            "produced_by": {"stage": stage.name, "run_id": run_id},
            "tool": {"adapter": stage.adapter, "version": ctx.tool_pin},
        }

    def _run_state(self, blocked: set[str]) -> RunState:
        states = [self.states.get(n) for n in self.plan.targets]
        if any(s == StageState.FAILED for s in states):
            return RunState.FAILED
        if any(s == StageState.BLOCKED for s in states) or None in states:
            return RunState.PARTIAL
        return RunState.PASSED

    # ─────────────────────────────────────────────────────────────────────
    # DB rows
    # ─────────────────────────────────────────────────────────────────────

    def _db_open_run(self, run: Run) -> None:
        d = self.cfg.design
        self.db.conn.execute(
            "INSERT OR REPLACE INTO design VALUES (?,?,?,?,?,?,?)",
            (d.name, d.top_module, d.technology, d.flow, utc_now(),
             ",".join(d.owners), ",".join(d.tags)),
        )
        self.db.conn.execute(
            "INSERT INTO run (run_id, design, flow, config_hash, state, started_utc, "
            "host, user, label) VALUES (?,?,?,?,?,?,?,?,?)",
            (run.run_id, run.design, run.flow, run.config_hash, run.state.value,
             run.started_utc.isoformat(), run.host, run.user, run.label),
        )
        self.db.conn.commit()

    def _db_close_run(self, run: Run) -> None:
        self.db.conn.execute(
            "UPDATE run SET state=?, ended_utc=? WHERE run_id=?",
            (run.state.value, run.ended_utc.isoformat(), run.run_id),
        )
        self.db.conn.commit()

    def _db_stage_row(self, stage: Stage, ctx: StageContext | None, run: Run,
                      state: StageState, *, rc: int | None, wall: float,
                      fingerprint: str, metrics: MetricSet,
                      cached_from: str | None = None, checks=()) -> None:
        cur = self.db.conn.execute(
            "INSERT OR REPLACE INTO stage_instance "
            "(run_id, stage, kind, state, fingerprint, cached_from, rundir, started_utc, "
            "ended_utc, rc, adapter, tool_version, host, threads, seed, wall_sec) "
            "VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (run.run_id, stage.name, stage.defn.kind.value, state.value, fingerprint,
             cached_from, str(ctx.rundir if ctx else ""), utc_now(), utc_now(), rc,
             stage.adapter, ctx.tool_pin if ctx else "", run.host,
             ctx.threads if ctx else None, ctx.seed if ctx else None, wall),
        )
        stage_id = cur.lastrowid
        for m in metrics.values.values():
            num = None
            if isinstance(m.value, bool):
                num = 1.0 if m.value else 0.0
            elif isinstance(m.value, (int, float)):
                num = float(m.value)
            self.db.conn.execute(
                "INSERT INTO metric (stage_id, scenario, key, value, value_str, unit, "
                "direction, source) VALUES (?,?,?,?,?,?,?,?)",
                (stage_id, metrics.scenario, m.key, num, str(m.value), m.unit,
                 m.direction.value, m.source),
            )
        for r in checks:
            self.db.conn.execute(
                "INSERT INTO check_result (stage_id, name, metric_key, op, threshold, "
                "actual, severity, passed) VALUES (?,?,?,?,?,?,?,?)",
                (stage_id, r.name, r.metric_key, r.op, float(r.threshold),
                 r.actual, r.severity.value, int(r.passed)),
            )
        self.db.conn.commit()
