import pytest

from agentproof.domain import ConfidenceReport, TokenUsage
from agentproof.domain.grading import OutcomeClass
from agentproof.domain.trajectory import EventType
from agentproof.prediction.features import (
    FEATURE_NAMES,
    Checkpoint,
    CheckpointKind,
    checkpoint_features,
    feature_row,
    truncate,
)
from agentproof.trajectories import ManualClock, TrajectoryRecorder

CK = Checkpoint(kind=CheckpointKind.TOOL_RESULTS, value=2)


def build(n_calls, errors=(), final=None, conf_at=None):
    clock = ManualClock()
    rec = TrajectoryRecorder("run_x", "t", "v1", clock)
    for i in range(n_calls):
        rec.model_call(f"m{i}", TokenUsage(input_tokens=10, output_tokens=2))
        if conf_at == i:
            rec.confidence(ConfidenceReport(channel="self_reported", value=0.4))
        rec.record(EventType.TOOL_CALL, tool_name="calc", tool_call_id=f"c{i}", args_hash="1" * 64)
        clock.sleep(1.0)
        rec.record(
            EventType.TOOL_RESULT,
            tool_name="calc",
            tool_call_id=f"c{i}",
            error_type="timeout" if i in errors else None,
        )
    return rec.finish(final, ConfidenceReport(channel="self_reported", value=0.99))


def test_features_ignore_future_events():
    short = build(2, errors=(1,))
    long = build(6, errors=(1, 3, 4, 5), final={"v": 1})
    assert checkpoint_features(short, CK) == checkpoint_features(long, CK)


def test_values_and_hidden_final_state():
    traj = build(3, errors=(1,), final={"v": 1}, conf_at=0)
    feats, channel = checkpoint_features(traj, CK)
    assert set(feats) == set(FEATURE_NAMES)
    assert feats["n_tool_calls"] == 2 and feats["n_tool_errors"] == 1
    assert feats["trailing_errors"] == 1 and feats["repeated_calls"] == 1
    assert feats["input_tokens"] == 20 and feats["elapsed_s"] == pytest.approx(2.0)
    # Only the in-run confidence event is visible, not the final 0.99 report.
    assert feats["last_confidence"] == 0.4 and channel == "self_reported"
    part = truncate(traj, 3)
    assert part.final_output is None and part.confidence is None


def test_unreached_checkpoints_and_time_checkpoints():
    traj = build(2)
    assert checkpoint_features(traj, Checkpoint(kind=CheckpointKind.TOOL_RESULTS, value=3)) is None
    assert checkpoint_features(traj, Checkpoint(kind=CheckpointKind.EVENTS, value=99)) is None
    feats, _ = checkpoint_features(traj, Checkpoint(kind=CheckpointKind.ELAPSED_S, value=1.0))
    assert feats["n_tool_calls"] == 1 and feats["elapsed_s"] == 1.0
    assert checkpoint_features(traj, Checkpoint(kind=CheckpointKind.ELAPSED_S, value=50)) is None


def test_labels_exclude_non_attempts():
    traj = build(2)
    assert feature_row(
        traj, CK, condition_key="k", outcome=OutcomeClass.AGENT_FAILURE
    ).eventual_failure
    assert (
        feature_row(
            traj, CK, condition_key="k", outcome=OutcomeClass.AGENT_SUCCESS
        ).eventual_failure
        is False
    )
    row = feature_row(traj, CK, condition_key="k", outcome=OutcomeClass.GRADER_ERROR)
    assert row.eventual_failure is None and row.checkpoint == "tool_results_2"


def test_synthetic_runs_produce_rows(synthetic_runs):
    rows = [
        feature_row(
            o.trajectory,
            Checkpoint(kind=CheckpointKind.EVENTS, value=2),
            condition_key=o.condition_key,
            outcome=o.outcome,
        )
        for o in synthetic_runs
    ]
    assert all(r is not None and r.features["n_events"] == 2 for r in rows)
