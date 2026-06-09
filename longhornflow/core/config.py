"""Layered configuration resolver (PLAN.md §6).

Resolves a frozen `ResolvedConfig` by deep-merging an ordered layer stack, applying `extends`
inheritance, Jinja-templating string leaves, then schema-validating into typed models:

    platform defaults → site → technology → flow → design → profile → CLI --set overrides

The fully-merged (post-Jinja) dict is hashed into `config_hash` — a run is reproducible iff this
dict + the same inputs + tool pins reproduce it (PLAN.md §6.3).
"""

from __future__ import annotations

import copy
from pathlib import Path
from typing import Any

import yaml
from jinja2 import Environment, StrictUndefined
from jinja2.exceptions import UndefinedError
from pydantic import BaseModel, Field

from longhornflow.core import provenance
from longhornflow.core.models import Design, Flow, Scenario, Technology

PACKAGE_ROOT = Path(__file__).resolve().parent.parent
DEFAULTS_FILE = PACKAGE_ROOT / "defaults" / "platform.yml"


# ─────────────────────────────────────────────────────────────────────────────
# Project paths
# ─────────────────────────────────────────────────────────────────────────────


class ProjectPaths:
    """Locates the per-project config directories under a workspace root."""

    def __init__(self, root: Path):
        self.root = Path(root).resolve()

    @property
    def flows_dir(self) -> Path:
        return self.root / "flows"

    @property
    def tech_dir(self) -> Path:
        return self.root / "tech"

    @property
    def designs_dir(self) -> Path:
        return self.root / "designs"

    @property
    def profiles_dir(self) -> Path:
        return self.root / "profiles"

    @property
    def site_dir(self) -> Path:
        return self.root / "site"

    def design_file(self, name: str) -> Path:
        return self.designs_dir / name / "design.yml"

    def flow_file(self, name: str) -> Path:
        return self.flows_dir / f"{name}.yml"

    def profile_file(self, name: str) -> Path:
        return self.profiles_dir / f"{name}.yml"

    def site_file(self, name: str) -> Path:
        return self.site_dir / f"{name}.yml"

    def list_designs(self) -> list[str]:
        if not self.designs_dir.is_dir():
            return []
        return sorted(
            c.name for c in self.designs_dir.iterdir() if (c / "design.yml").is_file()
        )


# ─────────────────────────────────────────────────────────────────────────────
# YAML loading with `extends` + deep merge
# ─────────────────────────────────────────────────────────────────────────────


def deep_merge(base: dict[str, Any], over: dict[str, Any]) -> dict[str, Any]:
    """Recursively merge `over` onto `base`. Dicts merge; everything else (incl. lists) replaces."""
    out = copy.deepcopy(base)
    for key, val in over.items():
        if key in out and isinstance(out[key], dict) and isinstance(val, dict):
            out[key] = deep_merge(out[key], val)
        else:
            out[key] = copy.deepcopy(val)
    return out


def load_yaml_with_extends(path: Path, _seen: set[Path] | None = None) -> dict[str, Any]:
    """Load a YAML file, resolving `extends:` (str or list, relative to the file's dir) by
    deep-merging this file on top of its base(s). Cycles raise."""
    path = path.resolve()
    _seen = _seen or set()
    if path in _seen:
        raise ValueError(f"extends cycle detected at {path}")
    if not path.is_file():
        raise FileNotFoundError(f"config file not found: {path}")
    _seen = _seen | {path}

    data = yaml.safe_load(path.read_text()) or {}
    if not isinstance(data, dict):
        raise ValueError(f"{path}: top-level YAML must be a mapping")

    extends = data.pop("extends", None)
    if not extends:
        return data

    bases = [extends] if isinstance(extends, str) else list(extends)
    merged: dict[str, Any] = {}
    for rel in bases:
        base_path = (path.parent / rel).resolve()
        merged = deep_merge(merged, load_yaml_with_extends(base_path, _seen))
    return deep_merge(merged, data)


# ─────────────────────────────────────────────────────────────────────────────
# Jinja templating of string leaves
# ─────────────────────────────────────────────────────────────────────────────


def _render_tree(node: Any, env: Environment, ctx: dict[str, Any]) -> Any:
    if isinstance(node, dict):
        return {k: _render_tree(v, env, ctx) for k, v in node.items()}
    if isinstance(node, list):
        return [_render_tree(v, env, ctx) for v in node]
    if isinstance(node, str) and "{{" in node:
        try:
            return env.from_string(node).render(**ctx)
        except UndefinedError:
            # Leave unresolved references intact rather than blanking them (M0 leniency).
            return node
    return node


def render_config(merged: dict[str, Any], workspace: Path) -> dict[str, Any]:
    """Jinja-render string leaves with an explicit allowlisted context (no os.environ leakage)."""
    env = Environment(undefined=StrictUndefined, autoescape=False)
    design = merged.get("design", {}) or {}
    ctx = {
        "design": design,
        "params": design.get("params", {}) or {},
        "tech": merged.get("technology", {}) or {},
        "site": merged.get("site", {}) or {},
        "flow": {"name": (merged.get("flow", {}) or {}).get("name")},
        "workspace": str(workspace),
    }
    return _render_tree(merged, env, ctx)


# ─────────────────────────────────────────────────────────────────────────────
# CLI --set overrides (dotted paths)
# ─────────────────────────────────────────────────────────────────────────────


def _coerce(value: str) -> Any:
    low = value.lower()
    if low in ("true", "false"):
        return low == "true"
    if low in ("null", "none"):
        return None
    for cast in (int, float):
        try:
            return cast(value)
        except ValueError:
            pass
    return value


def apply_overrides(
    merged: dict[str, Any], overrides: list[str], stage_names: set[str]
) -> dict[str, Any]:
    """Apply `--set a.b.c=v`. A leading segment that names a stage routes to
    `flow.stages.<stage>.params.<rest>`; otherwise the dotted path is set verbatim."""
    out = copy.deepcopy(merged)
    for item in overrides or []:
        if "=" not in item:
            raise ValueError(f"--set expects key=value, got: {item!r}")
        dotted, _, raw = item.partition("=")
        parts = dotted.split(".")
        if parts[0] in stage_names:
            parts = ["flow", "stages", parts[0], "params", *parts[1:]]
        node = out
        for seg in parts[:-1]:
            node = node.setdefault(seg, {})
            if not isinstance(node, dict):
                raise ValueError(f"--set path {dotted!r} traverses a non-mapping at {seg!r}")
        node[parts[-1]] = _coerce(raw)
    return out


# ─────────────────────────────────────────────────────────────────────────────
# ResolvedConfig + resolver
# ─────────────────────────────────────────────────────────────────────────────


class ResolvedConfig(BaseModel):
    design: Design
    flow: Flow
    technology: Technology
    site: dict[str, Any] = Field(default_factory=dict)
    params: dict[str, Any] = Field(default_factory=dict)
    scenarios: list[Scenario] = Field(default_factory=list)
    profile: str | None = None
    config_hash: str = ""
    merged: dict[str, Any] = Field(default_factory=dict, exclude=True)

    def to_yaml(self) -> str:
        return yaml.safe_dump(self.merged, sort_keys=True, default_flow_style=False)


def _stage_names(flow_raw: dict[str, Any]) -> set[str]:
    stages = flow_raw.get("stages", {})
    if isinstance(stages, dict):
        return set(stages.keys())
    if isinstance(stages, list):
        return {s.get("name") for s in stages if isinstance(s, dict) and s.get("name")}
    return set()


def _resolve_scenarios(merged: dict[str, Any], tech: Technology) -> list[Scenario]:
    """M0 scenario resolution: explicit `scenarios:` list if present, else derive a setup
    scenario per tech corner. Full corner×mode expansion lands with MCMM in M3."""
    explicit = merged.get("scenarios")
    if isinstance(explicit, list) and explicit:
        return [Scenario.model_validate(s) for s in explicit]
    return [
        Scenario(name=f"{c.name}.func.setup", corner=c.name, mode="func")
        for c in tech.corners
    ]


class ConfigResolver:
    def __init__(self, workspace: Path, site: str = "local"):
        self.paths = ProjectPaths(workspace)
        self.site = site

    def resolve(
        self,
        design: str,
        profile: str | None = None,
        overrides: list[str] | None = None,
    ) -> ResolvedConfig:
        paths = self.paths

        # 1. platform defaults
        platform = load_yaml_with_extends(DEFAULTS_FILE) if DEFAULTS_FILE.is_file() else {}

        # 2. site
        site_raw: dict[str, Any] = {}
        site_file = paths.site_file(self.site)
        if site_file.is_file():
            site_raw = load_yaml_with_extends(site_file)

        # 3. design (declares technology + flow)
        design_file = paths.design_file(design)
        if not design_file.is_file():
            raise FileNotFoundError(
                f"design '{design}' not found at {design_file} "
                f"(available: {', '.join(paths.list_designs()) or 'none'})"
            )
        design_raw = load_yaml_with_extends(design_file)
        tech_name = design_raw.get("technology")
        flow_name = design_raw.get("flow")
        if not tech_name or not flow_name:
            raise ValueError(f"design '{design}' must set both 'technology' and 'flow'")

        # 4. technology
        tech_file = paths.tech_dir / tech_name / "tech.yml"
        if not tech_file.is_file():
            raise FileNotFoundError(f"technology '{tech_name}' not found at {tech_file}")
        tech_raw = load_yaml_with_extends(tech_file)

        # 5. flow
        flow_file = paths.flow_file(flow_name)
        if not flow_file.is_file():
            raise FileNotFoundError(f"flow '{flow_name}' not found at {flow_file}")
        flow_raw = load_yaml_with_extends(flow_file)

        # 6. profile
        profile_raw: dict[str, Any] = {}
        if profile:
            pf = paths.profile_file(profile)
            if not pf.is_file():
                raise FileNotFoundError(f"profile '{profile}' not found at {pf}")
            profile_raw = load_yaml_with_extends(pf)

        # ── merge the layer stack ──
        merged = copy.deepcopy(platform)
        merged = deep_merge(merged, {"site": site_raw})
        merged = deep_merge(merged, {"technology": tech_raw})
        merged = deep_merge(merged, {"flow": flow_raw})
        merged = deep_merge(merged, {"design": design_raw})
        merged = deep_merge(merged, profile_raw)

        # 7. CLI overrides (highest precedence)
        merged = apply_overrides(merged, overrides or [], _stage_names(flow_raw))

        # Jinja pass, then validate into typed models.
        merged = render_config(merged, paths.root)

        from longhornflow.core.tech import _expand_paths  # local import avoids a cycle

        technology = Technology.model_validate(_expand_paths(merged["technology"]))
        if technology.pdk_root:
            technology.available = Path(technology.pdk_root).exists()

        design_model = Design.model_validate(merged["design"])
        flow_model = Flow.model_validate(merged["flow"])
        scenarios = _resolve_scenarios(merged, technology)

        return ResolvedConfig(
            design=design_model,
            flow=flow_model,
            technology=technology,
            site=merged.get("site", {}) or {},
            params=design_model.params,
            scenarios=scenarios,
            profile=profile,
            config_hash=provenance.config_hash(merged),
            merged=merged,
        )
