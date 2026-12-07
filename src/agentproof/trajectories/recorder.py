"""Builds a ``RunTrajectory`` from observable events as they happen.

The agent records model calls, actions, confidence, and errors; the tool layer
records tool calls/results. Indices are assigned in order and timestamps come
from one clock, so the trajectory is contiguous and time-ordered by
construction. Nothing is inferred or filled in afterwards.
"""

from __future__ import annotations

import threading
from typing import Any

from agentproof.domain.trajectory import (
    ActionType,
    ConfidenceReport,
    EventType,
    RunTrajectory,
    TokenUsage,
    TrajectoryEvent,
)
from agentproof.trajectories.clock import Clock


class TrajectoryRecorder:
    def __init__(self, run_id: str, task_id: str, agent_version: str, clock: Clock) -> None:
        self.run_id = run_id
        self.task_id = task_id
        self.agent_version = agent_version
        self.clock = clock
        self.started_at = clock.now()
        self._events: list[TrajectoryEvent] = []
        self._lock = threading.Lock()
        self._finished: RunTrajectory | None = None

    @property
    def events(self) -> tuple[TrajectoryEvent, ...]:
        with self._lock:
            return tuple(self._events)

    def record(self, event_type: EventType, **fields: Any) -> TrajectoryEvent:
        with self._lock:
            if self._finished is not None:
                raise RuntimeError("trajectory already finished")
            event = TrajectoryEvent(
                event_index=len(self._events),
                timestamp=self.clock.now(),
                event_type=event_type,
                **fields,
            )
            self._events.append(event)
            return event

    def model_call(
        self, model_call_id: str, usage: TokenUsage | None = None, latency_ms: float | None = None
    ) -> TrajectoryEvent:
        return self.record(
            EventType.MODEL_CALL,
            model_call_id=model_call_id,
            token_usage=usage,
            latency_ms=latency_ms,
        )

    def action(self, action_type: ActionType) -> TrajectoryEvent:
        return self.record(EventType.ACTION, action_type=action_type)

    def confidence(self, report: ConfidenceReport) -> TrajectoryEvent:
        return self.record(EventType.CONFIDENCE, confidence=report)

    def error(self, error_type: str, **attributes: str | int | float | bool) -> TrajectoryEvent:
        return self.record(EventType.ERROR, error_type=error_type, attributes=attributes)

    def finish(
        self,
        final_output: dict[str, Any] | None,
        confidence: ConfidenceReport | None = None,
        *,
        termination: ActionType = ActionType.FINAL,
    ) -> RunTrajectory:
        if self._finished is not None:
            return self._finished
        self.record(EventType.TERMINATION, action_type=termination)
        with self._lock:
            self._finished = RunTrajectory(
                run_id=self.run_id,
                task_id=self.task_id,
                agent_version=self.agent_version,
                started_at=self.started_at,
                ended_at=self.clock.now(),
                events=tuple(self._events),
                final_output=final_output,
                confidence=confidence,
            )
            return self._finished
