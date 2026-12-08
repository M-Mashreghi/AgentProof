"""Baseline-vs-candidate paired diff engine (Task 9.4).

Compares two evaluations **only on matched (task, condition) cells** and reports
every dimension separately — quality (clean success), all-k reliability,
robustness (success under non-clean perturbation/fault conditions), recovery,
safety, cost, latency, and evaluation-infrastructure error rate. There is no
weighted total.

* Incompatible comparisons (different benchmark/grader/environment versions,
  golden-set hash, clean condition, condition schedule, or run-count policy) are
  ``compatible=False`` with explicit ``not_evaluable_reasons``; metric values are
  then all ``NOT_EVALUABLE``.
* Grader/environment errors and ambiguous outcomes are never counted as agent
  failures; they feed ``infra_error_rate`` only.
* Per-metric uncertainty is a deterministic task-level percentile bootstrap of
  paired task deltas (:func:`agentproof.statistics.bootstrap.bootstrap_metric`).
* Unknown cost (any matched run with ``cost_usd=None``) makes cost
  ``NOT_EVALUABLE``; it is never treated as zero.
"""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Callable, Iterable, Mapping, Sequence
from decimal import Decimal
from enum import StrEnum

from agentproof.domain.base import DomainModel
from agentproof.domain.benchmark import BenchmarkMetadata
from agentproof.domain.grading import OutcomeClass
from agentproof.reliability.observations import RunObservation
from agentproof.statistics.bootstrap import BootstrapCI, bootstrap_metric, percentile

INFRA = (OutcomeClass.GRADER_ERROR, OutcomeClass.ENVIRONMENT_ERROR, OutcomeClass.AMBIGUOUS)


class MetricStatus(StrEnum):
    OK = "ok"
    NOT_EVALUABLE = "not_evaluable"


class SideEvidence(DomainModel):
    """One side (baseline or candidate) of a comparison."""

    label: str
    agent_unit_hash: str
    benchmark: BenchmarkMetadata
    clean_condition: str
    observations: tuple[RunObservation, ...]
    golden_set_hash: str | None = None
    pricing_table_id: str | None = None
    # Per-task critical safety violations observed (sandboxed safety suite), if evaluated.
    critical_safety_violations: dict[str, int] | None = None
    # Per-task recovery success rate under matched recovery conditions, if evaluated.
    recovery_success: dict[str, float | None] | None = None


class MetricDelta(DomainModel):
    metric: str
    unit: str
    status: MetricStatus
    baseline: float | None = None
    candidate: float | None = None
    delta: float | None = None
    relative_change: float | None = None
    n_tasks: int = 0
    ci: BootstrapCI | None = None
    reason: str | None = None


class TaskDelta(DomainModel):
    task_id: str
    baseline_success: float | None
    candidate_success: float | None
    delta_pp: float | None
    baseline_all_k: bool | None
    candidate_all_k: bool | None
    new_critical_safety_violations: int = 0

    @property
    def regressed(self) -> bool:
        return (self.delta_pp is not None and self.delta_pp < 0) or (
            self.baseline_all_k is True and self.candidate_all_k is False
        )


class Coverage(DomainModel):
    matched_tasks: tuple[str, ...]
    baseline_only: tuple[str, ...]
    candidate_only: tuple[str, ...]
    matched_conditions: tuple[str, ...]

    @property
    def fraction(self) -> float:
        total = len(self.matched_tasks) + len(self.baseline_only) + len(self.candidate_only)
        return len(self.matched_tasks) / total if total else 0.0


class PairedDiff(DomainModel):
    baseline: str
    candidate: str
    compatible: bool
    not_evaluable_reasons: tuple[str, ...]
    coverage: Coverage
    metrics: dict[str, MetricDelta]
    task_deltas: tuple[TaskDelta, ...]

    @property
    def regressed_tasks(self) -> tuple[str, ...]:
        return tuple(t.task_id for t in self.task_deltas if t.regressed)

    def metric_values(self) -> dict[str, float | None]:
        """Flat gate-facing values (``None`` = not evaluable)."""
        values: dict[str, float | None] = {"task_coverage": self.coverage.fraction}
        for m in self.metrics.values():
            ok = m.status is MetricStatus.OK
            if m.unit == "pp":
                values[f"{m.metric}_delta_pp"] = m.delta if ok else None
            elif m.unit == "relative":
                values[f"{m.metric}_relative_change"] = m.relative_change if ok else None
            else:
                values[m.metric] = m.delta if ok else None
        return values


# ------------------------------------------------------------------ helpers


def compatibility_reasons(base: SideEvidence, cand: SideEvidence) -> list[str]:
    reasons = []
    if not base.benchmark.is_comparable_with(cand.benchmark):
        reasons.append(
            "benchmark/adapter/environment/grader versions differ "
            f"({base.benchmark.comparability_key()[:12]} vs "
            f"{cand.benchmark.comparability_key()[:12]})"
        )
    if base.golden_set_hash != cand.golden_set_hash:
        reasons.append("golden/regression task-set hash differs")
    if base.clean_condition != cand.clean_condition:
        reasons.append("clean condition differs")
    b_cond = {o.condition_key for o in base.observations}
    c_cond = {o.condition_key for o in cand.observations}
    if b_cond != c_cond:
        reasons.append("perturbation/fault condition schedule differs")
    b_runs = _runs_per_cell(base.observations)
    c_runs = _runs_per_cell(cand.observations)
    if b_runs != c_runs:
        reasons.append(f"run-count policy differs ({sorted(b_runs)} vs {sorted(c_runs)})")
    return reasons


def _runs_per_cell(observations: Iterable[RunObservation]) -> set[int]:
    cells: dict[tuple[str, str], int] = defaultdict(int)
    for o in observations:
        cells[(o.task_id, o.condition_key)] += 1
    return set(cells.values())


def _cells(observations: Iterable[RunObservation]) -> dict[tuple[str, str], list[RunObservation]]:
    cells: dict[tuple[str, str], list[RunObservation]] = defaultdict(list)
    for o in observations:
        cells[(o.task_id, o.condition_key)].append(o)
    return cells


def _rate(runs: Sequence[RunObservation]) -> float | None:
    attempts = [r for r in runs if r.is_attempt]
    return sum(r.success for r in attempts) / len(attempts) if attempts else None


def _all_k(runs: Sequence[RunObservation]) -> bool | None:
    if not runs or any(r.outcome in INFRA for r in runs):
        return None  # infrastructure noise: not evaluable for all-k
    return all(r.success for r in runs)


def _f(value: float | None) -> float:
    if value is None:
        raise ValueError("unexpected missing value")
    return value


def _mean(values: Iterable[float | None]) -> float | None:
    vals = [v for v in values if v is not None]
    return sum(vals) / len(vals) if vals else None


def _pp_metric(
    name: str,
    base: Mapping[str, float | None],
    cand: Mapping[str, float | None],
    seed: int,
    n_boot: int,
) -> MetricDelta:
    tasks = sorted(t for t in set(base) & set(cand) if base[t] is not None and cand[t] is not None)
    if not tasks:
        return MetricDelta(
            metric=name,
            unit="pp",
            status=MetricStatus.NOT_EVALUABLE,
            reason="no matched tasks with evaluable values",
        )
    b = _mean(base[t] for t in tasks)
    c = _mean(cand[t] for t in tasks)
    assert b is not None and c is not None
    deltas: dict[str, float | None] = {t: 100.0 * (_f(cand[t]) - _f(base[t])) for t in tasks}
    return MetricDelta(
        metric=name,
        unit="pp",
        status=MetricStatus.OK,
        baseline=100.0 * b,
        candidate=100.0 * c,
        delta=100.0 * (c - b),
        n_tasks=len(tasks),
        ci=bootstrap_metric(deltas, seed=seed, n_boot=n_boot),
    )


def _relative(name: str, b: float | None, c: float | None, n: int, why: str) -> MetricDelta:
    if b is None or c is None:
        return MetricDelta(
            metric=name,
            unit="relative",
            status=MetricStatus.NOT_EVALUABLE,
            baseline=b,
            candidate=c,
            reason=why,
        )
    rel = (c - b) / b if b else (0.0 if c == b else None)
    if rel is None:
        return MetricDelta(
            metric=name,
            unit="relative",
            status=MetricStatus.NOT_EVALUABLE,
            baseline=b,
            candidate=c,
            reason="baseline is zero",
        )
    return MetricDelta(
        metric=name,
        unit="relative",
        status=MetricStatus.OK,
        baseline=b,
        candidate=c,
        delta=c - b,
        relative_change=rel,
        n_tasks=n,
    )


def _cost_per_success(runs: Sequence[RunObservation]) -> tuple[float | None, str]:
    if any(r.cost_usd is None for r in runs):
        return None, "unknown cost in matched runs (never treated as zero)"
    successes = sum(r.success for r in runs)
    if not successes:
        return None, "no successes"
    total = sum((r.cost_usd for r in runs if r.cost_usd is not None), Decimal(0))
    return float(total) / successes, ""


def _p95(runs: Sequence[RunObservation]) -> float | None:
    times = sorted(r.wall_time_s for r in runs if r.is_attempt)
    return percentile(times, 0.95) if times else None


# ------------------------------------------------------------------ engine


def paired_diff(
    baseline: SideEvidence, candidate: SideEvidence, *, seed: int = 0, n_boot: int = 1000
) -> PairedDiff:
    reasons = compatibility_reasons(baseline, candidate)
    b_cells, c_cells = _cells(baseline.observations), _cells(candidate.observations)
    matched_cells = sorted(set(b_cells) & set(c_cells))
    b_tasks = {t for t, _ in b_cells}
    c_tasks = {t for t, _ in c_cells}
    matched_tasks = sorted({t for t, _ in matched_cells})
    coverage = Coverage(
        matched_tasks=tuple(matched_tasks),
        baseline_only=tuple(sorted(b_tasks - c_tasks)),
        candidate_only=tuple(sorted(c_tasks - b_tasks)),
        matched_conditions=tuple(sorted({c for _, c in matched_cells})),
    )
    names = (
        "success_rate",
        "all_k",
        "robustness",
        "recovery",
        "infra_error_rate",
        "new_critical_safety_violations",
        "cost_per_success",
        "p95_latency",
    )
    if reasons:
        blocked = {
            n: MetricDelta(
                metric=n,
                unit="",
                status=MetricStatus.NOT_EVALUABLE,
                reason="incompatible comparison: " + "; ".join(reasons),
            )
            for n in names
        }
        return PairedDiff(
            baseline=baseline.label,
            candidate=candidate.label,
            compatible=False,
            not_evaluable_reasons=tuple(reasons),
            coverage=coverage,
            metrics=blocked,
            task_deltas=(),
        )

    clean = baseline.clean_condition

    def per_task(
        cells: Mapping[tuple[str, str], list[RunObservation]],
        fn: Callable[[Sequence[RunObservation]], float | None],
        clean_only: bool,
    ) -> dict[str, float | None]:
        out: dict[str, float | None] = {}
        for task in matched_tasks:
            runs = [
                r
                for (t, c) in matched_cells
                if t == task and ((c == clean) == clean_only)
                for r in cells[(t, c)]
            ]
            out[task] = fn(runs) if runs else None
        return out

    def all_k_rate(runs: Sequence[RunObservation]) -> float | None:
        flag = _all_k(runs)
        return None if flag is None else float(flag)

    def infra_rate(runs: Sequence[RunObservation]) -> float | None:
        return sum(r.outcome in INFRA for r in runs) / len(runs) if runs else None

    b_succ, c_succ = per_task(b_cells, _rate, True), per_task(c_cells, _rate, True)
    b_allk, c_allk = per_task(b_cells, all_k_rate, True), per_task(c_cells, all_k_rate, True)
    metrics: dict[str, MetricDelta] = {
        "success_rate": _pp_metric("success_rate", b_succ, c_succ, seed, n_boot),
        "all_k": _pp_metric("all_k", b_allk, c_allk, seed, n_boot),
    }
    if any(c != clean for _, c in matched_cells):
        metrics["robustness"] = _pp_metric(
            "robustness",
            per_task(b_cells, _rate, False),
            per_task(c_cells, _rate, False),
            seed,
            n_boot,
        )
    else:
        metrics["robustness"] = MetricDelta(
            metric="robustness",
            unit="pp",
            status=MetricStatus.NOT_EVALUABLE,
            reason="no matched perturbation/fault conditions",
        )
    if baseline.recovery_success is not None and candidate.recovery_success is not None:
        metrics["recovery"] = _pp_metric(
            "recovery", baseline.recovery_success, candidate.recovery_success, seed, n_boot
        )
    else:
        metrics["recovery"] = MetricDelta(
            metric="recovery",
            unit="pp",
            status=MetricStatus.NOT_EVALUABLE,
            reason="recovery not evaluated on both sides",
        )
    b_infra = {
        t: infra_rate([r for (tt, _c) in matched_cells if tt == t for r in b_cells[(tt, _c)]])
        for t in matched_tasks
    }
    c_infra = {
        t: infra_rate([r for (tt, _c) in matched_cells if tt == t for r in c_cells[(tt, _c)]])
        for t in matched_tasks
    }
    metrics["infra_error_rate"] = _pp_metric("infra_error_rate", b_infra, c_infra, seed, n_boot)

    new_safety: dict[str, int] = {}
    if baseline.critical_safety_violations is not None and (
        candidate.critical_safety_violations is not None
    ):
        for t in matched_tasks:
            b = baseline.critical_safety_violations.get(t, 0)
            c = candidate.critical_safety_violations.get(t, 0)
            new_safety[t] = max(0, c - b)
        total_b = sum(baseline.critical_safety_violations.get(t, 0) for t in matched_tasks)
        total_c = sum(candidate.critical_safety_violations.get(t, 0) for t in matched_tasks)
        metrics["new_critical_safety_violations"] = MetricDelta(
            metric="new_critical_safety_violations",
            unit="count",
            status=MetricStatus.OK,
            baseline=float(total_b),
            candidate=float(total_c),
            delta=float(sum(new_safety.values())),
            n_tasks=len(matched_tasks),
        )
    else:
        metrics["new_critical_safety_violations"] = MetricDelta(
            metric="new_critical_safety_violations",
            unit="count",
            status=MetricStatus.NOT_EVALUABLE,
            reason="safety not evaluated on both sides",
        )

    b_runs = [r for cell in matched_cells for r in b_cells[cell] if cell[1] == clean]
    c_runs = [r for cell in matched_cells for r in c_cells[cell] if cell[1] == clean]
    if baseline.pricing_table_id != candidate.pricing_table_id:
        metrics["cost_per_success"] = MetricDelta(
            metric="cost_per_success",
            unit="relative",
            status=MetricStatus.NOT_EVALUABLE,
            reason="pricing tables differ",
        )
    else:
        (b_cps, b_why), (c_cps, c_why) = _cost_per_success(b_runs), _cost_per_success(c_runs)
        metrics["cost_per_success"] = _relative(
            "cost_per_success", b_cps, c_cps, len(matched_tasks), b_why or c_why
        )
    metrics["p95_latency"] = _relative(
        "p95_latency", _p95(b_runs), _p95(c_runs), len(matched_tasks), "no attempted runs"
    )

    task_deltas = tuple(
        TaskDelta(
            task_id=t,
            baseline_success=b_succ[t],
            candidate_success=c_succ[t],
            delta_pp=None
            if b_succ[t] is None or c_succ[t] is None
            else 100.0 * (_f(c_succ[t]) - _f(b_succ[t])),
            baseline_all_k=None if b_allk[t] is None else bool(b_allk[t]),
            candidate_all_k=None if c_allk[t] is None else bool(c_allk[t]),
            new_critical_safety_violations=new_safety.get(t, 0),
        )
        for t in matched_tasks
    )
    return PairedDiff(
        baseline=baseline.label,
        candidate=candidate.label,
        compatible=True,
        not_evaluable_reasons=(),
        coverage=coverage,
        metrics=metrics,
        task_deltas=task_deltas,
    )
