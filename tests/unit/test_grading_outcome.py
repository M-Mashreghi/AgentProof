import pytest
from pydantic import ValidationError

from agentproof.domain import FailureSource, GraderOutcome, OutcomeClass, OutcomeTally

COMMON = dict(task_id="t1", run_id="r1", grader_id="structured", grader_version=1)


def _o(outcome, **kw):
    return GraderOutcome.build(outcome, **COMMON, **kw)


def test_five_outcome_classes_are_distinct():
    assert {o.value for o in OutcomeClass} == {
        "agent_success",
        "agent_failure",
        "grader_error",
        "environment_error",
        "ambiguous",
    }


def test_build_fills_default_sources_and_scores():
    assert _o(OutcomeClass.AGENT_SUCCESS).score == 1.0
    fail = _o(OutcomeClass.AGENT_FAILURE, reason="wrong value", mismatched_fields=("value",))
    assert (fail.failure_source, fail.score) == (FailureSource.AGENT, 0.0)
    grader = _o(OutcomeClass.GRADER_ERROR, reason="gold missing")
    assert grader.failure_source is FailureSource.GRADER and grader.score is None
    env = _o(OutcomeClass.ENVIRONMENT_ERROR, reason="reset failed")
    assert env.failure_source is FailureSource.ENVIRONMENT


@pytest.mark.parametrize(
    "outcome,source",
    [
        (OutcomeClass.AGENT_FAILURE, FailureSource.GRADER),
        (OutcomeClass.GRADER_ERROR, FailureSource.AGENT),
        (OutcomeClass.ENVIRONMENT_ERROR, FailureSource.AGENT),
        (OutcomeClass.AGENT_SUCCESS, FailureSource.AGENT),
    ],
)
def test_inconsistent_sources_rejected(outcome, source):
    with pytest.raises(ValidationError, match="not valid"):
        _o(outcome, failure_source=source, reason="x")


def test_errors_carry_no_agent_score_and_need_reason():
    with pytest.raises(ValidationError, match="no agent score"):
        _o(OutcomeClass.GRADER_ERROR, reason="x", score=0.0)
    with pytest.raises(ValidationError, match="reason"):
        _o(OutcomeClass.ENVIRONMENT_ERROR)


def test_success_and_failure_score_bounds():
    with pytest.raises(ValidationError):
        _o(OutcomeClass.AGENT_SUCCESS, score=0.0)
    with pytest.raises(ValidationError):
        _o(OutcomeClass.AGENT_FAILURE, reason="x", score=1.0)


def test_tally_excludes_non_agent_outcomes_from_rate():
    outcomes = [
        _o(OutcomeClass.AGENT_SUCCESS),
        _o(OutcomeClass.AGENT_FAILURE, reason="x"),
        _o(OutcomeClass.GRADER_ERROR, reason="x"),
        _o(OutcomeClass.ENVIRONMENT_ERROR, reason="x"),
        _o(OutcomeClass.AMBIGUOUS, reason="x"),
    ]
    tally = OutcomeTally.of(outcomes)
    assert tally.attempts == 2 and tally.excluded == 3
    assert tally.agent_success_rate() == 0.5
    assert OutcomeTally.of([_o(OutcomeClass.GRADER_ERROR, reason="x")]).agent_success_rate() is None
