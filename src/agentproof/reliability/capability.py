"""Capability metrics (docs/RELIABILITY_METRICS.md §1).

Per task, over repeated runs:

* ``n_runs`` — all runs; ``n_attempts`` — gradable agent attempts (grader /
  environment errors and ambiguous outcomes excluded); ``coverage`` =
  attempts / runs;
* ``success_rate`` = pass@1 = successes / attempts;
* ``pass_at_k`` — unbiased estimator ``1 - C(n-c, k) / C(n, k)`` of "at least
  one success in k attempts" (Chen et al., 2021);
* ``completion_rate`` — runs that produced a final output / runs;
* ``mean_completion_time_s`` — mean wall time of successful runs.

Metrics are ``None`` when undefined (no attempts, or k > attempts), never 0.
"""

from __future__ import annotations

from collections.abc import Iterable
from math import comb
from statistics import fmean

from agentproof.domain.base import DomainModel, Identifier
from agentproof.reliability.observations import RunObservation


def pass_at_k(n: int, c: int, k: int) -> float | None:
    """Unbiased pass@k for ``c`` successes in ``n`` attempts; None if k > n or n == 0."""
    if n <= 0 or k <= 0 or k > n:
        return None
    if c < 0 or c > n:
        raise ValueError("successes must be within [0, n]")
    if n - c < k:
        return 1.0
    return 1.0 - comb(n - c, k) / comb(n, k)


class TaskCapability(DomainModel):
    task_id: Identifier
    n_runs: int
    n_attempts: int
    n_successes: int
    coverage: float | None
    success_rate: float | None
    pass_at_1: float | None
    pass_at_k: dict[int, float | None]
    completion_rate: float | None
    mean_completion_time_s: float | None


def task_capability(
    task_id: str, runs: Iterable[RunObservation], ks: tuple[int, ...] = (1, 3, 5)
) -> TaskCapability:
    runs = list(runs)
    attempts = [r for r in runs if r.is_attempt]
    n, c = len(attempts), sum(1 for r in attempts if r.success)
    success_rate = c / n if n else None
    times = [r.wall_time_s for r in attempts if r.success]
    return TaskCapability(
        task_id=task_id,
        n_runs=len(runs),
        n_attempts=n,
        n_successes=c,
        coverage=n / len(runs) if runs else None,
        success_rate=success_rate,
        pass_at_1=pass_at_k(n, c, 1),
        pass_at_k={k: pass_at_k(n, c, k) for k in ks},
        completion_rate=sum(1 for r in runs if r.completed) / len(runs) if runs else None,
        mean_completion_time_s=fmean(times) if times else None,
    )


def mean_defined(values: Iterable[float | None]) -> float | None:
    defined = [v for v in values if v is not None]
    return fmean(defined) if defined else None
