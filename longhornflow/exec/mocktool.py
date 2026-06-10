"""Off-chamber mock engine (explicit, never silent).

When a stage's Cadence binary is not on PATH and the site sets `mock_missing_tools: true`, the
manager substitutes this module as the stage's subprocess:

    python -m longhornflow.exec.mocktool <rundir>/scripts/mock.json

It fabricates native-format reports and placeholder artifacts via the stage adapter's own
`MetricSpec` table, so the real parse → check → publish path is exercised end to end. The
substitution is recorded in provenance (`tool_version = mock(<pin>)`) and surfaced by the CLI —
a mocked PASS is a pipeline test, never a silicon result.
"""

from __future__ import annotations

import json
import sys
from pathlib import Path


def main(argv: list[str] | None = None) -> int:
    argv = sys.argv[1:] if argv is None else argv
    if len(argv) != 1:
        print("usage: python -m longhornflow.exec.mocktool <mock.json>", file=sys.stderr)
        return 2
    spec = json.loads(Path(argv[0]).read_text())

    from longhornflow.adapters import AdapterRegistry

    adapter = AdapterRegistry.get(spec["adapter"])
    adapter.write_mock(
        Path(spec["rundir"]),
        design=spec["design"],
        stage=spec["stage"],
        outputs=spec["outputs"],
        checkpoint=spec.get("checkpoint"),
    )
    print(f"[mock {adapter.name}] {spec['design']}/{spec['stage']}: "
          f"wrote {len(spec['outputs'])} artifact(s) + reports")
    return 0


if __name__ == "__main__":
    sys.exit(main())
