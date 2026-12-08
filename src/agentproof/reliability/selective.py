"""Risk–coverage and selective prediction (Task 4.4).

Runs are sorted by confidence (descending; ties keep a deterministic order).
Accepting the top ``m`` runs gives coverage ``m/n`` and risk = failure rate
among accepted runs.

* ``aurc`` — mean risk over m = 1..n (area under the risk–coverage curve);
* ``optimal_aurc`` — the same for an oracle ordering (all successes first);
* ``e_aurc`` = aurc − optimal_aurc (excess AURC; 0 is perfect ranking).

Abstention simulation is leakage-safe: ``split_by_task`` puts every run of a
task on one side, ``select_threshold`` picks the lowest confidence threshold
whose validation risk is ≤ the target (maximizing coverage), and
``apply_threshold`` reports coverage and risk on the held-out test runs. The
test set is never used to choose the threshold.
"""

from __future__ import annotations

import random
from collections.abc import Sequence

from agentproof.domain.base import DomainModel
from agentproof.reliability.observations import RunObservation


class RiskCoveragePoint(DomainModel):
    coverage: float
    risk: float
    threshold: float


class RiskCoverageReport(DomainModel):
    n: int
    curve: tuple[RiskCoveragePoint, ...]
    aurc: float | None
    optimal_aurc: float | None
    e_aurc: float | None


def _curve(conf: Sequence[float], succ: Sequence[bool]) -> list[RiskCoveragePoint]:
    order = sorted(range(len(conf)), key=lambda i: (-conf[i], i))
    points, failures = [], 0
    for m, i in enumerate(order, 1):
        failures += not succ[i]
        points.append(
            RiskCoveragePoint(coverage=m / len(conf), risk=failures / m, threshold=conf[i])
        )
    return points


def risk_coverage(conf: Sequence[float], succ: Sequence[bool]) -> RiskCoverageReport:
    if len(conf) != len(succ):
        raise ValueError("length mismatch")
    if not conf:
        return RiskCoverageReport(n=0, curve=(), aurc=None, optimal_aurc=None, e_aurc=None)
    curve = _curve(conf, succ)
    aurc = sum(p.risk for p in curve) / len(curve)
    oracle = [1.0 if s else 0.0 for s in succ]
    optimal = sum(p.risk for p in _curve(oracle, succ)) / len(curve)
    return RiskCoverageReport(
        n=len(conf), curve=tuple(curve), aurc=aurc, optimal_aurc=optimal, e_aurc=aurc - optimal
    )


def split_by_task(
    observations: Sequence[RunObservation], validation_fraction: float = 0.5, seed: int = 0
) -> tuple[list[RunObservation], list[RunObservation]]:
    if not 0 < validation_fraction < 1:
        raise ValueError("validation_fraction must be in (0, 1)")
    tasks = sorted({o.task_id for o in observations})
    random.Random(seed).shuffle(tasks)
    n_val = max(1, round(len(tasks) * validation_fraction)) if len(tasks) > 1 else 0
    val_tasks = set(tasks[:n_val])
    val = [o for o in observations if o.task_id in val_tasks]
    test = [o for o in observations if o.task_id not in val_tasks]
    return val, test


class AbstentionResult(DomainModel):
    target_risk: float
    threshold: float | None
    validation_coverage: float
    validation_risk: float | None
    test_n: int
    test_coverage: float | None
    test_risk: float | None


def select_threshold(
    conf: Sequence[float], succ: Sequence[bool], target_risk: float
) -> tuple[float | None, float, float | None]:
    """Lowest threshold whose accepted-set risk ≤ target; (threshold, coverage, risk)."""
    best: tuple[float | None, float, float | None] = (None, 0.0, None)
    for p in _curve(conf, succ) if conf else []:
        if p.risk <= target_risk:
            best = (p.threshold, p.coverage, p.risk)
    return best


def apply_threshold(
    conf: Sequence[float], succ: Sequence[bool], threshold: float | None
) -> tuple[float | None, float | None]:
    if not conf:
        return None, None
    if threshold is None:
        return 0.0, None
    accepted = [s for c, s in zip(conf, succ, strict=True) if c >= threshold]
    coverage = len(accepted) / len(conf)
    risk = (sum(1 for s in accepted if not s) / len(accepted)) if accepted else None
    return coverage, risk


def simulate_abstention(
    validation: tuple[Sequence[float], Sequence[bool]],
    test: tuple[Sequence[float], Sequence[bool]],
    target_risk: float,
) -> AbstentionResult:
    threshold, val_cov, val_risk = select_threshold(*validation, target_risk)
    test_cov, test_risk = apply_threshold(*test, threshold)
    return AbstentionResult(
        target_risk=target_risk,
        threshold=threshold,
        validation_coverage=val_cov,
        validation_risk=val_risk,
        test_n=len(test[0]),
        test_coverage=test_cov,
        test_risk=test_risk,
    )
