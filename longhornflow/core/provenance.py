"""Provenance & content hashing (PLAN.md §9, §10).

In M0 only the config hash is implemented — the spine on which incremental rebuild and
reproducibility are the *same* mechanism (PLAN.md §10.1). The full per-stage fingerprint
(inputs ⊕ config ⊕ recipe ⊕ tool ⊕ tech ⊕ scenarios) lands with the execution plane in M1.
"""

from __future__ import annotations

import hashlib
import json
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
