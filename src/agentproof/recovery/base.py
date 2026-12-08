"""RecoveryPolicy interface (Task 5.8).

A recovery policy decides what to do after an agent attempt, using only
**allowed evidence**:

* the agent-visible task context (``PublicTaskContext``);
* per-attempt observable evidence built from the trajectory and the agent's
  own result (``AttemptEvidence``): status, final output, typed confidence,
  tool errors, rule-diagnostic categories (trajectory-only patterns), optional
  causal risk, usage and latency;
* the remaining intervention budget.

It never receives gold answers, hidden grader state, or the grader's verdict
for an attempt (a verdict is derived from gold). ``assert_gold_free`` rejects
``HiddenGraderState``/``GraderOutcome``/``BenchmarkTask`` objects anywhere in
the evidence and grader-only keys in the task context; ``RecoveryPolicy.decide``
always runs that check and enforces ``max_interventions``.

Actions: ``accept``, ``retry``, ``replan``, ``verify``, ``rollback``,
``abstain``, ``escalate`` (escalation is simulated; no real human or external
system is contacted).
"""

from __future__ import annotations

from abc import ABC, abstractmethod
from collections.abc import Mapping, Sequence
from decimal import Decimal
from enum import StrEnum
from typing import Any, ClassVar

from pydantic import BaseModel, Field

from agentproof.agents.base import AgentStatus
from agentproof.domain.base import DomainModel
from agentproof.domain.benchmark import (
    BenchmarkTask,
    HiddenGraderState,
    PublicTaskContext,
    find_gold_keys,
)
from agentproof.domain.conditions import RecoveryCondition, RecoveryPolicyKind
from agentproof.domain.grading import GraderOutcome
from agentproof.domain.trajectory import ConfidenceReport, EventType, RunTrajectory
from agentproof.failures.rules import find_patterns

FORBIDDEN_TYPES: tuple[type, ...] = (HiddenGraderState, GraderOutcome, BenchmarkTask)


class GoldAccessError(PermissionError):
    """A recovery component was offered gold or grader-derived information."""


def assert_gold_free(value: Any, path: str = "evidence") -> None:
    if isinstance(value, FORBIDDEN_TYPES):
        raise GoldAccessError(f"{path} contains {type(value).__name__}")
    if isinstance(value, PublicTaskContext):
        leaks = find_gold_keys(value.model_dump(mode="json"))
        if leaks:
            raise GoldAccessError(f"{path} task context exposes grader-only keys {leaks}")
        return
    if isinstance(value, BaseModel):
        for name in type(value).model_fields:
            assert_gold_free(getattr(value, name), f"{path}.{name}")
    elif isinstance(value, Mapping):
        for key, child in value.items():
            assert_gold_free(child, f"{path}.{key}")
    elif isinstance(value, list | tuple):
        for i, child in enumerate(value):
            assert_gold_free(child, f"{path}[{i}]")


class ToolErrorEvidence(DomainModel):
    event_index: int
    tool_name: str
    error_type: str


class AttemptEvidence(DomainModel):
    attempt_index: int = Field(ge=0)
    run_id: str
    agent_status: AgentStatus | None
    final_output: dict[str, Any] | None
    confidence: ConfidenceReport | None = None
    tool_calls: int = 0
    tool_errors: tuple[ToolErrorEvidence, ...] = ()
    diagnostic_categories: tuple[str, ...] = ()
    risk: float | None = Field(default=None, ge=0.0, le=1.0)
    tokens: int = 0
    wall_time_s: float = 0.0
    cost_usd: Decimal | None = None

    @classmethod
    def from_trajectory(
        cls,
        attempt_index: int,
        trajectory: RunTrajectory,
        agent_status: AgentStatus | None,
        *,
        risk: float | None = None,
        cost_usd: Decimal | None = None,
    ) -> AttemptEvidence:
        errors = tuple(
            ToolErrorEvidence(
                event_index=e.event_index, tool_name=e.tool_name or "", error_type=e.error_type
            )
            for e in trajectory.events
            if e.event_type is EventType.TOOL_RESULT and e.error_type is not None
        )
        usage = trajectory.total_token_usage()
        return cls(
            attempt_index=attempt_index,
            run_id=trajectory.run_id,
            agent_status=agent_status,
            final_output=trajectory.final_output,
            confidence=trajectory.confidence,
            tool_calls=trajectory.count(EventType.TOOL_CALL),
            tool_errors=errors,
            diagnostic_categories=tuple(
                sorted({f.category.value for f in find_patterns(trajectory)})
            ),
            risk=risk,
            tokens=usage.input_tokens + usage.output_tokens,
            wall_time_s=trajectory.wall_time_s,
            cost_usd=cost_usd,
        )


class RecoveryEvidence(DomainModel):
    task: PublicTaskContext
    attempts: tuple[AttemptEvidence, ...] = Field(min_length=1)
    interventions_used: int = Field(default=0, ge=0)

    @property
    def last(self) -> AttemptEvidence:
        return self.attempts[-1]


class RecoveryAction(StrEnum):
    ACCEPT = "accept"
    RETRY = "retry"
    REPLAN = "replan"
    VERIFY = "verify"
    ROLLBACK = "rollback"
    ABSTAIN = "abstain"
    ESCALATE = "escalate"


INTERVENTIONS = frozenset(
    {RecoveryAction.RETRY, RecoveryAction.REPLAN, RecoveryAction.VERIFY, RecoveryAction.ROLLBACK}
)


class RecoveryDecision(DomainModel):
    action: RecoveryAction
    reason: str = ""
    guidance: str | None = Field(default=None, max_length=2000)
    verifier_id: str | None = None
    verifier_passed: bool | None = None

    @property
    def is_intervention(self) -> bool:
        return self.action in INTERVENTIONS


class RecoveryPolicy(ABC):
    policy_id: ClassVar[str]
    kind: ClassVar[RecoveryPolicyKind]
    version: ClassVar[int] = 1
    allowed_evidence: ClassVar[tuple[str, ...]] = ("trajectory", "tool_errors", "confidence")

    def __init__(self, max_interventions: int = 1) -> None:
        if max_interventions < 0:
            raise ValueError("max_interventions must be >= 0")
        self.max_interventions = max_interventions

    def condition(self) -> RecoveryCondition:
        return RecoveryCondition(
            policy=self.kind,
            policy_version=self.version,
            max_interventions=self.max_interventions,
            allowed_evidence=self.allowed_evidence,
        )

    @property
    def recovery_id(self) -> str:
        return self.condition().condition_id

    @abstractmethod
    def _decide(self, evidence: RecoveryEvidence) -> RecoveryDecision: ...

    def decide(self, evidence: RecoveryEvidence) -> RecoveryDecision:
        assert_gold_free(evidence)
        decision = self._decide(evidence)
        if decision.is_intervention and evidence.interventions_used >= self.max_interventions:
            return decision.model_copy(
                update={
                    "action": RecoveryAction.ACCEPT,
                    "reason": f"intervention budget exhausted ({decision.action.value} suppressed)",
                    "guidance": None,
                }
            )
        return decision


class NoRecovery(RecoveryPolicy):
    policy_id = "none"
    kind = RecoveryPolicyKind.NONE

    def __init__(self) -> None:
        super().__init__(max_interventions=0)

    def _decide(self, evidence: RecoveryEvidence) -> RecoveryDecision:
        return RecoveryDecision(action=RecoveryAction.ACCEPT, reason="no recovery")


def attempts_cost(attempts: Sequence[AttemptEvidence]) -> Decimal | None:
    """Total known cost of all attempts; ``None`` if any attempt's cost is unknown."""
    if any(a.cost_usd is None for a in attempts):
        return None
    return sum((a.cost_usd for a in attempts if a.cost_usd is not None), Decimal(0))
