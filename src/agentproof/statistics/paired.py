"""Paired agent / policy comparison (Task 6.7).

Compares system B against system A on **matched** units: the same task under
the same condition key (perturbation / fault / recovery). Per matched unit the
difference is ``rate_B - rate_A`` of the chosen per-unit metric (default
success rate over agent attempts; grader/environment errors excluded).

* the two systems must share the benchmark comparability key (benchmark,
  split, adapter, environment and grader versions); otherwise the comparison
  is refused rather than silently pairing incompatible versions;
* coverage is explicit: matched units, units only A or only B ran, and units
  without a defined metric on either side;
* the mean paired difference gets a seeded two-stage bootstrap CI that
  resamples matched units and, within each, each system's runs independently;
* per-unit wins/losses/ties and an exact two-sided sign-test p-value are
  reported as a robustness check, not as a significance claim on their own.
"""

from __future__ import annotations

import math
import random
from collections import defaultdict
from collections.abc import Callable, Iterable, Sequence

from agentproof.domain.base import DomainModel
from agentproof.reliability.observations import RunObservation
from agentproof.statistics.bootstrap import percentile

UnitMetric = Callable[[Sequence[RunObservation]], float | None]


class IncompatibleComparisonError(ValueError):
    pass


def attempt_success_rate(runs: Sequence[RunObservation]) -> float | None:
    attempts = [r for r in runs if r.is_attempt]
    return sum(r.success for r in attempts) / len(attempts) if attempts else None


class PairedComparison(DomainModel):
    system_a: str
    system_b: str
    comparability_key: str
    matched_units: int
    only_a: tuple[str, ...]
    only_b: tuple[str, ...]
    undefined_units: tuple[str, ...]
    mean_a: float | None
    mean_b: float | None
    mean_difference: float | None
    ci_low: float | None
    ci_high: float | None
    confidence: float
    wins_b: int
    losses_b: int
    ties: int
    sign_test_p: float | None
    per_unit_difference: dict[str, float]


def _units(runs: Iterable[RunObservation]) -> dict[str, list[RunObservation]]:
    out: dict[str, list[RunObservation]] = defaultdict(list)
    for r in runs:
        out[f"{r.task_id}|{r.condition_key}"].append(r)
    return dict(out)


def _sign_test(wins: int, losses: int) -> float | None:
    n = wins + losses
    if n == 0:
        return None
    k = min(wins, losses)
    tail: float = sum(math.comb(n, i) for i in range(k + 1)) / float(2**n)
    return min(1.0, 2 * tail)


def compare_paired(
    system_a: str,
    runs_a: Iterable[RunObservation],
    key_a: str,
    system_b: str,
    runs_b: Iterable[RunObservation],
    key_b: str,
    *,
    metric: UnitMetric = attempt_success_rate,
    n_boot: int = 2000,
    confidence: float = 0.95,
    seed: int = 0,
) -> PairedComparison:
    if key_a != key_b:
        raise IncompatibleComparisonError(
            f"{system_a} and {system_b} ran incompatible benchmark versions"
        )
    ua, ub = _units(runs_a), _units(runs_b)
    common = sorted(set(ua) & set(ub))
    diffs: dict[str, float] = {}
    va: dict[str, float] = {}
    vb: dict[str, float] = {}
    undefined = []
    for unit in common:
        a, b = metric(ua[unit]), metric(ub[unit])
        if a is None or b is None:
            undefined.append(unit)
            continue
        va[unit], vb[unit], diffs[unit] = a, b, b - a
    units = list(diffs)
    rng = random.Random(seed)
    stats: list[float] = []
    if units:
        for _ in range(n_boot):
            draw = []
            for _ in units:
                u = units[rng.randrange(len(units))]
                ra = [ua[u][rng.randrange(len(ua[u]))] for _ in ua[u]]
                rb = [ub[u][rng.randrange(len(ub[u]))] for _ in ub[u]]
                a, b = metric(ra), metric(rb)
                if a is not None and b is not None:
                    draw.append(b - a)
            if draw:
                stats.append(sum(draw) / len(draw))
    stats.sort()
    alpha = (1 - confidence) / 2
    wins = sum(1 for d in diffs.values() if d > 0)
    losses = sum(1 for d in diffs.values() if d < 0)

    def mean(values: Iterable[float]) -> float | None:
        vals = list(values)
        return sum(vals) / len(vals) if vals else None

    return PairedComparison(
        system_a=system_a,
        system_b=system_b,
        comparability_key=key_a,
        matched_units=len(units),
        only_a=tuple(sorted(set(ua) - set(ub))),
        only_b=tuple(sorted(set(ub) - set(ua))),
        undefined_units=tuple(undefined),
        mean_a=mean(va.values()),
        mean_b=mean(vb.values()),
        mean_difference=mean(diffs.values()),
        ci_low=percentile(stats, alpha) if stats else None,
        ci_high=percentile(stats, 1 - alpha) if stats else None,
        confidence=confidence,
        wins_b=wins,
        losses_b=losses,
        ties=len(diffs) - wins - losses,
        sign_test_p=_sign_test(wins, losses),
        per_unit_difference=diffs,
    )
