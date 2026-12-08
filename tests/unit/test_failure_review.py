import json

import pytest

from agentproof.domain import GraderOutcome, RunIdentity, TaskRef
from agentproof.domain.failures import FailureCategory, LabelSourceKind, ReviewStatus
from agentproof.domain.grading import OutcomeClass
from agentproof.domain.trajectory import EventType
from agentproof.failures.review import (
    AdjudicationMethod,
    ReviewerDecision,
    ReviewError,
    ReviewLedger,
    blinded_view,
)
from agentproof.failures.rules import label_failure
from agentproof.trajectories import ManualClock, TrajectoryRecorder

IDENTITY = RunIdentity(
    task=TaskRef(benchmark_id="b", benchmark_version=1, task_id="t", task_version=1),
    environment_hash="a" * 64,
    agent_unit_hash="b" * 64,
    seed=1,
    fault_id="fault_0123456789abcdef",
)


def outcome(cls, reason="r"):
    return GraderOutcome.build(
        cls, task_id="t", run_id=IDENTITY.run_id, grader_id="g", grader_version=2, reason=reason
    )


def traj():
    rec = TrajectoryRecorder(IDENTITY.run_id, "t", "v1", ManualClock())
    rec.record(EventType.TOOL_CALL, tool_name="calc", tool_call_id="c0")
    rec.record(EventType.TOOL_RESULT, tool_name="calc", tool_call_id="c0", error_type="timeout")
    return rec.finish({"value": 1})


def failure_item(ledger):
    auto = label_failure(IDENTITY, traj(), outcome(OutcomeClass.AGENT_FAILURE))
    return auto, ledger.open_failure_review(auto, reason="rule label")


def decision(item, reviewer, category=FailureCategory.PREMATURE_TERMINATION, ids=(1,), **kw):
    return ReviewerDecision(
        item_id=item.item_id,
        reviewer_id=reviewer,
        blinded=True,
        category=category,
        event_ids=ids,
        **kw,
    )


def test_blinded_view_hides_conditions_agent_and_suggestions():
    ledger = ReviewLedger()
    _, item = failure_item(ledger)
    view = json.dumps(blinded_view(item, traj()))
    assert "fault_0123" not in view and "b" * 64 not in view
    assert "premature_termination" not in view and "suggestion" not in view


def test_unanimous_review_creates_separate_human_label():
    ledger = ReviewLedger()
    auto, item = failure_item(ledger)
    ledger.record(decision(item, "r1"))
    ledger.record(decision(item, "r2", ids=(0, 1)))
    result = ledger.adjudicate(item.item_id)
    assert result.method is AdjudicationMethod.UNANIMOUS and result.agreement == 1.0
    assert result.label.source.kind is LabelSourceKind.HUMAN
    assert result.label.review_status is ReviewStatus.CONFIRMED
    assert result.label.primary.event_ids == (0, 1)
    assert result.label.grader_version == 2 and result.label.identity == IDENTITY
    # the automatic suggestion is untouched and stored separately
    assert ledger.suggestions[item.suggestion_ids[0]] == auto


def test_disagreement_needs_independent_adjudicator():
    ledger = ReviewLedger()
    _, item = failure_item(ledger)
    ledger.record(decision(item, "r1"))
    ledger.record(decision(item, "r2", FailureCategory.TOOL_EXECUTION_ERROR))
    assert ledger.agreement(item.item_id) == 0.5
    with pytest.raises(ReviewError, match="adjudicator decision is required"):
        ledger.adjudicate(item.item_id)
    with pytest.raises(ReviewError, match="must not be one of the reviewers"):
        ledger.adjudicate(item.item_id, decision(item, "r1"))
    result = ledger.adjudicate(
        item.item_id, decision(item, "lead", FailureCategory.TOOL_EXECUTION_ERROR)
    )
    assert result.method is AdjudicationMethod.ADJUDICATOR
    assert result.label.review_status is ReviewStatus.ADJUDICATED
    with pytest.raises(ReviewError, match="already adjudicated"):
        ledger.record(decision(item, "r3"))


def test_grading_review_is_separate_from_automatic_grade():
    ledger = ReviewLedger(min_reviewers=1)
    graded = outcome(OutcomeClass.AMBIGUOUS, "two valid answers")
    item = ledger.open_grading_review(IDENTITY, graded)
    with pytest.raises(ReviewError, match="matching verdict"):
        ledger.record(decision(item, "r1"))
    ledger.record(
        ReviewerDecision(
            item_id=item.item_id, reviewer_id="r1", blinded=True, outcome=OutcomeClass.AGENT_SUCCESS
        )
    )
    result = ledger.adjudicate(item.item_id)
    assert result.outcome is OutcomeClass.AGENT_SUCCESS and result.label is None
    assert graded.outcome is OutcomeClass.AMBIGUOUS
    assert item.automatic_outcome is OutcomeClass.AMBIGUOUS


def test_policy_rules():
    ledger = ReviewLedger()
    auto, item = failure_item(ledger)
    with pytest.raises(ReviewError, match="blinded"):
        ledger.record(decision(item, "r1").model_copy(update={"blinded": False}))
    ledger.record(decision(item, "r1"))
    with pytest.raises(ReviewError, match="already reviewed"):
        ledger.record(decision(item, "r1"))
    with pytest.raises(ReviewError, match="needs 2"):
        ledger.adjudicate(item.item_id)
    with pytest.raises(ValueError, match="either"):
        ReviewerDecision(item_id=item.item_id, reviewer_id="x", blinded=True)
    assert ledger.open_failure_review(auto).item_id == item.item_id  # idempotent
