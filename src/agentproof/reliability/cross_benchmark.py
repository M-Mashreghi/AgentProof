"""Cross-benchmark reliability comparison (Task 7.10).

Benchmarks differ in task structure (binary vs rubric scoring, short vs long
horizon, QA vs tool vs code vs GUI vs terminal interaction), so a single
averaged number across them is misleading. This module:

* builds a per-benchmark **dimension profile** from immutable run
  observations — capability, consistency, all-k, infrastructure-error rate,
  cost per success — each with a task-level bootstrap CI and its ``n``;
* lays profiles **side by side per dimension**; a pooled value is produced
  only for groups of benchmarks whose ``TaskStructure`` and metric definition
  match exactly, and otherwise is withheld with an explicit reason;
* compares two agents **within each benchmark** (deltas and CIs on the same
  tasks) and summarises the cross-benchmark picture as direction counts
  (better / worse / inconclusive), never as an averaged delta;
* refuses to merge the same benchmark id at different versions.
"""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Callable, Iterable, Mapping, Sequence
from decimal import Decimal

from agentproof.domain.base import DomainModel, Identifier
from agentproof.reliability.all_k import pass_hat_k
from agentproof.reliability.observations import RunObservation, group_by_task
from agentproof.reliability.outcome_consistency import task_outcome_consistency
from agentproof.statistics.bootstrap import BootstrapCI, bootstrap_tasks

DIMENSIONS = ("capability", "consistency", "all_k", "infra_error_rate")
METRIC_VERSION = 1


Metric = Callable[[Sequence[RunObservation]], float | None]
Pair = tuple[Sequence[RunObservation], Sequence[RunObservation]]


class IncompatibleBenchmarksError(ValueError):
    pass


class TaskStructure(DomainModel):
    scoring: str  # binary | rubric
    horizon: str  # short | long
    interaction: str  # qa | tool | code | gui | terminal


class DimensionValue(DomainModel):
    estimate: float | None
    low: float | None
    high: float | None
    n_tasks: int


class BenchmarkProfile(DomainModel):
    benchmark_id: Identifier
    benchmark_version: int
    agent_id: str
    structure: TaskStructure
    runs_per_task: int
    k: int
    metric_version: int = METRIC_VERSION
    dimensions: dict[str, DimensionValue]
    cost_per_success_usd: Decimal | None
    cost_known: bool


def _ci(ci: BootstrapCI) -> DimensionValue:
    return DimensionValue(estimate=ci.estimate, low=ci.low, high=ci.high, n_tasks=ci.n_tasks)


def _capability(runs: Sequence[RunObservation]) -> float | None:
    attempts = [r for r in runs if r.is_attempt]
    return sum(r.success for r in attempts) / len(attempts) if attempts else None


def _consistency(runs: Sequence[RunObservation]) -> float | None:
    return task_outcome_consistency("t", runs).outcome_agreement


def _all_k(k: int) -> Metric:
    def metric(runs: Sequence[RunObservation]) -> float | None:
        attempts = [r for r in runs if r.is_attempt]
        return pass_hat_k(len(attempts), sum(r.success for r in attempts), k)

    return metric


def _infra(runs: Sequence[RunObservation]) -> float | None:
    return sum(not r.is_attempt for r in runs) / len(runs) if runs else None


def _metrics(k: int) -> dict[str, Metric]:
    return {
        "capability": _capability,
        "consistency": _consistency,
        "all_k": _all_k(k),
        "infra_error_rate": _infra,
    }


def benchmark_profile(
    benchmark_id: str,
    benchmark_version: int,
    agent_id: str,
    structure: TaskStructure,
    observations: Iterable[RunObservation],
    *,
    k: int = 3,
    n_boot: int = 1000,
    seed: int = 0,
) -> BenchmarkProfile:
    by_task = group_by_task(observations)
    if not by_task:
        raise ValueError(f"{benchmark_id}: no observations")
    runs_per_task = min(len(v) for v in by_task.values())
    metrics = _metrics(k)
    dims = {
        name: _ci(bootstrap_tasks(by_task, fn, n_boot=n_boot, seed=seed))
        for name, fn in metrics.items()
    }
    all_runs = [r for runs in by_task.values() for r in runs]
    costs = [r.cost_usd for r in all_runs]
    known = all(c is not None for c in costs)
    successes = sum(r.success for r in all_runs if r.is_attempt)
    cps = None
    if known and successes:
        cps = sum((c for c in costs if c is not None), Decimal(0)) / successes
    return BenchmarkProfile(
        benchmark_id=benchmark_id,
        benchmark_version=benchmark_version,
        agent_id=agent_id,
        structure=structure,
        runs_per_task=runs_per_task,
        k=k,
        dimensions=dims,
        cost_per_success_usd=cps,
        cost_known=known,
    )


class DimensionRow(DomainModel):
    dimension: str
    per_benchmark: dict[str, DimensionValue]
    pooled: dict[str, float | None]  # structure-group key -> pooled estimate
    withheld_reason: str | None


class CrossBenchmarkReport(DomainModel):
    agent_id: str
    benchmarks: tuple[str, ...]
    structures: dict[str, TaskStructure]
    rows: tuple[DimensionRow, ...]
    cost_per_success_usd: dict[str, Decimal | None]
    notes: tuple[str, ...]


def _key(p: BenchmarkProfile) -> str:
    return f"{p.benchmark_id}@{p.benchmark_version}"


def _group(p: BenchmarkProfile) -> str:
    s = p.structure
    return f"{s.scoring}/{s.horizon}/{s.interaction}/k{p.k}/m{p.metric_version}"


def _check_versions(profiles: Sequence[BenchmarkProfile]) -> None:
    versions: dict[str, set[int]] = defaultdict(set)
    for p in profiles:
        versions[p.benchmark_id].add(p.benchmark_version)
    mixed = sorted(b for b, v in versions.items() if len(v) > 1)
    if mixed:
        raise IncompatibleBenchmarksError(f"benchmarks at several versions: {mixed}")


def compare_benchmarks(profiles: Sequence[BenchmarkProfile]) -> CrossBenchmarkReport:
    """Side-by-side dimension profiles for one agent across benchmarks."""
    if not profiles:
        raise ValueError("no profiles")
    agents = {p.agent_id for p in profiles}
    if len(agents) != 1:
        raise IncompatibleBenchmarksError(f"profiles mix agents {sorted(agents)}")
    _check_versions(profiles)
    if len({_key(p) for p in profiles}) != len(profiles):
        raise IncompatibleBenchmarksError("duplicate benchmark profiles")
    groups: dict[str, list[BenchmarkProfile]] = defaultdict(list)
    for p in profiles:
        groups[_group(p)].append(p)
    rows = []
    for dim in DIMENSIONS:
        pooled: dict[str, float | None] = {}
        for gkey, members in sorted(groups.items()):
            if len(members) < 2:
                continue
            vals = [m.dimensions[dim] for m in members]
            if any(v.estimate is None for v in vals):
                pooled[gkey] = None
                continue
            n = sum(v.n_tasks for v in vals)
            pooled[gkey] = sum((v.estimate or 0.0) * v.n_tasks for v in vals) / n if n else None
        reason = None
        if not pooled:
            reason = "no two benchmarks share a task structure and metric definition"
        rows.append(
            DimensionRow(
                dimension=dim,
                per_benchmark={_key(p): p.dimensions[dim] for p in profiles},
                pooled=pooled,
                withheld_reason=reason,
            )
        )
    notes = []
    if len(groups) > 1:
        notes.append(
            f"{len(groups)} incompatible task structures: no cross-structure average is reported"
        )
    if any(not p.cost_known for p in profiles):
        notes.append("unknown costs are reported as missing, never zero")
    return CrossBenchmarkReport(
        agent_id=next(iter(agents)),
        benchmarks=tuple(_key(p) for p in profiles),
        structures={_key(p): p.structure for p in profiles},
        rows=tuple(rows),
        cost_per_success_usd={_key(p): p.cost_per_success_usd for p in profiles},
        notes=tuple(notes),
    )


class AgentDelta(DomainModel):
    benchmark: str
    dimension: str
    delta: float | None
    low: float | None
    high: float | None
    direction: str  # better | worse | inconclusive | undefined


class AgentComparison(DomainModel):
    candidate: str
    baseline: str
    deltas: tuple[AgentDelta, ...]
    direction_counts: dict[str, dict[str, int]]  # dimension -> direction -> count


LOWER_IS_BETTER = frozenset({"infra_error_rate"})


def _paired(fn: Metric) -> Callable[[Sequence[Pair]], float | None]:
    def diff(pairs: Sequence[Pair]) -> float | None:
        c_runs, b_runs = pairs[0]
        c, b = fn(c_runs), fn(b_runs)
        return None if c is None or b is None else c - b

    return diff


def compare_agents(
    candidate: Mapping[str, Sequence[RunObservation]],
    baseline: Mapping[str, Sequence[RunObservation]],
    *,
    candidate_id: str,
    baseline_id: str,
    k: int = 3,
    n_boot: int = 1000,
    seed: int = 0,
) -> AgentComparison:
    """Within-benchmark paired deltas (same tasks), then direction counts across benchmarks."""
    if set(candidate) != set(baseline):
        raise IncompatibleBenchmarksError("agents were not run on the same benchmarks")
    metrics = _metrics(k)
    deltas = []
    counts: dict[str, dict[str, int]] = {
        d: {"better": 0, "worse": 0, "inconclusive": 0, "undefined": 0} for d in DIMENSIONS
    }
    for bench in sorted(candidate):
        cand, base = group_by_task(candidate[bench]), group_by_task(baseline[bench])
        if set(cand) != set(base):
            raise IncompatibleBenchmarksError(f"{bench}: agents ran different task sets")
        pairs = {t: (cand[t], base[t]) for t in cand}
        for dim, fn in metrics.items():
            ci = bootstrap_tasks(
                {t: [p] for t, p in pairs.items()},
                _paired(fn),
                n_boot=n_boot,
                seed=seed,
                resample_runs=False,
            )
            if ci.estimate is None or ci.low is None or ci.high is None:
                direction = "undefined"
            else:
                sign = -1 if dim in LOWER_IS_BETTER else 1
                lo, hi = sorted((sign * ci.low, sign * ci.high))
                direction = "better" if lo > 0 else "worse" if hi < 0 else "inconclusive"
            counts[dim][direction] += 1
            deltas.append(
                AgentDelta(
                    benchmark=bench,
                    dimension=dim,
                    delta=ci.estimate,
                    low=ci.low,
                    high=ci.high,
                    direction=direction,
                )
            )
    return AgentComparison(
        candidate=candidate_id,
        baseline=baseline_id,
        deltas=tuple(deltas),
        direction_counts=counts,
    )
