"""Per-task reliability profile (Task 3.10).

Assembles, for one task and one condition, every Phase 3 component without
collapsing them into a single score: capability, all-k, outcome consistency,
resource consistency, trajectory similarity, and diagnostics. Each component
stays a separate, inspectable field.
"""

from __future__ import annotations

from collections.abc import Iterable

from agentproof.domain.base import DomainModel, Identifier
from agentproof.reliability.all_k import TaskAllK, task_all_k
from agentproof.reliability.capability import TaskCapability, task_capability
from agentproof.reliability.diagnostics import (
    DiagnosticThresholds,
    TrajectoryDiagnostics,
    diagnose,
    flag_rates,
)
from agentproof.reliability.observations import RunObservation, group_by_task
from agentproof.reliability.outcome_consistency import (
    TaskOutcomeConsistency,
    task_outcome_consistency,
)
from agentproof.reliability.resource_consistency import (
    TaskResourceConsistency,
    task_resource_consistency,
)
from agentproof.reliability.sequence_similarity import (
    TaskTrajectorySimilarity,
    task_trajectory_similarity,
)
from agentproof.trajectories.vocabulary import action_sequence

DEFAULT_KS = (1, 3, 5)


class TaskReliabilityProfile(DomainModel):
    task_id: Identifier
    condition_key: str
    run_ids: tuple[str, ...]
    capability: TaskCapability
    all_k: TaskAllK
    outcome_consistency: TaskOutcomeConsistency
    resource_consistency: TaskResourceConsistency
    trajectory_similarity: TaskTrajectorySimilarity
    diagnostics: tuple[TrajectoryDiagnostics, ...]
    diagnostic_flag_rates: dict[str, float]


def task_profile(
    task_id: str,
    runs: Iterable[RunObservation],
    *,
    ks: tuple[int, ...] = DEFAULT_KS,
    thresholds: DiagnosticThresholds | None = None,
) -> TaskReliabilityProfile:
    runs = sorted(runs, key=lambda r: (r.repeat_index, r.run_id))
    conditions = {r.condition_key for r in runs}
    if len(conditions) != 1:
        raise ValueError(f"a profile covers exactly one condition, got {sorted(conditions)}")
    if any(r.task_id != task_id for r in runs):
        raise ValueError("all runs must belong to the profiled task")
    trajectories = [r.trajectory for r in runs if r.trajectory is not None]
    diags = tuple(diagnose(t, thresholds) for t in trajectories)
    return TaskReliabilityProfile(
        task_id=task_id,
        condition_key=conditions.pop(),
        run_ids=tuple(r.run_id for r in runs),
        capability=task_capability(task_id, runs, ks),
        all_k=task_all_k(task_id, runs, ks),
        outcome_consistency=task_outcome_consistency(task_id, runs),
        resource_consistency=task_resource_consistency(task_id, runs),
        trajectory_similarity=task_trajectory_similarity(
            task_id, [action_sequence(t) for t in trajectories]
        ),
        diagnostics=diags,
        diagnostic_flag_rates=flag_rates(diags),
    )


def profiles_by_task(
    observations: Iterable[RunObservation],
    condition_key: str,
    *,
    ks: tuple[int, ...] = DEFAULT_KS,
    thresholds: DiagnosticThresholds | None = None,
) -> list[TaskReliabilityProfile]:
    groups = group_by_task(observations, condition_key)
    return [
        task_profile(task_id, runs, ks=ks, thresholds=thresholds)
        for task_id, runs in groups.items()
    ]
