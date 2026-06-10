"""Executor API + LocalExecutor backend (PLAN.md §7.1).

`LocalExecutor` runs stage jobs as subprocesses on the current host (an interactive Cadence
compute node via `qsh`, or a workstation). Cluster backends (SGE/Slurm/LSF/k8s) implement the
same interface in M2 — the Flow Manager never knows which is active.
"""

from __future__ import annotations

import os
import subprocess
import time
from abc import ABC, abstractmethod
from concurrent.futures import FIRST_COMPLETED, Future, ThreadPoolExecutor, wait
from dataclasses import dataclass, field
from pathlib import Path
from typing import Iterator


@dataclass
class StageJob:
    design: str
    stage: str
    run_id: str
    argv: list[str]
    rundir: Path
    logfile: Path
    env: dict[str, str] = field(default_factory=dict)
    timeout_s: int | None = None


@dataclass
class JobResult:
    job: StageJob
    rc: int
    wall_sec: float
    host: str = ""
    error: str | None = None

    @property
    def failed(self) -> bool:
        return self.rc != 0


class Executor(ABC):
    @abstractmethod
    def submit(self, job: StageJob) -> Future: ...

    @abstractmethod
    def as_completed(self, handles: list[Future]) -> Iterator[JobResult]: ...

    def shutdown(self) -> None:  # noqa: B027
        pass


class LocalExecutor(Executor):
    """Subprocess backend with bounded wave parallelism."""

    def __init__(self, max_parallel: int = 4):
        self.pool = ThreadPoolExecutor(max_workers=max(1, max_parallel))

    def submit(self, job: StageJob) -> Future:
        return self.pool.submit(self._run, job)

    def as_completed(self, handles: list[Future]) -> Iterator[JobResult]:
        pending = set(handles)
        while pending:
            done, pending = wait(pending, return_when=FIRST_COMPLETED)
            for fut in done:
                yield fut.result()

    def shutdown(self) -> None:
        self.pool.shutdown(wait=True)

    @staticmethod
    def _run(job: StageJob) -> JobResult:
        start = time.monotonic()
        env = {**os.environ, **job.env}
        job.logfile.parent.mkdir(parents=True, exist_ok=True)
        try:
            with open(job.logfile, "ab") as log:
                proc = subprocess.run(
                    job.argv,
                    cwd=str(job.rundir),
                    env=env,
                    stdout=log,
                    stderr=subprocess.STDOUT,
                    timeout=job.timeout_s,
                )
            rc, error = proc.returncode, None
        except FileNotFoundError as exc:
            rc, error = 127, f"tool not found: {exc.filename or job.argv[0]}"
        except subprocess.TimeoutExpired:
            rc, error = 124, f"timeout after {job.timeout_s}s"
        return JobResult(
            job=job,
            rc=rc,
            wall_sec=time.monotonic() - start,
            host=os.uname().nodename,
            error=error,
        )
