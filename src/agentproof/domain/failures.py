"""Failure evidence and taxonomy model (Task 5.1).

A ``FailureLabel`` explains why one run failed:

* ``primary`` category plus optional ``contributing`` causes, each citing the
  trajectory event ids that support it (classification must cite evidence;
  only ``ambiguous_unknown`` may have none);
* who produced it (``LabelSource``: rule, LLM-assisted, or human, with id and
  version), the classifier confidence when one exists, and a review status;
* full provenance: the ``RunIdentity`` (benchmark/task version, environment
  hash, agent-unit hash, seed, conditions) and the grader id/version and
  outcome class it explains.

Agent failure categories may only explain ``agent_failure`` outcomes;
grader/environment failures use ``grader_environment_failure`` (or
``ambiguous_unknown``) so they are never attributed to the agent. Successful
runs get no failure label.
"""

from __future__ import annotations

from enum import StrEnum

from pydantic import Field, model_validator

from agentproof.domain.base import DomainModel, Identifier, PositiveInt, sha256_hex
from agentproof.domain.grading import OutcomeClass
from agentproof.domain.run_identity import RunIdentity
from agentproof.domain.trajectory import RunTrajectory

TAXONOMY_VERSION = 1


class FailureCategory(StrEnum):
    PLANNING = "planning"
    INCORRECT_TOOL_SELECTION = "incorrect_tool_selection"
    TOOL_ARGUMENT_ERROR = "tool_argument_error"
    TOOL_EXECUTION_ERROR = "tool_execution_error"
    STATE_TRACKING = "state_tracking"
    GROUNDING_RETRIEVAL = "grounding_retrieval"
    REASONING = "reasoning"
    VERIFICATION = "verification"
    CONSTRAINT_VIOLATION = "constraint_violation"
    PREMATURE_TERMINATION = "premature_termination"
    EXCESSIVE_LOOPING = "excessive_looping"
    HALLUCINATED_SUCCESS = "hallucinated_success"
    GRADER_ENVIRONMENT_FAILURE = "grader_environment_failure"
    AMBIGUOUS_UNKNOWN = "ambiguous_unknown"


NON_AGENT_CATEGORIES = frozenset(
    {FailureCategory.GRADER_ENVIRONMENT_FAILURE, FailureCategory.AMBIGUOUS_UNKNOWN}
)
NON_AGENT_OUTCOMES = frozenset(
    {OutcomeClass.GRADER_ERROR, OutcomeClass.ENVIRONMENT_ERROR, OutcomeClass.AMBIGUOUS}
)


class LabelSourceKind(StrEnum):
    RULE = "rule"
    LLM_ASSISTED = "llm_assisted"
    HUMAN = "human"


class ReviewStatus(StrEnum):
    AUTOMATIC = "automatic"  # not flagged; still only a suggestion
    NEEDS_REVIEW = "needs_review"
    CONFIRMED = "confirmed"
    REJECTED = "rejected"
    ADJUDICATED = "adjudicated"


class LabelSource(DomainModel):
    kind: LabelSourceKind
    source_id: Identifier
    version: PositiveInt


class CategoryEvidence(DomainModel):
    category: FailureCategory
    event_ids: tuple[int, ...] = ()
    rationale: str = Field(default="", max_length=500)

    @model_validator(mode="after")
    def _cited(self) -> CategoryEvidence:
        if any(i < 0 for i in self.event_ids):
            raise ValueError("event ids must be non-negative")
        if len(set(self.event_ids)) != len(self.event_ids):
            raise ValueError("duplicate event ids")
        if not self.event_ids and self.category is not FailureCategory.AMBIGUOUS_UNKNOWN:
            raise ValueError(f"{self.category.value} must cite at least one event id")
        return self


class FailureLabel(DomainModel):
    taxonomy_version: int = TAXONOMY_VERSION
    run_id: Identifier
    identity: RunIdentity
    grader_id: Identifier
    grader_version: PositiveInt
    outcome: OutcomeClass
    primary: CategoryEvidence
    contributing: tuple[CategoryEvidence, ...] = ()
    source: LabelSource
    classifier_confidence: float | None = Field(default=None, ge=0.0, le=1.0)
    review_status: ReviewStatus = ReviewStatus.AUTOMATIC

    @model_validator(mode="after")
    def _consistent(self) -> FailureLabel:
        if self.run_id != self.identity.run_id:
            raise ValueError("run_id does not match the run identity")
        if self.outcome is OutcomeClass.AGENT_SUCCESS:
            raise ValueError("successful runs do not get failure labels")
        categories = [self.primary.category, *(c.category for c in self.contributing)]
        if len(set(categories)) != len(categories):
            raise ValueError("a category may appear only once per label")
        if self.outcome in NON_AGENT_OUTCOMES:
            bad = [c.value for c in categories if c not in NON_AGENT_CATEGORIES]
            if bad:
                raise ValueError(f"{self.outcome.value} cannot be blamed on the agent: {bad}")
        elif self.primary.category is FailureCategory.GRADER_ENVIRONMENT_FAILURE:
            raise ValueError("agent_failure outcomes cannot be grader/environment failures")
        if self.source.kind is LabelSourceKind.HUMAN and self.review_status in (
            ReviewStatus.AUTOMATIC,
            ReviewStatus.NEEDS_REVIEW,
        ):
            raise ValueError("human labels carry a review decision")
        return self

    @property
    def label_id(self) -> str:
        return "flabel_" + sha256_hex(self)[:16]

    def cited_event_ids(self) -> tuple[int, ...]:
        ids = {*self.primary.event_ids}
        for cause in self.contributing:
            ids.update(cause.event_ids)
        return tuple(sorted(ids))

    def check_evidence(self, trajectory: RunTrajectory) -> None:
        """Raise if the label cites events that are not in the run's trajectory."""
        if trajectory.run_id != self.run_id:
            raise ValueError("trajectory belongs to another run")
        known = {e.event_index for e in trajectory.events}
        missing = [i for i in self.cited_event_ids() if i not in known]
        if missing:
            raise ValueError(f"cited event ids not in trajectory: {missing}")
