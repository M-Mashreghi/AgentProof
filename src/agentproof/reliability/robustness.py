"""Matched robustness degradation report (Task 4.12).

Compares each perturbation or fault arm with the baseline arm on **matched
pairs**: same task, same repeat index, same run seed. Only pairs where both
runs are agent attempts (``agent_success``/``agent_failure``) count; pairs with
a grader or environment error on either side are excluded and counted, never
scored as agent failures.

Per arm:

* ``baseline_success`` / ``arm_success`` — success rates over the matched pairs;
* ``degradation`` = mean over tasks of (baseline success − arm success) per task
  (uniform task weighting; tasks without a matched pair are excluded);
* ``relative_degradation`` = degradation / baseline success (``None`` if 0);
* paired counts (both succeed / only baseline / only arm / neither);
* resource overhead per pair (tokens, wall time, cost; cost is ``None`` when any
  paired cost is unknown).

Each arm is reported separately with its kind (perturbation/fault) and
semantic class. Semantics-changing arms measure something else (the task
changed) and are never pooled with preserving arms; there is no pooled score.
"""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Callable, Iterable, Mapping, Sequence
from decimal import Decimal

from agentproof.domain.base import DomainModel
from agentproof.domain.conditions import SemanticClass
from agentproof.reliability.observations import RunObservation

FORMULA = (
    "degradation = mean_t[ success_rate_t(baseline) - success_rate_t(arm) ] over tasks with "
    ">=1 matched attempt pair (pair = same task, repeat_index, seed); uniform task weights"
)

ArmOf = Callable[[RunObservation], str]


class ArmInfo(DomainModel):
    name: str
    kind: str  # "perturbation" | "fault" | "mixed"
    semantic_class: SemanticClass | None = None


class ArmComparison(DomainModel):
    arm: ArmInfo
    n_tasks: int
    n_pairs: int
    excluded_pairs: int
    unmatched_runs: int
    baseline_success: float | None
    arm_success: float | None
    degradation: float | None
    relative_degradation: float | None
    both_success: int
    baseline_only: int
    arm_only: int
    neither: int
    per_task_degradation: dict[str, float]
    mean_token_overhead: float | None
    mean_wall_time_overhead_s: float | None
    mean_cost_overhead_usd: Decimal | None


class RobustnessReport(DomainModel):
    baseline_arm: str
    formula: str = FORMULA
    arms: tuple[ArmComparison, ...]

    def arm(self, name: str) -> ArmComparison:
        for comparison in self.arms:
            if comparison.arm.name == name:
                return comparison
        raise KeyError(name)


def arm_lookup(condition_names: Mapping[str, str]) -> ArmOf:
    """Map ``condition_key`` -> arm name (e.g. from ``StudyCondition.key``/``name``)."""

    def arm_of(obs: RunObservation) -> str:
        return condition_names[obs.condition_key]

    return arm_of


def _mean(values: Sequence[float]) -> float | None:
    return sum(values) / len(values) if values else None


def compare_arm(
    baseline: Iterable[RunObservation],
    arm_runs: Iterable[RunObservation],
    info: ArmInfo,
) -> ArmComparison:
    base = {(o.task_id, o.repeat_index, o.seed): o for o in baseline}
    arm = {(o.task_id, o.repeat_index, o.seed): o for o in arm_runs}
    matched = sorted(set(base) & set(arm))
    unmatched = len(set(base) ^ set(arm))
    excluded = 0
    per_task: dict[str, list[tuple[bool, bool]]] = defaultdict(list)
    tokens: list[float] = []
    wall: list[float] = []
    costs: list[Decimal | None] = []
    for key in matched:
        b, a = base[key], arm[key]
        if not (b.is_attempt and a.is_attempt):
            excluded += 1
            continue
        per_task[key[0]].append((b.success, a.success))
        tokens.append(a.tokens - b.tokens)
        wall.append(a.wall_time_s - b.wall_time_s)
        costs.append(None if a.cost_usd is None or b.cost_usd is None else a.cost_usd - b.cost_usd)
    pairs = [p for ps in per_task.values() for p in ps]
    deltas = {
        task: sum(b for b, _ in ps) / len(ps) - sum(a for _, a in ps) / len(ps)
        for task, ps in sorted(per_task.items())
    }
    base_rate = _mean([float(b) for b, _ in pairs])
    degradation = _mean(list(deltas.values()))
    known_costs = [c for c in costs if c is not None]
    return ArmComparison(
        arm=info,
        n_tasks=len(deltas),
        n_pairs=len(pairs),
        excluded_pairs=excluded,
        unmatched_runs=unmatched,
        baseline_success=base_rate,
        arm_success=_mean([float(a) for _, a in pairs]),
        degradation=degradation,
        relative_degradation=(
            degradation / base_rate if degradation is not None and base_rate else None
        ),
        both_success=sum(1 for b, a in pairs if b and a),
        baseline_only=sum(1 for b, a in pairs if b and not a),
        arm_only=sum(1 for b, a in pairs if a and not b),
        neither=sum(1 for b, a in pairs if not b and not a),
        per_task_degradation=deltas,
        mean_token_overhead=_mean(tokens),
        mean_wall_time_overhead_s=_mean(wall),
        mean_cost_overhead_usd=(
            sum(known_costs, Decimal(0)) / len(known_costs)
            if costs and len(known_costs) == len(costs)
            else None
        ),
    )


def robustness_report(
    observations: Iterable[RunObservation],
    arm_of: ArmOf,
    arms: Sequence[ArmInfo],
    *,
    baseline_arm: str = "baseline",
) -> RobustnessReport:
    groups: dict[str, list[RunObservation]] = defaultdict(list)
    for obs in observations:
        groups[arm_of(obs)].append(obs)
    if baseline_arm not in groups:
        raise ValueError("no baseline runs to compare against")
    known = {a.name for a in arms} | {baseline_arm}
    unknown = sorted(set(groups) - known)
    if unknown:
        raise ValueError(f"observations from undeclared arms: {unknown}")
    return RobustnessReport(
        baseline_arm=baseline_arm,
        arms=tuple(
            compare_arm(groups[baseline_arm], groups.get(info.name, []), info)
            for info in arms
            if info.name != baseline_arm
        ),
    )
