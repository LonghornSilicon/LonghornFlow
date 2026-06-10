"""Metrics collection helpers: QoR check evaluation + coverage (PLAN.md §3.5, §11).

A stage that fails to emit its declared `metrics:` keys fails its run — QoR coverage is enforced,
not optional (PLAN.md §16 recommendation 4). Check failures map to exit code 2 (§12.2).
"""

from __future__ import annotations

from longhornflow.core.models import CheckResult, MetricSet, QoRCheck, Severity

_OPS = {
    ">=": lambda a, b: a >= b,
    "<=": lambda a, b: a <= b,
    ">": lambda a, b: a > b,
    "<": lambda a, b: a < b,
    "==": lambda a, b: a == b,
    "!=": lambda a, b: a != b,
}


def _num(v: float | int | bool | str) -> float:
    if isinstance(v, bool):
        return 1.0 if v else 0.0
    return float(v)


def evaluate_checks(checks: list[QoRCheck], metrics: MetricSet) -> list[CheckResult]:
    """Evaluate a stage's QoR predicates against its canonical metrics. A check whose metric
    was not emitted fails (a silent gap is a defect, not a pass)."""
    results: list[CheckResult] = []
    for chk in checks:
        metric = metrics.get(chk.metric)
        op = _OPS.get(chk.op)
        if op is None:
            raise ValueError(f"unknown check operator {chk.op!r}")
        actual = None if metric is None else _num(metric.value)
        passed = actual is not None and op(actual, _num(chk.value))
        results.append(
            CheckResult(
                name=chk.name or f"{chk.metric}{chk.op}{chk.value}",
                metric_key=chk.metric,
                op=chk.op,
                threshold=_num(chk.value),
                actual=actual,
                severity=chk.severity,
                passed=passed,
            )
        )
    return results


def blocking_failures(results: list[CheckResult]) -> list[CheckResult]:
    return [r for r in results if not r.passed and r.severity == Severity.ERROR]


def missing_required(required: list[str], metrics: MetricSet) -> list[str]:
    return [k for k in required if metrics.get(k) is None]
