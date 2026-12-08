from datetime import UTC, datetime, timedelta

import pytest

from agentproof.domain import EventType, RunTrajectory, TrajectoryEvent
from agentproof.trajectories.vocabulary import (
    CATEGORIES,
    VOCABULARY_VERSION,
    action_sequence,
    category,
    normalize_external,
)

T0 = datetime(2026, 1, 1, tzinfo=UTC)


def _traj(specs):
    events = [
        TrajectoryEvent(event_index=i, timestamp=T0 + timedelta(seconds=i), event_type=et, **kw)
        for i, (et, kw) in enumerate(specs)
    ]
    return RunTrajectory(
        run_id="r",
        task_id="t",
        agent_version="1",
        started_at=T0,
        ended_at=T0 + timedelta(seconds=len(specs)),
        events=tuple(events),
    )


TRAJ = _traj(
    [
        (EventType.MODEL_CALL, {}),
        (EventType.ACTION, {"action_type": "plan"}),
        (EventType.ACTION, {"action_type": "tool_use"}),
        (EventType.TOOL_CALL, {"tool_name": "calculator"}),
        (EventType.FAULT_INJECTED, {"tool_name": "calculator"}),
        (EventType.TOOL_RESULT, {"tool_name": "calculator", "error_type": "http_500"}),
        (EventType.RETRY, {"tool_name": "calculator", "retry_index": 1}),
        (EventType.TOOL_CALL, {"tool_name": "calculator"}),
        (EventType.TOOL_RESULT, {"tool_name": "calculator"}),
        (EventType.CONFIDENCE, {"confidence": {"channel": "self_reported", "value": 0.5}}),
        (EventType.TERMINATION, {"action_type": "final"}),
    ]
)


def test_native_events_map_to_v1_vocabulary():
    assert VOCABULARY_VERSION == "v1"
    assert action_sequence(TRAJ) == [
        "model",
        "plan",
        "tool:calculator",
        "fault",
        "tool_error",
        "retry",
        "tool:calculator",
        "final",
    ]
    assert action_sequence(TRAJ, collapse_tools=True).count("tool") == 2
    assert {category(a) for a in action_sequence(TRAJ)} <= CATEGORIES


def test_external_framework_aliases():
    assert normalize_external("openai_agents", ["generation", "function", "handoff", "weird"]) == [
        "model",
        "tool",
        "plan",
        "other",
    ]
    assert normalize_external("otel_genai", ["chat", "execute_tool"]) == ["model", "tool"]
    with pytest.raises(KeyError):
        normalize_external("unknown_fw", [])
