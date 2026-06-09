"""LonghornFlow — an open physical-design platform (RTL → GDSII → tapeout).

See PLAN.md for the architecture. This package is the control plane; the M0 milestone
implements data models, config resolution, the flow DAG compiler, the metadata-DB schema,
and the CLI surface (execution plane lands in M1+).
"""

__version__ = "0.1.0"

from longhornflow.sdk import Design, Project, RunRequest  # noqa: E402

__all__ = ["__version__", "Project", "Design", "RunRequest"]
