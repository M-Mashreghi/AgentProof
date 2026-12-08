"""Cost / reliability Pareto analysis (Task 6.3).

Instead of one ranking, ``pareto_frontier`` returns the systems that are not
dominated on the declared objectives (e.g. maximise success rate and pass^k,
minimise cost per success and latency). System A dominates B when A is at least
as good on every objective and strictly better on one.

* every objective names its metric and direction; there is no weighting;
* a system with an undefined (``None``) objective value is listed as
  ``incomplete`` and left out of the comparison — unknown cost is never treated
  as zero or as infinitely expensive;
* systems compared must share a comparability key (e.g. benchmark version);
  mixing keys is rejected;
* for every dominated system the report lists who dominates it.

``cost_per_success`` is the economics helper: total known cost divided by
successes; ``None`` when any run's cost is unknown or there were no successes.
"""

from __future__ import annotations

from collections.abc import Iterable, Sequence
from decimal import Decimal
from typing import Literal

from agentproof.domain.base import DomainModel

Direction = Literal["max", "min"]


class Objective(DomainModel):
    metric: str
    direction: Direction


class SystemPoint(DomainModel):
    system_id: str
    comparability_key: str
    metrics: dict[str, float | None]


class ParetoReport(DomainModel):
    objectives: tuple[Objective, ...]
    frontier: tuple[str, ...]
    dominated_by: dict[str, tuple[str, ...]]
    incomplete: dict[str, tuple[str, ...]]


def _dominates(a: SystemPoint, b: SystemPoint, objectives: Sequence[Objective]) -> bool:
    better = False
    for o in objectives:
        x, y = a.metrics[o.metric], b.metrics[o.metric]
        assert x is not None and y is not None
        if o.direction == "min":
            x, y = -x, -y
        if x < y:
            return False
        if x > y:
            better = True
    return better


def pareto_frontier(
    systems: Iterable[SystemPoint], objectives: Sequence[Objective]
) -> ParetoReport:
    points = list(systems)
    if not objectives:
        raise ValueError("at least one objective is required")
    if len({o.metric for o in objectives}) != len(objectives):
        raise ValueError("duplicate objectives")
    if len({p.system_id for p in points}) != len(points):
        raise ValueError("duplicate system ids")
    keys = {p.comparability_key for p in points}
    if len(keys) > 1:
        raise ValueError(f"systems are not comparable (keys {sorted(keys)})")
    incomplete: dict[str, tuple[str, ...]] = {}
    complete = []
    for p in points:
        missing = tuple(o.metric for o in objectives if p.metrics.get(o.metric) is None)
        if missing:
            incomplete[p.system_id] = missing
        else:
            complete.append(p)
    dominated_by = {
        p.system_id: tuple(
            sorted(q.system_id for q in complete if q is not p and _dominates(q, p, objectives))
        )
        for p in complete
    }
    return ParetoReport(
        objectives=tuple(objectives),
        frontier=tuple(sorted(s for s, by in dominated_by.items() if not by)),
        dominated_by={s: by for s, by in sorted(dominated_by.items()) if by},
        incomplete=dict(sorted(incomplete.items())),
    )


def cost_per_success(costs: Sequence[Decimal | None], successes: int) -> Decimal | None:
    if successes <= 0 or any(c is None for c in costs):
        return None
    return sum((c for c in costs if c is not None), Decimal(0)) / successes
