"""Provenance & content hashing (PLAN.md §9, §10).

The per-stage fingerprint (inputs ⊕ config ⊕ recipe ⊕ tool ⊕ tech ⊕ scenarios) is the spine on
which incremental rebuild and reproducibility are the *same* mechanism (PLAN.md §10.1).
"""

from __future__ import annotations

import hashlib
import json
from pathlib import Path
from typing import Any


def canonical_json(obj: Any) -> str:
    """Deterministic JSON: sorted keys, no insignificant whitespace, stable separators."""
    return json.dumps(obj, sort_keys=True, separators=(",", ":"), default=str, ensure_ascii=True)


def hash_obj(obj: Any, *, prefix: str = "") -> str:
    """SHA-256 of the canonical JSON of an object."""
    h = hashlib.sha256(canonical_json(obj).encode("utf-8")).hexdigest()
    return f"{prefix}{h}" if prefix else h


def config_hash(merged: dict[str, Any]) -> str:
    """Stable hash of a fully-resolved config. Identifies a run's configuration (PLAN.md §6.3)."""
    return hash_obj(merged)


def short(h: str, n: int = 8) -> str:
    """Short form of a hex hash (strips any prefix)."""
    return h.split(":")[-1][:n]


def file_sha256(path: Path) -> str:
    """Streaming SHA-256 of a file's content."""
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def stage_fingerprint(
    *,
    stage_cfg: dict[str, Any],
    input_hashes: dict[str, str],
    recipe_hash: str,
    tool_pin: str,
    tech_hash: str,
    scenario_names: list[str],
    adapter: str,
) -> str:
    """The incremental/reproducibility key (PLAN.md §10.1):
    H(consumed artifacts ⊕ stage config subtree ⊕ recipe ⊕ tool pin ⊕ tech ⊕ scenarios)."""
    return hash_obj(
        {
            "adapter": adapter,
            "inputs": dict(sorted(input_hashes.items())),
            "recipe": recipe_hash,
            "scenarios": sorted(scenario_names),
            "stage_cfg": stage_cfg,
            "tech": tech_hash,
            "tool": tool_pin,
        }
    )
