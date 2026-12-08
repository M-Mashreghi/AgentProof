"""Task-level bootstrap confidence intervals (Task 6.6).

Benchmark-level uncertainty comes from the *task* sample, and repeated runs are
nested within tasks, so runs are never resampled as if independent across
tasks. ``bootstrap_tasks``:

1. resamples tasks with replacement;
2. optionally (``resample_runs=True``, two-stage) resamples each drawn task's
   own runs with replacement;
3. computes the per-task metric with ``task_metric`` (e.g. success rate, pass^k)
   and averages over tasks (uniform task weights, the same estimator as the
   point estimate);

and reports a percentile interval. Tasks whose metric is undefined are
excluded from the estimate and listed. Resampling is seeded and deterministic.
``bootstrap_metric`` is the single-stage version for per-task values already
computed (e.g. ``MetricAggregate.per_task``).
"""

from __future__ import annotations

import random
from collections.abc import Callable, Mapping, Sequence
from typing import TypeVar

from agentproof.domain.base import DomainModel

T = TypeVar("T")


class BootstrapCI(DomainModel):
    estimate: float | None
    low: float | None
    high: float | None
    confidence: float
    n_tasks: int
    excluded_tasks: tuple[str, ...]
    n_boot: int
    seed: int
    method: str


def _percentile(sorted_values: Sequence[float], q: float) -> float:
    if not sorted_values:
        raise ValueError("no values")
    pos = q * (len(sorted_values) - 1)
    lo = int(pos)
    hi = min(lo + 1, len(sorted_values) - 1)
    frac = pos - lo
    return sorted_values[lo] * (1 - frac) + sorted_values[hi] * frac


def _mean(values: Sequence[float]) -> float | None:
    return sum(values) / len(values) if values else None


def bootstrap_tasks(
    runs_by_task: Mapping[str, Sequence[T]],
    task_metric: Callable[[Sequence[T]], float | None],
    *,
    n_boot: int = 2000,
    confidence: float = 0.95,
    seed: int = 0,
    resample_runs: bool = True,
) -> BootstrapCI:
    if n_boot < 1:
        raise ValueError("n_boot must be >= 1")
    if not 0 < confidence < 1:
        raise ValueError("confidence must be in (0, 1)")
    values = {t: task_metric(list(runs)) for t, runs in sorted(runs_by_task.items())}
    excluded = tuple(t for t, v in values.items() if v is None or not runs_by_task[t])
    tasks = [t for t in values if t not in excluded]
    estimate = _mean([v for t, v in values.items() if t in tasks and v is not None])
    method = "two_stage_percentile" if resample_runs else "task_percentile"
    if not tasks:
        return BootstrapCI(
            estimate=None,
            low=None,
            high=None,
            confidence=confidence,
            n_tasks=0,
            excluded_tasks=excluded,
            n_boot=n_boot,
            seed=seed,
            method=method,
        )
    rng = random.Random(seed)
    stats: list[float] = []
    for _ in range(n_boot):
        draw: list[float] = []
        for _ in tasks:
            t = tasks[rng.randrange(len(tasks))]
            runs = list(runs_by_task[t])
            if resample_runs:
                runs = [runs[rng.randrange(len(runs))] for _ in runs]
                v = task_metric(runs)
            else:
                v = values[t]
            if v is not None:
                draw.append(v)
        m = _mean(draw)
        if m is not None:
            stats.append(m)
    stats.sort()
    alpha = (1 - confidence) / 2
    return BootstrapCI(
        estimate=estimate,
        low=_percentile(stats, alpha) if stats else None,
        high=_percentile(stats, 1 - alpha) if stats else None,
        confidence=confidence,
        n_tasks=len(tasks),
        excluded_tasks=excluded,
        n_boot=n_boot,
        seed=seed,
        method=method,
    )


def bootstrap_metric(
    per_task: Mapping[str, float | None],
    *,
    n_boot: int = 2000,
    confidence: float = 0.95,
    seed: int = 0,
) -> BootstrapCI:
    runs: dict[str, list[float | None]] = {t: [v] for t, v in per_task.items()}

    def first(values: Sequence[float | None]) -> float | None:
        return values[0]

    return bootstrap_tasks(
        runs, first, n_boot=n_boot, confidence=confidence, seed=seed, resample_runs=False
    )


def success_rate(outcomes: Sequence[bool]) -> float | None:
    return sum(outcomes) / len(outcomes) if outcomes else None
