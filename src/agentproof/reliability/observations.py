"""Flat per-run observations that reliability metrics are computed from.

An observation is extracted from a ``RunRecord`` or from verified run artifacts
(reporting reads immutable artifacts only). It keeps the outcome class so
grader/environment errors stay out of agent rates, and keeps cost as
``None`` when it is not fully known.
"""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Iterable, Mapping
from decimal import Decimal
from typing import Any

from agentproof.domain.base import DomainModel, Identifier
from agentproof.domain.costs import CostUsage
from agentproof.domain.grading import GraderOutcome, OutcomeClass
from agentproof.domain.run_identity import RunIdentity
from agentproof.domain.trajectory import EventType, RunTrajectory


class RunObservation(DomainModel):
    run_id: Identifier
    task_id: Identifier
    condition_key: str
    repeat_index: int
    seed: int
    outcome: OutcomeClass
    final_output: dict[str, Any] | None = None
    confidence: float | None = None
    confidence_channel: str | None = None
    tokens: int = 0
    tool_calls: int = 0
    tool_errors: int = 0
    retries: int = 0
    wall_time_s: float = 0.0
    cost_usd: Decimal | None = None
    trajectory: RunTrajectory | None = None

    @property
    def is_attempt(self) -> bool:
        return self.outcome in (OutcomeClass.AGENT_SUCCESS, OutcomeClass.AGENT_FAILURE)

    @property
    def success(self) -> bool:
        return self.outcome is OutcomeClass.AGENT_SUCCESS

    @property
    def completed(self) -> bool:
        return self.final_output is not None

    @classmethod
    def build(
        cls,
        identity: RunIdentity,
        trajectory: RunTrajectory,
        outcome: GraderOutcome,
        cost: CostUsage,
    ) -> RunObservation:
        tokens = trajectory.total_token_usage()
        conf = trajectory.confidence
        return cls(
            run_id=identity.run_id,
            task_id=identity.task.task_id,
            condition_key=identity.condition_key,
            repeat_index=identity.repeat_index,
            seed=identity.seed,
            outcome=outcome.outcome,
            final_output=trajectory.final_output,
            confidence=conf.value if conf else None,
            confidence_channel=conf.channel.value if conf else None,
            tokens=tokens.input_tokens + tokens.output_tokens,
            tool_calls=trajectory.count(EventType.TOOL_CALL),
            tool_errors=sum(
                1
                for e in trajectory.events
                if e.event_type is EventType.TOOL_RESULT and e.error_type is not None
            ),
            retries=cost.retries,
            wall_time_s=trajectory.wall_time_s,
            cost_usd=cost.total_cost_usd,
            trajectory=trajectory,
        )

    @classmethod
    def from_record(cls, record: Any) -> RunObservation:
        """From a ``RunRecord`` (typed loosely to avoid an import cycle)."""
        return cls.build(record.identity, record.trajectory, record.outcome, record.cost)

    @classmethod
    def from_artifacts(cls, artifacts: Mapping[str, Any]) -> RunObservation:
        """From ``ArtifactRegistry.load`` output."""
        return cls.build(
            RunIdentity.model_validate(artifacts["identity"]),
            RunTrajectory.model_validate(artifacts["trajectory"]),
            GraderOutcome.model_validate(artifacts["grade"]),
            CostUsage.model_validate(artifacts["cost"]),
        )


def group_by_task(
    observations: Iterable[RunObservation], condition_key: str | None = None
) -> dict[str, list[RunObservation]]:
    groups: dict[str, list[RunObservation]] = defaultdict(list)
    for obs in observations:
        if condition_key is None or obs.condition_key == condition_key:
            groups[obs.task_id].append(obs)
    return {
        k: sorted(v, key=lambda o: (o.repeat_index, o.run_id)) for k, v in sorted(groups.items())
    }
