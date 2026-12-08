import json

from agentproof.domain import GraderOutcome, RunIdentity, TaskRef
from agentproof.domain.failures import FailureCategory, LabelSourceKind, ReviewStatus
from agentproof.domain.grading import OutcomeClass
from agentproof.domain.trajectory import EventType
from agentproof.failures.assisted import (
    ScriptedBackend,
    classify,
    redact_trajectory,
    review_queue,
)
from agentproof.failures.rules import label_failure
from agentproof.trajectories import ManualClock, TrajectoryRecorder

IDENTITY = RunIdentity(
    task=TaskRef(benchmark_id="b", benchmark_version=1, task_id="t", task_version=1),
    environment_hash="a" * 64,
    agent_unit_hash="b" * 64,
    seed=1,
)
FAIL = GraderOutcome.build(
    OutcomeClass.AGENT_FAILURE,
    task_id="t",
    run_id=IDENTITY.run_id,
    grader_id="g",
    grader_version=1,
    reason="mismatch",
)


def traj(final=None):
    rec = TrajectoryRecorder(IDENTITY.run_id, "t", "v1", ManualClock())
    rec.record(EventType.TOOL_CALL, tool_name="lookup", tool_call_id="c0", args_hash="1" * 64)
    rec.record(
        EventType.TOOL_RESULT,
        tool_name="lookup",
        tool_call_id="c0",
        error_type="timeout",
        attributes={"secret_note": "do not leak"},
    )
    return rec.finish(final or {"city": "Geneva"})


def backend(payload):
    return ScriptedBackend(
        lambda prompt: json.dumps(payload) if isinstance(payload, dict) else payload
    )


def test_redaction_drops_values_hashes_and_attributes():
    red = redact_trajectory(traj())
    text = json.dumps(red)
    assert "Geneva" not in text and "1111" not in text and "do not leak" not in text
    assert red["final_output_keys"] == ["city"]
    assert red["events"][1]["error_type"] == "timeout"


def test_confident_valid_classification_is_automatic():
    b = backend(
        {
            "primary": "premature_termination",
            "event_ids": [1, 2],
            "confidence": 0.9,
            "contributing": [{"category": "tool_execution_error", "event_ids": [1]}],
        }
    )
    t = traj()
    result = classify(IDENTITY, t, FAIL, b, rule_label=label_failure(IDENTITY, t, FAIL))
    assert result.valid_response and result.review_reasons == ()
    assert result.label.source.kind is LabelSourceKind.LLM_ASSISTED
    assert result.label.review_status is ReviewStatus.AUTOMATIC
    assert result.label.classifier_confidence == 0.9
    assert "Geneva" not in b.prompts[0]
    result.label.check_evidence(t)


def test_low_confidence_high_impact_and_disagreement_need_review():
    b = backend({"primary": "hallucinated_success", "event_ids": [2], "confidence": 0.4})
    t = traj()
    result = classify(IDENTITY, t, FAIL, b, rule_label=label_failure(IDENTITY, t, FAIL))
    assert result.label.review_status is ReviewStatus.NEEDS_REVIEW
    assert set(result.review_reasons) == {
        "low confidence",
        "high-impact category",
        "disagrees with rule label (premature_termination)",
    }


def test_invalid_or_uncited_responses_fall_back_to_review():
    for bad in (
        "not json",
        {"primary": "reasoning", "event_ids": [99], "confidence": 0.9},
        {"primary": "made_up", "event_ids": [0], "confidence": 0.9},
        {"primary": "reasoning", "event_ids": [0], "confidence": 3},
    ):
        result = classify(IDENTITY, traj(), FAIL, backend(bad))
        assert not result.valid_response
        assert result.label.primary.category is FailureCategory.AMBIGUOUS_UNKNOWN
        assert result.label.review_status is ReviewStatus.NEEDS_REVIEW


def test_success_skipped_and_queue_order_deterministic():
    ok = GraderOutcome.build(
        OutcomeClass.AGENT_SUCCESS,
        task_id="t",
        run_id=IDENTITY.run_id,
        grader_id="g",
        grader_version=1,
    )
    assert classify(IDENTITY, traj(), ok, backend({})) is None
    hi = classify(
        IDENTITY,
        traj(),
        FAIL,
        backend({"primary": "constraint_violation", "event_ids": [0], "confidence": 0.95}),
    )
    low = classify(
        IDENTITY,
        traj(),
        FAIL,
        backend({"primary": "reasoning", "event_ids": [0], "confidence": 0.2}),
    )
    auto = classify(
        IDENTITY,
        traj(),
        FAIL,
        backend({"primary": "reasoning", "event_ids": [0], "confidence": 0.99}),
    )
    assert review_queue([auto, low, hi]) == [hi, low]
    assert hi.prompt_hash == low.prompt_hash
