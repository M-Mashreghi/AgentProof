from pathlib import Path

import pytest

from agentproof.domain import GraderOutcome, RunIdentity, TaskRef
from agentproof.domain.failures import FailureCategory, ReviewStatus
from agentproof.domain.grading import OutcomeClass
from agentproof.domain.trajectory import EventType
from agentproof.failures.rules import find_patterns, label_failure
from agentproof.trajectories import ManualClock, TrajectoryRecorder

ROOT = Path(__file__).resolve().parents[2]
IDENTITY = RunIdentity(
    task=TaskRef(benchmark_id="b", benchmark_version=1, task_id="t", task_version=1),
    environment_hash="a" * 64,
    agent_unit_hash="b" * 64,
    seed=1,
)
A1, A2 = "1" * 64, "2" * 64


def trajectory(steps, final=None):
    rec = TrajectoryRecorder(IDENTITY.run_id, "t", "v1", ManualClock())
    for i, (tool, args, error) in enumerate(steps):
        rec.record(EventType.TOOL_CALL, tool_name=tool, tool_call_id=f"c{i}", args_hash=args)
        rec.record(EventType.TOOL_RESULT, tool_name=tool, tool_call_id=f"c{i}", error_type=error)
    return rec, final


def finish(rec, final):
    return rec.finish(final)


def outcome(cls=OutcomeClass.AGENT_FAILURE):
    return GraderOutcome.build(
        cls, task_id="t", run_id=IDENTITY.run_id, grader_id="g", grader_version=1, reason="r"
    )


def test_success_gets_no_label():
    rec, _ = trajectory([("calc", A1, None)])
    assert (
        label_failure(IDENTITY, rec.finish({"v": 1}), outcome(OutcomeClass.AGENT_SUCCESS)) is None
    )


def test_repeated_failed_timeouts_prioritise_looping():
    rec, _ = trajectory([("calc", A1, "timeout"), ("calc", A1, "timeout")])
    traj = rec.finish(None)
    rules = {f.rule for f in find_patterns(traj)}
    assert {"tool_error", "timeout", "repeated_failed_action", "premature_finalization"} <= rules
    lab = label_failure(IDENTITY, traj, outcome())
    assert lab.primary.category is FailureCategory.EXCESSIVE_LOOPING
    assert lab.primary.event_ids == (0, 2)
    assert [c.category for c in lab.contributing] == [
        FailureCategory.PREMATURE_TERMINATION,
        FailureCategory.TOOL_EXECUTION_ERROR,
    ]
    lab.check_evidence(traj)
    assert lab.source.kind == "rule" and lab.review_status is ReviewStatus.AUTOMATIC


def test_argument_error_and_finalize_after_error():
    rec, _ = trajectory([("calc", A1, None), ("calc", A2, "invalid_args")])
    lab = label_failure(IDENTITY, rec.finish({"v": 0}), outcome())
    assert lab.primary.category is FailureCategory.PREMATURE_TERMINATION
    assert lab.contributing[0].category is FailureCategory.TOOL_ARGUMENT_ERROR
    assert lab.contributing[0].event_ids == (3,)


def test_unknown_tool_and_crash():
    rec, _ = trajectory([("nope", A1, "unknown_tool"), ("calc", A2, None)])
    rec.error("agent_crash", exception="KeyError")
    lab = label_failure(IDENTITY, rec.finish(None), outcome())
    assert lab.primary.category is FailureCategory.PREMATURE_TERMINATION
    assert 4 in lab.primary.event_ids
    assert lab.contributing[0].category is FailureCategory.INCORRECT_TOOL_SELECTION


def test_wrong_answer_without_pattern_needs_review():
    rec, _ = trajectory([("calc", A1, None)])
    lab = label_failure(IDENTITY, rec.finish({"v": 9}), outcome())
    assert lab.primary.category is FailureCategory.AMBIGUOUS_UNKNOWN
    assert lab.review_status is ReviewStatus.NEEDS_REVIEW


@pytest.mark.parametrize(
    ("cls", "category"),
    [
        (OutcomeClass.ENVIRONMENT_ERROR, FailureCategory.GRADER_ENVIRONMENT_FAILURE),
        (OutcomeClass.GRADER_ERROR, FailureCategory.AMBIGUOUS_UNKNOWN),
        (OutcomeClass.AMBIGUOUS, FailureCategory.AMBIGUOUS_UNKNOWN),
    ],
)
def test_non_agent_outcomes_never_blame_agent(cls, category):
    rec, _ = trajectory([("calc", A1, "timeout")])
    if cls is OutcomeClass.ENVIRONMENT_ERROR:
        rec.error("environment_failure", tool="calc")
    lab = label_failure(IDENTITY, rec.finish(None), outcome(cls))
    assert lab.primary.category is category and not lab.contributing


def test_rules_are_deterministic():
    rec, _ = trajectory([("calc", A1, "http_500"), ("calc", A1, "http_500")])
    traj = rec.finish(None)
    assert label_failure(IDENTITY, traj, outcome()) == label_failure(IDENTITY, traj, outcome())
