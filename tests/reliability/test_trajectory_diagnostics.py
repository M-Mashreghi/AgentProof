from datetime import UTC, datetime, timedelta

from agentproof.domain import EventType, RunTrajectory, TrajectoryEvent, hash_payload
from agentproof.reliability.diagnostics import DiagnosticThresholds, diagnose, flag_rates

T0 = datetime(2026, 1, 1, tzinfo=UTC)
H1, H2 = hash_payload({"a": 1}), hash_payload({"a": 2})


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


def call(tool, h=H1):
    return (EventType.TOOL_CALL, {"tool_name": tool, "args_hash": h})


MODEL = (EventType.MODEL_CALL, {})
FINAL = (EventType.TERMINATION, {"action_type": "final"})


def test_clean_trajectory_has_no_flags():
    d = diagnose(_traj([MODEL, call("calc"), MODEL, FINAL]))
    assert d.flags == () and d.length == 4 and d.tool_churn == 0.0


def test_loop_detected_through_interleaved_model_calls():
    specs = []
    for _ in range(5):
        specs += [MODEL, call("search")]
    d = diagnose(_traj(specs + [FINAL]))
    assert d.max_repeat_run == 5 and d.repeated_calls == 4
    assert "loop" in d.flags


def test_retry_loop():
    specs = [call("calc")]
    for i in range(1, 4):
        specs += [(EventType.RETRY, {"tool_name": "calc", "retry_index": i}), call("calc")]
    d = diagnose(_traj(specs))
    assert d.retries == 3 and d.max_retry_chain == 3 and "retry_loop" in d.flags


def test_tool_churn_and_long_trajectory():
    specs = [call(t, h) for t, h in zip("abcdabcd", [H1, H2] * 4, strict=True)]
    d = diagnose(_traj(specs), DiagnosticThresholds(max_length=5))
    assert d.tool_switches == 7 and d.tool_churn == 7 / 8
    assert {"tool_churn", "long_trajectory"} <= set(d.flags)


def test_flag_rates():
    clean = diagnose(_traj([MODEL, FINAL]))
    loopy = diagnose(_traj([call("s")] * 5))
    rates = flag_rates([clean, loopy])
    assert rates["loop"] == 0.5 and rates["retry_loop"] == 0.0
    assert flag_rates([])["loop"] == 0.0
