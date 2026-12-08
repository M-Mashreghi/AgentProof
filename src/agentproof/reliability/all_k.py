"""All-k repeated-success reliability (Task 3.3).

``pass_hat_k`` = ``C(c, k) / C(n, k)``: probability that k attempts drawn without
replacement *all* succeed (τ-bench pass^k). ``all_runs_succeeded`` is the observed
all-n indicator. Reported separately from pass@k: high pass@k can coexist with low
pass^k.
"""

from __future__ import annotations

from collections.abc import Iterable
from math import comb

from agentproof.domain.base import DomainModel, Identifier
from agentproof.reliability.observations import RunObservation


def pass_hat_k(n: int, c: int, k: int) -> float | None:
    if n <= 0 or k <= 0 or k > n:
        return None
    if c < 0 or c > n:
        raise ValueError("successes must be within [0, n]")
    return comb(c, k) / comb(n, k)


class TaskAllK(DomainModel):
    task_id: Identifier
    n_attempts: int
    n_successes: int
    pass_hat_k: dict[int, float | None]
    all_runs_succeeded: bool | None


def task_all_k(
    task_id: str, runs: Iterable[RunObservation], ks: tuple[int, ...] = (1, 3, 5)
) -> TaskAllK:
    attempts = [r for r in runs if r.is_attempt]
    n, c = len(attempts), sum(1 for r in attempts if r.success)
    return TaskAllK(
        task_id=task_id,
        n_attempts=n,
        n_successes=c,
        pass_hat_k={k: pass_hat_k(n, c, k) for k in ks},
        all_runs_succeeded=(c == n) if n else None,
    )
