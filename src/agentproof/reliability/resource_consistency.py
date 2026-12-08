"""Resource consistency across repeated runs (Task 3.5).

For tokens, tool calls, retries, wall time, and cost: mean, population standard
deviation, and coefficient of variation (std / mean; ``None`` when the mean is 0).
Cost statistics are ``None`` if any run's cost is unknown.
"""

from __future__ import annotations

from collections.abc import Iterable
from statistics import fmean, pstdev

from agentproof.domain.base import DomainModel, Identifier
from agentproof.reliability.observations import RunObservation


class Dispersion(DomainModel):
    n: int
    mean: float | None
    std: float | None
    cv: float | None


def dispersion(values: list[float] | None) -> Dispersion:
    if not values:
        return Dispersion(n=0, mean=None, std=None, cv=None)
    mean = fmean(values)
    std = pstdev(values)
    return Dispersion(n=len(values), mean=mean, std=std, cv=(std / mean) if mean else None)


RESOURCES = ("tokens", "tool_calls", "retries", "wall_time_s", "cost_usd")


class TaskResourceConsistency(DomainModel):
    task_id: Identifier
    resources: dict[str, Dispersion]
    unknown_cost_runs: int


def task_resource_consistency(
    task_id: str, runs: Iterable[RunObservation]
) -> TaskResourceConsistency:
    runs = list(runs)
    costs = [r.cost_usd for r in runs]
    unknown = sum(1 for c in costs if c is None)
    resources = {
        "tokens": dispersion([float(r.tokens) for r in runs]),
        "tool_calls": dispersion([float(r.tool_calls) for r in runs]),
        "retries": dispersion([float(r.retries) for r in runs]),
        "wall_time_s": dispersion([r.wall_time_s for r in runs]),
        "cost_usd": dispersion(None if unknown else [float(c) for c in costs if c is not None]),
    }
    return TaskResourceConsistency(task_id=task_id, resources=resources, unknown_cost_runs=unknown)
