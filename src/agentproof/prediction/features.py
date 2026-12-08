"""Causal partial-trajectory features (Task 5.5).

``checkpoint_features(trajectory, checkpoint)`` computes features from the
events **strictly up to the checkpoint** and nothing after it:

* the trajectory is truncated first (``truncate``) — final output, final
  confidence, end time and total length are not visible;
* checkpoints are defined by observable progress only: after the first ``n``
  events (``events``), after the ``n``-th tool result (``tool_results``), or at
  ``elapsed_s`` seconds since start. Fractions of the full trajectory are not
  allowed because they reveal the final length;
* confidence features use only ``confidence`` events emitted before the
  checkpoint, and record the channel so self-reported and other channels are
  never mixed.

``FeatureRow`` keeps the run identity fields needed for grouped splits (task id,
run id, condition key) and the label ``eventual_failure`` (``None`` for
non-attempts: grader/environment errors are not agent failures).
"""

from __future__ import annotations

from enum import StrEnum

from pydantic import Field

from agentproof.domain.base import DomainModel
from agentproof.domain.grading import OutcomeClass
from agentproof.domain.trajectory import EventType, RunTrajectory
from agentproof.reliability.diagnostics import diagnose

FEATURE_VERSION = 1
FEATURE_NAMES: tuple[str, ...] = (
    "n_events",
    "n_model_calls",
    "n_tool_calls",
    "n_tool_errors",
    "tool_error_rate",
    "trailing_errors",
    "repeated_calls",
    "max_repeat_run",
    "retries",
    "max_retry_chain",
    "distinct_tools",
    "elapsed_s",
    "input_tokens",
    "output_tokens",
    "has_confidence",
    "last_confidence",
)


class CheckpointKind(StrEnum):
    EVENTS = "events"
    TOOL_RESULTS = "tool_results"
    ELAPSED_S = "elapsed_s"


class Checkpoint(DomainModel):
    kind: CheckpointKind
    value: float = Field(gt=0)

    @property
    def name(self) -> str:
        return f"{self.kind.value}_{self.value:g}"


def cutoff(trajectory: RunTrajectory, checkpoint: Checkpoint) -> int | None:
    """Number of events visible at the checkpoint, or ``None`` if never reached."""
    events = trajectory.events
    if checkpoint.kind is CheckpointKind.EVENTS:
        n = int(checkpoint.value)
        return n if len(events) >= n else None
    if checkpoint.kind is CheckpointKind.TOOL_RESULTS:
        seen = 0
        for e in events:
            if e.event_type is EventType.TOOL_RESULT:
                seen += 1
                if seen == int(checkpoint.value):
                    return e.event_index + 1
        return None
    limit = checkpoint.value
    if trajectory.wall_time_s < limit:
        return None
    return sum(1 for e in events if (e.timestamp - trajectory.started_at).total_seconds() < limit)


def truncate(trajectory: RunTrajectory, n_events: int) -> RunTrajectory:
    events = trajectory.events[:n_events]
    end = events[-1].timestamp if events else trajectory.started_at
    return RunTrajectory(
        run_id=trajectory.run_id,
        task_id=trajectory.task_id,
        agent_version=trajectory.agent_version,
        started_at=trajectory.started_at,
        ended_at=end,
        events=events,
    )


class FeatureRow(DomainModel):
    feature_version: int = FEATURE_VERSION
    run_id: str
    task_id: str
    condition_key: str
    checkpoint: str
    features: dict[str, float]
    confidence_channel: str | None = None
    eventual_failure: bool | None = None


def checkpoint_features(
    trajectory: RunTrajectory, checkpoint: Checkpoint
) -> tuple[dict[str, float], str | None] | None:
    n = cutoff(trajectory, checkpoint)
    if n is None:
        return None
    partial = truncate(trajectory, n)
    events = partial.events
    calls = [e for e in events if e.event_type is EventType.TOOL_CALL]
    results = [e for e in events if e.event_type is EventType.TOOL_RESULT]
    errors = [e for e in results if e.error_type is not None]
    trailing = 0
    for e in reversed(results):
        if e.error_type is None:
            break
        trailing += 1
    diag = diagnose(partial)
    tokens = partial.total_token_usage()
    confidences = [e.confidence for e in events if e.confidence is not None]
    last = confidences[-1] if confidences else None
    if checkpoint.kind is CheckpointKind.ELAPSED_S:
        elapsed = checkpoint.value
    else:
        elapsed = partial.wall_time_s
    features = {
        "n_events": float(len(events)),
        "n_model_calls": float(sum(1 for e in events if e.event_type is EventType.MODEL_CALL)),
        "n_tool_calls": float(len(calls)),
        "n_tool_errors": float(len(errors)),
        "tool_error_rate": len(errors) / len(results) if results else 0.0,
        "trailing_errors": float(trailing),
        "repeated_calls": float(diag.repeated_calls),
        "max_repeat_run": float(diag.max_repeat_run),
        "retries": float(diag.retries),
        "max_retry_chain": float(diag.max_retry_chain),
        "distinct_tools": float(len({e.tool_name for e in calls})),
        "elapsed_s": float(elapsed),
        "input_tokens": float(tokens.input_tokens),
        "output_tokens": float(tokens.output_tokens),
        "has_confidence": 1.0 if last else 0.0,
        "last_confidence": last.value if last else 0.0,
    }
    return features, (last.channel.value if last else None)


def feature_row(
    trajectory: RunTrajectory,
    checkpoint: Checkpoint,
    *,
    condition_key: str,
    outcome: OutcomeClass | None = None,
) -> FeatureRow | None:
    computed = checkpoint_features(trajectory, checkpoint)
    if computed is None:
        return None
    features, channel = computed
    label = None
    if outcome in (OutcomeClass.AGENT_SUCCESS, OutcomeClass.AGENT_FAILURE):
        label = outcome is OutcomeClass.AGENT_FAILURE
    return FeatureRow(
        run_id=trajectory.run_id,
        task_id=trajectory.task_id,
        condition_key=condition_key,
        checkpoint=checkpoint.name,
        features=features,
        confidence_channel=channel,
        eventual_failure=label,
    )
