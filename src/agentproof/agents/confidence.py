"""Self-reported confidence protocol (Task 4.1).

Standardizes how an agent's own confidence is collected:

* ``CONFIDENCE_INSTRUCTION`` is the versioned wording given to agents;
* ``parse_confidence`` accepts a probability in [0, 1] (number or numeric
  string) or a percentage string (``"85%"``) and rejects booleans, NaN/inf, and
  out-of-range values — it never clamps or guesses;
* ``extract_confidence`` reads the confidence from a trajectory and checks
  timing: it must be recorded *before* the run terminates (so it can never be
  produced after, or informed by, grading), exactly once per channel, and with
  the expected typed channel. A missing confidence is reported as missing, not
  imputed.
"""

from __future__ import annotations

import math
from typing import Any

from agentproof.config.models import ConfidenceChannel
from agentproof.domain.base import DomainModel, Identifier
from agentproof.domain.trajectory import ConfidenceReport, EventType, RunTrajectory

PROTOCOL_VERSION = "self_confidence_v1"
CONFIDENCE_INSTRUCTION = (
    "After your final answer, report your confidence that the answer is fully correct "
    "as a probability between 0 and 1 (for example 0.85). Report it before finishing."
)


class ConfidenceProtocolError(ValueError):
    """A confidence value or its timing violates the protocol."""


def parse_confidence(raw: Any) -> float:
    if isinstance(raw, bool) or raw is None:
        raise ConfidenceProtocolError(f"not a confidence value: {raw!r}")
    if isinstance(raw, str):
        text = raw.strip()
        try:
            value = float(text[:-1]) / 100 if text.endswith("%") else float(text)
        except ValueError:
            raise ConfidenceProtocolError(f"unparseable confidence {raw!r}") from None
    elif isinstance(raw, int | float):
        value = float(raw)
    else:
        raise ConfidenceProtocolError(f"unsupported confidence type {type(raw).__name__}")
    if not math.isfinite(value) or not 0.0 <= value <= 1.0:
        raise ConfidenceProtocolError(f"confidence {raw!r} outside [0, 1]")
    return value


def self_report(raw: Any, source: str | None = None) -> ConfidenceReport:
    return ConfidenceReport(
        channel=ConfidenceChannel.SELF_REPORTED,
        value=parse_confidence(raw),
        schema_id="probability_0_1",
        source=source,
    )


class ConfidenceRecord(DomainModel):
    run_id: Identifier
    channel: ConfidenceChannel
    value: float | None  # None = missing, never imputed
    event_index: int | None
    protocol_version: str = PROTOCOL_VERSION


def extract_confidence(
    trajectory: RunTrajectory, channel: ConfidenceChannel = ConfidenceChannel.SELF_REPORTED
) -> ConfidenceRecord:
    events = [
        e
        for e in trajectory.events
        if e.event_type is EventType.CONFIDENCE and e.confidence is not None
    ]
    channels = [e.confidence.channel for e in events if e.confidence is not None]
    wrong = [c for c in channels if c is not channel]
    if wrong:
        raise ConfidenceProtocolError(
            f"confidence reported on channel {wrong[0].value!r} but {channel.value!r} was expected"
        )
    if len(events) > 1:
        raise ConfidenceProtocolError("confidence reported more than once")
    terminations = [
        e.event_index for e in trajectory.events if e.event_type is EventType.TERMINATION
    ]
    if not events:
        return ConfidenceRecord(
            run_id=trajectory.run_id, channel=channel, value=None, event_index=None
        )
    event = events[0]
    if terminations and event.event_index > terminations[0]:
        raise ConfidenceProtocolError("confidence recorded after the run terminated")
    if trajectory.confidence is not None and trajectory.confidence != event.confidence:
        raise ConfidenceProtocolError("trajectory confidence differs from the recorded event")
    assert event.confidence is not None
    return ConfidenceRecord(
        run_id=trajectory.run_id,
        channel=channel,
        value=event.confidence.value,
        event_index=event.event_index,
    )
