"""Human review and adjudication schema (Task 5.4).

Automatic suggestions (rule / LLM-assisted labels, automatic grader outcomes)
and human decisions are stored **separately** in a ``ReviewLedger``; a human
decision never overwrites the automatic record, and adjudicated results are new
records with source ``human``.

* ``ReviewItem`` — one thing to review: a failure label (``failure``) or an
  ambiguous/contested grading outcome (``grading``), with its run identity and
  the ids of the automatic suggestions.
* ``blinded_view(item, trajectory)`` — what a blinded reviewer sees: the
  redacted trajectory (Task 5.3) and the task id only. Condition ids
  (perturbation/fault/recovery), agent-unit hash, and automatic suggestions are
  hidden so reviewers cannot tell which arm or system produced the run.
* ``ReviewerDecision`` — one reviewer's independent label (category + cited
  events for failures, outcome class for grading) and whether it was blinded.
* ``ReviewLedger.adjudicate`` — unanimous decisions are final; disagreement
  requires an explicit adjudicator decision. The result records the method,
  the agreement rate, and all decisions.
"""

from __future__ import annotations

from collections import Counter
from enum import StrEnum
from typing import Any

from pydantic import Field, model_validator

from agentproof.domain.base import DomainModel, Identifier, sha256_hex
from agentproof.domain.failures import (
    CategoryEvidence,
    FailureCategory,
    FailureLabel,
    LabelSource,
    LabelSourceKind,
    ReviewStatus,
)
from agentproof.domain.grading import GraderOutcome, OutcomeClass
from agentproof.domain.run_identity import RunIdentity
from agentproof.domain.trajectory import RunTrajectory
from agentproof.failures.assisted import redact_trajectory

SCHEMA_VERSION = 1


class ReviewKind(StrEnum):
    FAILURE = "failure"
    GRADING = "grading"


class ReviewItem(DomainModel):
    kind: ReviewKind
    identity: RunIdentity
    grader_id: Identifier
    grader_version: int
    automatic_outcome: OutcomeClass
    suggestion_ids: tuple[str, ...] = ()
    reason: str = ""

    @property
    def run_id(self) -> str:
        return self.identity.run_id

    @property
    def item_id(self) -> str:
        return f"review_{self.kind.value}_" + sha256_hex([self.kind.value, self.run_id])[:16]


class ReviewerDecision(DomainModel):
    item_id: Identifier
    reviewer_id: Identifier
    blinded: bool
    category: FailureCategory | None = None
    event_ids: tuple[int, ...] = ()
    outcome: OutcomeClass | None = None
    notes: str = Field(default="", max_length=1000)

    @model_validator(mode="after")
    def _one_verdict(self) -> ReviewerDecision:
        if (self.category is None) == (self.outcome is None):
            raise ValueError("a decision gives either a failure category or a grading outcome")
        return self

    def verdict(self) -> str:
        return self.category.value if self.category else str(self.outcome)


class AdjudicationMethod(StrEnum):
    UNANIMOUS = "unanimous"
    ADJUDICATOR = "adjudicator"


class Adjudication(DomainModel):
    schema_version: int = SCHEMA_VERSION
    item_id: Identifier
    kind: ReviewKind
    method: AdjudicationMethod
    agreement: float
    decisions: tuple[ReviewerDecision, ...]
    adjudicator_id: Identifier | None = None
    label: FailureLabel | None = None
    outcome: OutcomeClass | None = None


def blinded_view(item: ReviewItem, trajectory: RunTrajectory) -> dict[str, Any]:
    if trajectory.run_id != item.run_id:
        raise ValueError("trajectory belongs to another run")
    return {
        "item_id": item.item_id,
        "kind": item.kind.value,
        "task_id": item.identity.task.task_id,
        "trajectory": redact_trajectory(trajectory),
    }


class ReviewError(ValueError):
    pass


class ReviewLedger:
    def __init__(self, *, require_blinded: bool = True, min_reviewers: int = 2) -> None:
        if min_reviewers < 1:
            raise ValueError("min_reviewers must be >= 1")
        self.require_blinded = require_blinded
        self.min_reviewers = min_reviewers
        self.items: dict[str, ReviewItem] = {}
        self.suggestions: dict[str, FailureLabel] = {}
        self.decisions: dict[str, list[ReviewerDecision]] = {}
        self.adjudications: dict[str, Adjudication] = {}

    def add_suggestion(self, label: FailureLabel) -> str:
        if label.source.kind is LabelSourceKind.HUMAN:
            raise ReviewError("human labels are decisions, not automatic suggestions")
        self.suggestions[label.label_id] = label
        return label.label_id

    def open_failure_review(self, label: FailureLabel, reason: str = "") -> ReviewItem:
        sid = self.add_suggestion(label)
        item = ReviewItem(
            kind=ReviewKind.FAILURE,
            identity=label.identity,
            grader_id=label.grader_id,
            grader_version=label.grader_version,
            automatic_outcome=label.outcome,
            suggestion_ids=(sid,),
            reason=reason,
        )
        return self._open(item)

    def open_grading_review(
        self, identity: RunIdentity, outcome: GraderOutcome, reason: str = ""
    ) -> ReviewItem:
        if outcome.run_id != identity.run_id:
            raise ReviewError("grader outcome belongs to another run")
        item = ReviewItem(
            kind=ReviewKind.GRADING,
            identity=identity,
            grader_id=outcome.grader_id,
            grader_version=outcome.grader_version,
            automatic_outcome=outcome.outcome,
            reason=reason or outcome.reason,
        )
        return self._open(item)

    def _open(self, item: ReviewItem) -> ReviewItem:
        existing = self.items.get(item.item_id)
        if existing is not None:
            merged = tuple(dict.fromkeys(existing.suggestion_ids + item.suggestion_ids))
            item = existing.model_copy(update={"suggestion_ids": merged})
        self.items[item.item_id] = item
        self.decisions.setdefault(item.item_id, [])
        return item

    def record(self, decision: ReviewerDecision) -> None:
        item = self.items.get(decision.item_id)
        if item is None:
            raise ReviewError(f"unknown review item {decision.item_id}")
        if decision.item_id in self.adjudications:
            raise ReviewError("item already adjudicated")
        if self.require_blinded and not decision.blinded:
            raise ReviewError("this ledger requires blinded reviews")
        if (item.kind is ReviewKind.FAILURE) != (decision.category is not None):
            raise ReviewError(f"{item.kind.value} items need a matching verdict type")
        if any(d.reviewer_id == decision.reviewer_id for d in self.decisions[item.item_id]):
            raise ReviewError(f"{decision.reviewer_id} already reviewed {item.item_id}")
        self.decisions[item.item_id].append(decision)

    def agreement(self, item_id: str) -> float | None:
        decisions = self.decisions.get(item_id, [])
        if not decisions:
            return None
        counts = Counter(d.verdict() for d in decisions)
        return counts.most_common(1)[0][1] / len(decisions)

    def adjudicate(self, item_id: str, adjudicator: ReviewerDecision | None = None) -> Adjudication:
        item = self.items[item_id]
        decisions = self.decisions[item_id]
        if len(decisions) < self.min_reviewers:
            raise ReviewError(f"needs {self.min_reviewers} independent reviews")
        verdicts = {d.verdict() for d in decisions}
        if len(verdicts) == 1 and adjudicator is None:
            method, final, adjudicator_id = AdjudicationMethod.UNANIMOUS, decisions[0], None
        elif adjudicator is None:
            raise ReviewError("reviewers disagree; an adjudicator decision is required")
        else:
            if adjudicator.item_id != item_id:
                raise ReviewError("adjudicator decision is for another item")
            if any(d.reviewer_id == adjudicator.reviewer_id for d in decisions):
                raise ReviewError("the adjudicator must not be one of the reviewers")
            method, final, adjudicator_id = (
                AdjudicationMethod.ADJUDICATOR,
                adjudicator,
                adjudicator.reviewer_id,
            )
        label = None
        if item.kind is ReviewKind.FAILURE and final.category is not None:
            event_ids = tuple(
                sorted(
                    {i for d in decisions if d.category is final.category for i in d.event_ids}
                    | set(final.event_ids)
                )
            )
            label = FailureLabel(
                run_id=item.run_id,
                identity=item.identity,
                grader_id=item.grader_id,
                grader_version=item.grader_version,
                outcome=item.automatic_outcome,
                primary=CategoryEvidence(category=final.category, event_ids=event_ids),
                source=LabelSource(
                    kind=LabelSourceKind.HUMAN,
                    source_id=adjudicator_id or "review_panel",
                    version=SCHEMA_VERSION,
                ),
                review_status=(
                    ReviewStatus.CONFIRMED
                    if method is AdjudicationMethod.UNANIMOUS
                    else ReviewStatus.ADJUDICATED
                ),
            )
        result = Adjudication(
            item_id=item_id,
            kind=item.kind,
            method=method,
            agreement=self.agreement(item_id) or 0.0,
            decisions=tuple(decisions),
            adjudicator_id=adjudicator_id,
            label=label,
            outcome=final.outcome if item.kind is ReviewKind.GRADING else None,
        )
        self.adjudications[item_id] = result
        return result
