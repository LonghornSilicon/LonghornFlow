"""Adapter contract + shared machinery (PLAN.md §5).

Every Cadence-tool integration implements `ToolAdapter`. The adapter owns invocation and report
parsing; the recipe template owns the tool commands. Each adapter declares a `MetricSpec` table
that maps native report lines to canonical metric keys — the parser and the off-chamber mock
writer are driven by the *same* table, so they cannot drift apart.
"""

from __future__ import annotations

import hashlib
import re
from abc import ABC
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from jinja2 import Environment, FileSystemLoader, StrictUndefined

from longhornflow.core.models import (
    DbFormat,
    Direction,
    Metric,
    MetricSet,
    MetricScope,
    Technology,
    ToolFamily,
)


class AdapterError(Exception):
    """Raised on adapter-level failures (missing recipe, unparseable reports, …)."""


# ─────────────────────────────────────────────────────────────────────────────
# Stage context — everything a recipe/adapter needs, assembled by the manager
# ─────────────────────────────────────────────────────────────────────────────


@dataclass
class StageContext:
    design: str
    top_module: str
    stage: str
    kind: str
    adapter: str
    recipe: str | None
    rundir: Path
    release_dir: Path
    recipes_root: Path
    tech: Technology
    params: dict[str, Any] = field(default_factory=dict)
    inputs: dict[str, str] = field(default_factory=dict)    # artifact kind → resolved path
    outputs: dict[str, str] = field(default_factory=dict)   # artifact kind → out/<name>
    scenarios: list[str] = field(default_factory=list)
    sdc: str | None = None
    threads: int = 1
    seed: int = 1
    tool_pin: str = ""
    upstream_ckpt: str | None = None
    mock: bool = False

    @property
    def scripts_dir(self) -> Path:
        return self.rundir / "scripts"

    @property
    def logs_dir(self) -> Path:
        return self.rundir / "logs"

    @property
    def reports_dir(self) -> Path:
        return self.rundir / "reports"

    @property
    def out_dir(self) -> Path:
        return self.rundir / "out"

    @property
    def checkpoint_dir(self) -> Path:
        return self.rundir / "checkpoint"

    def template_vars(self) -> dict[str, Any]:
        """The sandboxed Jinja context recipes render with (PLAN.md §5.2)."""
        return {
            "design": self.design,
            "top": self.top_module,
            "stage": self.stage,
            "params": self.params,
            "tech": self.tech,
            "inputs": self.inputs,
            "outputs": self.outputs,
            "reports_dir": "reports",
            "out_dir": "out",
            "ckpt_dir": "checkpoint",
            "release_dir": str(self.release_dir),
            "upstream_ckpt": self.upstream_ckpt,
            "scenarios": self.scenarios,
            "sdc": self.sdc,
            "libs": sorted(self.tech.liberty.values()),
            "lefs": [self.tech.tech_lef, *self.tech.lefs] if self.tech.tech_lef else list(self.tech.lefs),
            "threads": self.threads,
            "seed": self.seed,
        }


# ─────────────────────────────────────────────────────────────────────────────
# Metric specs: one table drives both the report parser and the mock writer
# ─────────────────────────────────────────────────────────────────────────────


@dataclass(frozen=True)
class MetricSpec:
    key: str
    file: str                       # report file under reports/
    pattern: str                    # regex with one capture group
    mock: str                       # native-format line template; {v} is the value
    unit: str = ""
    direction: Direction = Direction.INFORMATIONAL
    kind: str = "float"             # float | int | bool
    base: float = 0.0               # benign deterministic mock base value


_TRUE_WORDS = {"yes", "true", "correct", "clean", "pass", "1"}


def _convert(spec: MetricSpec, raw: str) -> float | int | bool:
    if spec.kind == "bool":
        return raw.strip().lower() in _TRUE_WORDS
    if spec.kind == "int":
        return int(float(raw))
    return float(raw)


def mock_value(spec: MetricSpec, design: str, stage: str) -> float | int | bool | str:
    """Deterministic, benign mock value: base ± 5 %, seeded by (design, stage, key)."""
    if spec.kind == "bool":
        return "CORRECT" if spec.base else "INCORRECT"
    h = int.from_bytes(
        hashlib.sha256(f"{design}/{stage}/{spec.key}".encode()).digest()[:4], "big"
    )
    v = spec.base * (0.95 + 0.10 * (h / 0xFFFFFFFF))
    return int(round(v)) if spec.kind == "int" else round(v, 4)


# ─────────────────────────────────────────────────────────────────────────────
# ToolAdapter
# ─────────────────────────────────────────────────────────────────────────────


class ToolAdapter(ABC):
    name: str = ""
    tool_family: ToolFamily = ToolFamily.META
    binary: str = ""
    default_pin: str = ""
    db_format: DbFormat = DbFormat.DEF_ONLY
    specs: list[MetricSpec] = []
    native: bool = False            # runs in-process (no tool subprocess)

    # ── recipe rendering ───────────────────────────────────────────────────
    def render(self, ctx: StageContext) -> Path:
        """Render the stage's Jinja recipe into rundir/scripts/ and return its path."""
        if not ctx.recipe:
            raise AdapterError(f"stage '{ctx.stage}' has no recipe (adapter {self.name})")
        template_file = ctx.recipes_root / ctx.recipe
        if not template_file.is_file():
            raise AdapterError(f"recipe not found: {template_file}")
        env = Environment(
            loader=FileSystemLoader(str(ctx.recipes_root)),
            undefined=StrictUndefined,
            autoescape=False,
            keep_trailing_newline=True,
        )
        text = env.get_template(ctx.recipe.replace("\\", "/")).render(**ctx.template_vars())
        script = ctx.scripts_dir / Path(ctx.recipe).name.removesuffix(".j2")
        script.parent.mkdir(parents=True, exist_ok=True)
        script.write_text(text)
        return script

    # ── invocation ─────────────────────────────────────────────────────────
    def command(self, ctx: StageContext, script: Path) -> list[str]:
        """argv that launches the engine on the rendered script (cwd = rundir)."""
        raise NotImplementedError

    # ── metrics ────────────────────────────────────────────────────────────
    def parse_metrics(self, rundir: Path) -> MetricSet:
        """Parse native reports under rundir/reports into the canonical MetricSet."""
        values: dict[str, Metric] = {}
        cache: dict[str, str] = {}
        for spec in self.specs:
            path = rundir / "reports" / spec.file
            if spec.file not in cache:
                cache[spec.file] = path.read_text() if path.is_file() else ""
            m = re.search(spec.pattern, cache[spec.file], re.MULTILINE)
            if not m:
                continue
            values[spec.key] = Metric(
                key=spec.key,
                value=_convert(spec, m.group(1)),
                unit=spec.unit,
                direction=spec.direction,
                source=f"{self.name}:{spec.file}",
            )
        return MetricSet(scope=MetricScope.STAGE, values=values)

    # ── checkpoint ─────────────────────────────────────────────────────────
    def checkpoint_name(self, ctx: StageContext) -> str | None:
        """Name of the native restorable DB this stage writes (None = no checkpoint)."""
        if self.db_format == DbFormat.DEF_ONLY:
            return None
        return f"{ctx.design}.{ctx.stage}.db"

    # ── off-chamber mock (explicit, never silent — recorded in provenance) ──
    def write_mock(
        self,
        rundir: Path,
        *,
        design: str,
        stage: str,
        outputs: list[str],
        checkpoint: str | None,
    ) -> None:
        """Fabricate native-format reports + placeholder artifacts so the *real* parse/publish
        path is exercised when the Cadence binary is unavailable (tool_version records 'mock')."""
        reports = rundir / "reports"
        reports.mkdir(parents=True, exist_ok=True)
        by_file: dict[str, list[str]] = {}
        for spec in self.specs:
            v = mock_value(spec, design, stage)
            by_file.setdefault(spec.file, []).append(spec.mock.format(v=v))
        for fname, lines in by_file.items():
            (reports / fname).write_text(
                f"# {self.name} report (lhsflow mock) — {design}/{stage}\n"
                + "\n".join(lines) + "\n"
            )
        out = rundir / "out"
        out.mkdir(parents=True, exist_ok=True)
        for name in outputs:
            (out / name).write_text(
                f"# {name} — produced by lhsflow mock {self.name} for {design}/{stage}\n"
            )
        if checkpoint:
            ckpt = rundir / "checkpoint" / checkpoint
            ckpt.mkdir(parents=True, exist_ok=True)
            (ckpt / "DB_MARKER").write_text(f"mock {self.db_format.value} checkpoint\n")


# ─────────────────────────────────────────────────────────────────────────────
# Registry
# ─────────────────────────────────────────────────────────────────────────────


class AdapterRegistry:
    _adapters: dict[str, ToolAdapter] = {}

    @classmethod
    def register(cls, adapter: ToolAdapter) -> None:
        cls._adapters[adapter.name] = adapter

    @classmethod
    def get(cls, name: str) -> ToolAdapter:
        if name not in cls._adapters:
            raise AdapterError(
                f"unknown adapter '{name}' (have: {', '.join(sorted(cls._adapters))})"
            )
        return cls._adapters[name]

    @classmethod
    def names(cls) -> list[str]:
        return sorted(cls._adapters)
