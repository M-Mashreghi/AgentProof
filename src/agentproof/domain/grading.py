"""Grader outcomes with explicit failure sources.

Five outcome classes stay distinct (``.claude/rules/grading.md``):
``agent_success``, ``agent_failure``, ``grader_error``, ``environment_error``,
and ``ambiguous``. Only ``agent_success`` and ``agent_failure`` are attempts that
count toward the agent's success rate; grader/environment errors and ambiguous
results are excluded and reported separately, never silently counted as agent
failures.
"""

from __future__ import annotations

from enum import StrEnum

from pydantic import Field, model_validator

from agentproof.domain.base import DomainModel, Identifier, PositiveInt


class OutcomeClass(StrEnum):
    AGENT_SUCCESS = "agent_success"
    AGENT_FAILURE = "agent_failure"
    GRADER_ERROR = "grader_error"
    ENVIRONMENT_ERROR = "environment_error"
    AMBIGUOUS = "ambiguous"


class FailureSource(StrEnum):
    NONE = "none"
    AGENT = "agent"
    GRADER = "grader"
    ENVIRONMENT = "environment"
    BENCHMARK = "benchmark"  # e.g. ambiguous or broken task specification
    UNKNOWN = "unknown"


# Which failure sources each outcome class allows.
ALLOWED_SOURCES: dict[OutcomeClass, frozenset[FailureSource]] = {
    OutcomeClass.AGENT_SUCCESS: frozenset({FailureSource.NONE}),
    OutcomeClass.AGENT_FAILURE: frozenset({FailureSource.AGENT}),
    OutcomeClass.GRADER_ERROR: frozenset({FailureSource.GRADER}),
    OutcomeClass.ENVIRONMENT_ERROR: frozenset({FailureSource.ENVIRONMENT}),
    OutcomeClass.AMBIGUOUS: frozenset({FailureSource.BENCHMARK, FailureSource.UNKNOWN}),
}
DEFAULT_SOURCE: dict[OutcomeClass, FailureSource] = {
    OutcomeClass.AGENT_SUCCESS: FailureSource.NONE,
    OutcomeClass.AGENT_FAILURE: FailureSource.AGENT,
    OutcomeClass.GRADER_ERROR: FailureSource.GRADER,
    OutcomeClass.ENVIRONMENT_ERROR: FailureSource.ENVIRONMENT,
    OutcomeClass.AMBIGUOUS: FailureSource.UNKNOWN,
}


class GraderOutcome(DomainModel):
    task_id: Identifier
    run_id: Identifier
    outcome: OutcomeClass
    failure_source: FailureSource
    grader_id: Identifier
    grader_version: PositiveInt
    score: float | None = Field(default=None, ge=0.0, le=1.0)
    reason: str = ""
    # Names of mismatched fields only; never the expected values themselves.
    mismatched_fields: tuple[str, ...] = ()
    evidence_event_ids: tuple[int, ...] = ()

    @model_validator(mode="after")
    def _consistent(self) -> GraderOutcome:
        if self.failure_source not in ALLOWED_SOURCES[self.outcome]:
            raise ValueError(
                f"failure_source {self.failure_source.value!r} is not valid for outcome "
                f"{self.outcome.value!r}"
            )
        if self.outcome is OutcomeClass.AGENT_SUCCESS and self.score == 0.0:
            raise ValueError("agent_success cannot have score 0")
        if self.outcome is OutcomeClass.AGENT_FAILURE and self.score == 1.0:
            raise ValueError("agent_failure cannot have score 1")
        if not self.counts_as_attempt and self.score is not None:
            raise ValueError(f"{self.outcome.value} outcomes carry no agent score")
        if self.outcome is not OutcomeClass.AGENT_SUCCESS and not self.reason:
            raise ValueError("non-success outcomes require a reason")
        return self

    @property
    def counts_as_attempt(self) -> bool:
        """True only for outcomes that measure the agent (success or agent failure)."""
        return self.outcome in (OutcomeClass.AGENT_SUCCESS, OutcomeClass.AGENT_FAILURE)

    @property
    def is_success(self) -> bool:
        return self.outcome is OutcomeClass.AGENT_SUCCESS

    @classmethod
    def build(
        cls,
        outcome: OutcomeClass,
        *,
        task_id: str,
        run_id: str,
        grader_id: str,
        grader_version: int,
        reason: str = "",
        failure_source: FailureSource | None = None,
        score: float | None = None,
        mismatched_fields: tuple[str, ...] = (),
    ) -> GraderOutcome:
        if score is None and outcome is OutcomeClass.AGENT_SUCCESS:
            score = 1.0
        elif score is None and outcome is OutcomeClass.AGENT_FAILURE:
            score = 0.0
        return cls(
            task_id=task_id,
            run_id=run_id,
            outcome=outcome,
            failure_source=failure_source or DEFAULT_SOURCE[outcome],
            grader_id=grader_id,
            grader_version=grader_version,
            score=score,
            reason=reason,
            mismatched_fields=mismatched_fields,
        )


class OutcomeTally(DomainModel):
    """Counts per outcome class; agent rates exclude grader/environment/ambiguous."""

    counts: dict[OutcomeClass, int] = {}

    @classmethod
    def of(cls, outcomes: list[GraderOutcome]) -> OutcomeTally:
        counts = dict.fromkeys(OutcomeClass, 0)
        for o in outcomes:
            counts[o.outcome] += 1
        return cls(counts=counts)

    @property
    def attempts(self) -> int:
        return self.counts.get(OutcomeClass.AGENT_SUCCESS, 0) + self.counts.get(
            OutcomeClass.AGENT_FAILURE, 0
        )

    @property
    def excluded(self) -> int:
        return sum(self.counts.values()) - self.attempts

    def agent_success_rate(self) -> float | None:
        """Success over agent attempts only; None when no attempt was gradable."""
        if self.attempts == 0:
            return None
        return self.counts.get(OutcomeClass.AGENT_SUCCESS, 0) / self.attempts
