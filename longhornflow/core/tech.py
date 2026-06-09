"""Technology / PDK abstraction layer (PLAN.md §3.7, §5).

Loads `tech/<name>/tech.yml` into a `Technology`, expanding `${ENV}` / `~` in path fields and
resolving `available` by probing `pdk_root`. `available=False` + `fallback` keeps a flow runnable
on an open PDK while a restricted node is unreadable — flips by data change, not code change.
"""

from __future__ import annotations

import os
from pathlib import Path
from typing import Any

import yaml

from longhornflow.core.models import Technology

_PATH_FIELDS = {
    "pdk_root",
    "tech_lef",
    "drc_rules",
    "lvs_rules",
    "map_file",
    "layer_map",
    "fill_rules",
    "track_def",
}


def _expand(value: str) -> str:
    return os.path.expanduser(os.path.expandvars(value))


def _expand_paths(data: dict[str, Any]) -> dict[str, Any]:
    out = dict(data)
    for key in _PATH_FIELDS:
        if isinstance(out.get(key), str) and out[key]:
            out[key] = _expand(out[key])
    if isinstance(out.get("lefs"), list):
        out["lefs"] = [_expand(p) for p in out["lefs"]]
    for mapkey in ("liberty", "qrc"):
        if isinstance(out.get(mapkey), dict):
            out[mapkey] = {k: _expand(v) for k, v in out[mapkey].items()}
    return out


def load_tech_file(path: Path) -> Technology:
    """Load and validate a single tech.yml into a Technology (with path expansion + availability)."""
    raw = yaml.safe_load(path.read_text()) or {}
    raw = _expand_paths(raw)
    tech = Technology.model_validate(raw)
    # Resolve availability by probing the PDK root (preflight will refine this).
    if tech.pdk_root:
        tech.available = Path(tech.pdk_root).exists()
    return tech


def discover_techs(tech_dir: Path) -> dict[str, Path]:
    """Map tech name → tech.yml path under a `tech/` directory."""
    found: dict[str, Path] = {}
    if not tech_dir.is_dir():
        return found
    for child in sorted(tech_dir.iterdir()):
        f = child / "tech.yml"
        if child.is_dir() and f.is_file():
            found[child.name] = f
    return found


def load_tech(tech_dir: Path, name: str) -> Technology:
    techs = discover_techs(tech_dir)
    if name not in techs:
        raise FileNotFoundError(
            f"technology '{name}' not found under {tech_dir} "
            f"(available: {', '.join(techs) or 'none'})"
        )
    return load_tech_file(techs[name])
