import json
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from pydantic import ValidationError

from agentproof.domain import (
    ConfidenceChannel,
    ConfidenceReport,
    EventType,
    RunTrajectory,
    TokenUsage,
    TrajectoryEvent,
    hash_payload,
)

ROOT = Path(__file__).resolve().parents[2]
T0 = datetime(2026, 1, 1, tzinfo=UTC)


def _ev(i, event_type, **kw):
    return TrajectoryEvent(
        event_index=i, timestamp=T0 + timedelta(seconds=i), event_type=event_type, **kw
    )


def _traj(events, **kw):
    base = dict(
        run_id="r1",
        task_id="t1",
        agent_version="1",
        started_at=T0,
        ended_at=T0 + timedelta(seconds=10),
        events=tuple(events),
    )
    base.update(kw)
    return RunTrajectory(**base)


def test_valid_trajectory_aggregates_usage_and_tools():
    args = hash_payload({"a": 2, "b": 3})
    traj = _traj(
        [
            _ev(0, EventType.MODEL_CALL, token_usage=TokenUsage(input_tokens=10, output_tokens=5)),
            _ev(1, EventType.TOOL_CALL, tool_name="calculator", args_hash=args),
            _ev(2, EventType.TOOL_RESULT, tool_name="calculator", result_hash=hash_payload(5)),
            _ev(
                3,
                EventType.MODEL_CALL,
                token_usage=TokenUsage(input_tokens=1, output_tokens=2, cached_input_tokens=4),
            ),
            _ev(4, EventType.TERMINATION, action_type="final"),
        ],
        final_output={"value": 5},
        confidence=ConfidenceReport(channel=ConfidenceChannel.SELF_REPORTED, value=0.9),
    )
    usage = traj.total_token_usage()
    assert (usage.input_tokens, usage.output_tokens, usage.cached_input_tokens) == (11, 7, 4)
    assert usage.reasoning_tokens is None  # unknown stays unknown
    assert traj.tool_names() == ["calculator"]
    assert traj.count(EventType.MODEL_CALL) == 2
    assert traj.wall_time_s == 10
    assert RunTrajectory.model_validate_json(traj.model_dump_json()) == traj


def test_event_indices_must_be_contiguous():
    with pytest.raises(ValidationError, match="contiguous"):
        _traj([_ev(0, EventType.MODEL_CALL), _ev(2, EventType.MODEL_CALL)])


def test_timestamps_must_not_go_backwards():
    late = TrajectoryEvent(
        event_index=0, timestamp=T0 + timedelta(seconds=2), event_type=EventType.MODEL_CALL
    )
    early = _ev(1, EventType.MODEL_CALL)
    with pytest.raises(ValidationError, match="backwards"):
        _traj([late, early])


def test_events_must_fall_inside_run_window():
    with pytest.raises(ValidationError, match="window"):
        _traj([_ev(0, EventType.MODEL_CALL)], started_at=T0 + timedelta(seconds=1))


@pytest.mark.parametrize(
    "event_type,kw,msg",
    [
        (EventType.TOOL_CALL, {}, "tool_name"),
        (EventType.ERROR, {}, "error_type"),
        (EventType.CONFIDENCE, {}, "confidence"),
        (EventType.RETRY, {}, "retry_index"),
    ],
)
def test_event_shape_rules(event_type, kw, msg):
    with pytest.raises(ValidationError, match=msg):
        _ev(0, event_type, **kw)


def test_confidence_is_typed_and_bounded():
    with pytest.raises(ValidationError):
        ConfidenceReport(channel="vibes", value=0.5)
    with pytest.raises(ValidationError):
        ConfidenceReport(channel=ConfidenceChannel.HEURISTIC, value=1.5)


def test_no_hidden_reasoning_field_is_accepted():
    with pytest.raises(ValidationError):
        TrajectoryEvent(
            event_index=0, timestamp=T0, event_type=EventType.MODEL_CALL, chain_of_thought="..."
        )


def test_hash_payload_is_key_order_independent():
    assert hash_payload({"a": 1, "b": 2}) == hash_payload({"b": 2, "a": 1})


FIXTURE_TYPES = {
    "model": EventType.MODEL_CALL,
    "tool_call": EventType.TOOL_CALL,
    "tool_result": EventType.TOOL_RESULT,
    "termination": EventType.TERMINATION,
}


def test_example_trajectory_fixture_shape_is_compatible():
    data = json.loads((ROOT / "examples/trajectory.json").read_text())
    events = [
        _ev(e["event_index"], FIXTURE_TYPES[e["event_type"]], tool_name=e.get("tool_name"))
        for e in data["events"]
    ]
    traj = _traj(
        events, run_id=data["run_id"], task_id=data["task_id"], final_output=data["final_output"]
    )
    assert traj.tool_names() == ["calculator"]
