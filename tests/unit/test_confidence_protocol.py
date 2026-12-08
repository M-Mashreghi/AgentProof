from datetime import UTC, datetime, timedelta

import pytest

from agentproof.agents.confidence import (
    CONFIDENCE_INSTRUCTION,
    ConfidenceProtocolError,
    extract_confidence,
    parse_confidence,
    self_report,
)
from agentproof.config.models import ConfidenceChannel
from agentproof.domain import ConfidenceReport, EventType, RunTrajectory, TrajectoryEvent

T0 = datetime(2026, 1, 1, tzinfo=UTC)
SELF = ConfidenceReport(channel=ConfidenceChannel.SELF_REPORTED, value=0.8)


@pytest.mark.parametrize(
    "raw,value", [(0.8, 0.8), (1, 1.0), ("0.25", 0.25), (" 85% ", 0.85), (0, 0.0)]
)
def test_parse_valid(raw, value):
    assert parse_confidence(raw) == pytest.approx(value)


@pytest.mark.parametrize(
    "raw", [True, None, 1.2, -0.1, "150%", "high", float("nan"), float("inf"), [0.5]]
)
def test_parse_invalid_never_clamps(raw):
    with pytest.raises(ConfidenceProtocolError):
        parse_confidence(raw)


def test_self_report_is_typed():
    r = self_report("90%", source="agent")
    assert r.channel is ConfidenceChannel.SELF_REPORTED and r.value == pytest.approx(0.9)
    assert "between 0 and 1" in CONFIDENCE_INSTRUCTION


def _traj(specs, confidence=None):
    events = tuple(
        TrajectoryEvent(event_index=i, timestamp=T0 + timedelta(seconds=i), event_type=et, **kw)
        for i, (et, kw) in enumerate(specs)
    )
    return RunTrajectory(
        run_id="r",
        task_id="t",
        agent_version="1",
        started_at=T0,
        ended_at=T0 + timedelta(seconds=len(specs)),
        events=events,
        confidence=confidence,
    )


CONF = (EventType.CONFIDENCE, {"confidence": SELF})
END = (EventType.TERMINATION, {"action_type": "final"})


def test_extract_valid_and_missing():
    rec = extract_confidence(_traj([CONF, END], confidence=SELF))
    assert rec.value == 0.8 and rec.event_index == 0
    missing = extract_confidence(_traj([END]))
    assert missing.value is None


def test_confidence_after_termination_rejected():
    with pytest.raises(ConfidenceProtocolError, match="after the run terminated"):
        extract_confidence(_traj([END, CONF]))


def test_duplicate_and_wrong_channel_rejected():
    with pytest.raises(ConfidenceProtocolError, match="more than once"):
        extract_confidence(_traj([CONF, CONF, END]))
    heur = (EventType.CONFIDENCE, {"confidence": ConfidenceReport(channel="heuristic", value=0.8)})
    with pytest.raises(ConfidenceProtocolError, match="heuristic"):
        extract_confidence(_traj([heur, END]))


def test_trajectory_value_must_match_event():
    other = SELF.model_copy(update={"value": 0.1})
    with pytest.raises(ConfidenceProtocolError, match="differs"):
        extract_confidence(_traj([CONF, END], confidence=other))


def test_mock_agent_runs_follow_protocol(synthetic_runs):
    for run in synthetic_runs:
        rec = extract_confidence(run.trajectory)
        assert rec.value == run.confidence
