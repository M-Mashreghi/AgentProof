"""Failure explorer view (Task 8.6).

Lists non-success runs and, for one run, shows: the grader outcome (class,
failure source, grader id@version, scrubbed reason, mismatched field *names*),
whether the failure is attributable to the agent or to the grader/environment,
the rule-based failure label (primary and contributing categories with cited
evidence events — labels are suggestions, not ground truth), the observable
trajectory with evidence events marked, and the review state from an optional
``ReviewLedger`` (open items, decisions count, agreement, adjudicated
verdict). Free text is secret-scrubbed; no payloads or hidden reasoning.
"""

from __future__ import annotations

from collections.abc import Sequence
from typing import Any

from agentproof.dashboard.redact import scrub
from agentproof.dashboard.views.trajectories import event_rows
from agentproof.domain.base import DomainModel
from agentproof.domain.grading import GraderOutcome, OutcomeClass
from agentproof.domain.run_identity import RunIdentity
from agentproof.domain.trajectory import RunTrajectory
from agentproof.failures.review import ReviewLedger
from agentproof.failures.rules import label_failure

Row = dict[str, Any]
NON_AGENT = frozenset({OutcomeClass.GRADER_ERROR, OutcomeClass.ENVIRONMENT_ERROR})


class FailureDetail(DomainModel):
    run_id: str
    task_id: str
    outcome: Row
    attribution: str  # agent | grader | environment | ambiguous
    label: Row | None
    events: tuple[Row, ...]
    review: Row


def failure_rows(runs: Sequence[tuple[RunIdentity, RunTrajectory, GraderOutcome]]) -> list[Row]:
    rows = []
    for identity, trajectory, outcome in runs:
        if outcome.outcome is OutcomeClass.AGENT_SUCCESS:
            continue
        label = label_failure(identity, trajectory, outcome)
        rows.append(
            {
                "run_id": identity.run_id,
                "task_id": identity.task.task_id,
                "condition": identity.condition_key,
                "repeat": identity.repeat_index,
                "outcome": outcome.outcome.value,
                "failure_source": outcome.failure_source.value,
                "primary_category": label.primary.category.value if label else None,
            }
        )
    return rows


def _attribution(outcome: GraderOutcome) -> str:
    if outcome.outcome is OutcomeClass.GRADER_ERROR:
        return "grader"
    if outcome.outcome is OutcomeClass.ENVIRONMENT_ERROR:
        return "environment"
    if outcome.outcome is OutcomeClass.AMBIGUOUS:
        return "ambiguous"
    return "agent"


def _review_state(ledger: ReviewLedger | None, run_id: str) -> Row:
    if ledger is None:
        return {"status": "no review ledger"}
    items = [i for i in ledger.items.values() if i.run_id == run_id]
    if not items:
        return {"status": "not under review"}
    out: list[Row] = []
    for item in items:
        adj = ledger.adjudications.get(item.item_id)
        verdict = None
        if adj is not None:
            verdict = (
                adj.label.primary.category.value
                if adj.label
                else (adj.outcome.value if adj.outcome else None)
            )
        out.append(
            {
                "item": item.item_id,
                "kind": item.kind.value,
                "decisions": len(ledger.decisions.get(item.item_id, [])),
                "agreement": ledger.agreement(item.item_id),
                "status": "adjudicated" if adj else "open",
                "method": adj.method.value if adj else None,
                "verdict": verdict,
            }
        )
    return {"status": "under review", "items": out}


def failure_detail(
    identity: RunIdentity,
    trajectory: RunTrajectory,
    outcome: GraderOutcome,
    ledger: ReviewLedger | None = None,
) -> FailureDetail:
    label = (
        None
        if outcome.outcome in NON_AGENT or outcome.outcome is OutcomeClass.AGENT_SUCCESS
        else label_failure(identity, trajectory, outcome)
    )
    evidence: set[int] = set()
    label_row: Row | None = None
    if label is not None:
        cats = (label.primary, *label.contributing)
        for c in cats:
            evidence.update(c.event_ids)
        label_row = {
            "taxonomy_version": label.taxonomy_version,
            "source": label.source.kind.value,
            "review_status": label.review_status.value,
            "categories": [
                {
                    "category": c.category.value,
                    "role": "primary" if c is label.primary else "contributing",
                    "evidence_events": list(c.event_ids),
                    "rationale": scrub(c.rationale),
                }
                for c in cats
            ],
        }
    events = tuple(
        {**row, "evidence": row["event_index"] in evidence} for row in event_rows(trajectory)
    )
    return FailureDetail(
        run_id=identity.run_id,
        task_id=identity.task.task_id,
        outcome={
            "outcome": outcome.outcome.value,
            "failure_source": outcome.failure_source.value,
            "grader": f"{outcome.grader_id}@{outcome.grader_version}",
            "reason": scrub(outcome.reason),
            "mismatched_fields": list(outcome.mismatched_fields),
            "score": outcome.score,
        },
        attribution=_attribution(outcome),
        label=label_row,
        events=events,
        review=_review_state(ledger, identity.run_id),
    )
