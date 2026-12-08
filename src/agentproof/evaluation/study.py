"""Repeated-run study builder.

``RepeatedRunStudy`` expands tasks × conditions × K repeats into independent
``RunRequest`` s:

* each repeat gets its own seed from ``SeedPlan`` (labelled by task and repeat);
* seeds do **not** depend on the condition, so every condition of a task sees
  the same K seeds — conditions are matched on inputs and comparisons are paired;
* nothing from one run feeds another: requests carry only ids, seeds, and
  conditions, never outputs or answers.

``plan_hash()`` fingerprints the full plan so it can be frozen in a research
protocol before execution.
"""

from __future__ import annotations

from pydantic import Field, model_validator

from agentproof.domain.base import DomainModel, Identifier, PositiveInt, sha256_hex
from agentproof.domain.conditions import FaultCondition
from agentproof.domain.run_identity import BASELINE_CONDITION, NO_RECOVERY, SeedPlan
from agentproof.runs.orchestrator import RunRequest, fault_condition_id


class StudyCondition(DomainModel):
    name: Identifier
    perturbation_id: Identifier = BASELINE_CONDITION
    faults: tuple[FaultCondition, ...] = ()
    recovery_id: Identifier = NO_RECOVERY

    @property
    def key(self) -> str:
        return f"p={self.perturbation_id};f={fault_condition_id(self.faults)};r={self.recovery_id}"


BASELINE = StudyCondition(name="baseline")


class PlannedRun(DomainModel):
    condition: Identifier
    request: RunRequest


class RepeatedRunStudy(DomainModel):
    study_id: Identifier
    task_ids: tuple[Identifier, ...] = Field(min_length=1)
    runs_per_task: PositiveInt
    base_seed: int = Field(default=0, ge=0)
    conditions: tuple[StudyCondition, ...] = (BASELINE,)

    @model_validator(mode="after")
    def _unique(self) -> RepeatedRunStudy:
        if len(set(self.task_ids)) != len(self.task_ids):
            raise ValueError("duplicate task ids")
        names = [c.name for c in self.conditions]
        if len(set(names)) != len(names):
            raise ValueError("duplicate condition names")
        keys = [c.key for c in self.conditions]
        if len(set(keys)) != len(keys):
            raise ValueError("two conditions are identical")
        if not self.conditions:
            raise ValueError("at least one condition is required")
        return self

    def seeds(self, task_id: str) -> list[int]:
        """The K seeds shared by every condition of ``task_id``."""
        return SeedPlan(base_seed=self.base_seed, task_key=task_id).seeds(self.runs_per_task)

    def plan(self) -> list[PlannedRun]:
        planned = []
        for task_id in self.task_ids:
            seeds = self.seeds(task_id)
            for condition in self.conditions:
                for repeat, seed in enumerate(seeds):
                    planned.append(
                        PlannedRun(
                            condition=condition.name,
                            request=RunRequest(
                                task_id=task_id,
                                seed=seed,
                                repeat_index=repeat,
                                perturbation_id=condition.perturbation_id,
                                faults=condition.faults,
                                recovery_id=condition.recovery_id,
                            ),
                        )
                    )
        return planned

    def requests(self) -> list[RunRequest]:
        return [p.request for p in self.plan()]

    def plan_hash(self) -> str:
        return sha256_hex([p.model_dump(mode="json") for p in self.plan()])
