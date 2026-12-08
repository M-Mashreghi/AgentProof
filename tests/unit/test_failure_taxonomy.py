from datetime import UTC, datetime

import pytest
from pydantic import ValidationError

from agentproof.domain import RunIdentity, TaskRef
from agentproof.domain.failures import (
    CategoryEvidence,
    FailureCategory,
    FailureLabel,
    LabelSource,
    LabelSourceKind,
    ReviewStatus,
)
from agentproof.domain.grading import OutcomeClass
from agentproof.domain.trajectory import EventType, RunTrajectory, TrajectoryEvent

T0 = datetime(2026, 1, 1, tzinfo=UTC)
IDENTITY = RunIdentity(
    task=TaskRef(benchmark_id="b", benchmark_version=1, task_id="t", task_version=1),
    environment_hash="a" * 64,
    agent_unit_hash="b" * 64,
    seed=3,
)
RULE = LabelSource(kind=LabelSourceKind.RULE, source_id="rules", version=1)


def label(outcome=OutcomeClass.AGENT_FAILURE, primary=FailureCategory.TOOL_ARGUMENT_ERROR, **kw):
    return FailureLabel(
        run_id=IDENTITY.run_id,
        identity=IDENTITY,
        grader_id="g",
        grader_version=1,
        outcome=outcome,
        primary=kw.pop("evidence", CategoryEvidence(category=primary, event_ids=(1,))),
        source=kw.pop("source", RULE),
        **kw,
    )


def test_valid_label_with_contributing_causes():
    lab = label(
        contributing=(CategoryEvidence(category=FailureCategory.VERIFICATION, event_ids=(1, 3)),),
        classifier_confidence=0.7,
    )
    assert lab.cited_event_ids() == (1, 3)
    assert (
        lab.label_id
        == label(
            contributing=(
                CategoryEvidence(category=FailureCategory.VERIFICATION, event_ids=(1, 3)),
            ),
            classifier_confidence=0.7,
        ).label_id
    )
    assert lab.identity.task.task_version == 1 and lab.grader_version == 1


def test_evidence_is_required_except_ambiguous():
    with pytest.raises(ValidationError, match="cite"):
        CategoryEvidence(category=FailureCategory.REASONING)
    assert CategoryEvidence(category=FailureCategory.AMBIGUOUS_UNKNOWN).event_ids == ()


def test_non_agent_outcomes_cannot_blame_agent():
    with pytest.raises(ValidationError, match="cannot be blamed"):
        label(outcome=OutcomeClass.GRADER_ERROR)
    ok = label(
        outcome=OutcomeClass.ENVIRONMENT_ERROR, primary=FailureCategory.GRADER_ENVIRONMENT_FAILURE
    )
    assert ok.primary.category is FailureCategory.GRADER_ENVIRONMENT_FAILURE
    with pytest.raises(ValidationError, match="cannot be grader"):
        label(primary=FailureCategory.GRADER_ENVIRONMENT_FAILURE)
    with pytest.raises(ValidationError, match="successful"):
        label(outcome=OutcomeClass.AGENT_SUCCESS)


def test_identity_and_human_review_rules():
    with pytest.raises(ValidationError, match="run_id"):
        FailureLabel(
            run_id="run_other",
            identity=IDENTITY,
            grader_id="g",
            grader_version=1,
            outcome=OutcomeClass.AGENT_FAILURE,
            primary=CategoryEvidence(category=FailureCategory.PLANNING, event_ids=(0,)),
            source=RULE,
        )
    human = LabelSource(kind=LabelSourceKind.HUMAN, source_id="reviewer_a", version=1)
    with pytest.raises(ValidationError, match="review decision"):
        label(source=human)
    assert label(source=human, review_status=ReviewStatus.CONFIRMED).source.kind == "human"
    with pytest.raises(ValidationError, match="only once"):
        label(
            contributing=(
                CategoryEvidence(category=FailureCategory.TOOL_ARGUMENT_ERROR, event_ids=(2,)),
            )
        )


def test_evidence_must_exist_in_trajectory():
    events = tuple(
        TrajectoryEvent(event_index=i, timestamp=T0, event_type=EventType.MODEL_CALL)
        for i in range(2)
    )
    traj = RunTrajectory(
        run_id=IDENTITY.run_id,
        task_id="t",
        agent_version="v1",
        started_at=T0,
        ended_at=T0,
        events=events,
    )
    label().check_evidence(traj)
    bad = label(evidence=CategoryEvidence(category=FailureCategory.REASONING, event_ids=(5,)))
    with pytest.raises(ValueError, match=r"\[5\]"):
        bad.check_evidence(traj)
