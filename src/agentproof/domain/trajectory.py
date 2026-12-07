"""Normalized observable trajectory events.

Only observable behaviour is recorded: model calls, tool calls/results, actions,
errors, retries, confidence reports, timing, and usage. There is deliberately no
field for hidden chain-of-thought, and tool arguments/results are stored as
hashes (raw payloads stay in the tool layer), so trajectories can be shared
without exposing private inputs.

``RunTrajectory`` validates that events are contiguous (0..n-1) and that
timestamps never go backwards; missing steps are never fabricated.
"""

from __future__ import annotations

from datetime import datetime
from enum import StrEnum
from typing import Any

from pydantic import Field, model_validator

from agentproof.config.models import ConfidenceChannel
from agentproof.domain.base import DomainModel, Identifier, Sha256Hex, sha256_hex


class EventType(StrEnum):
    MODEL_CALL = "model_call"
    TOOL_CALL = "tool_call"
    TOOL_RESULT = "tool_result"
    ACTION = "action"
    ERROR = "error"
    RETRY = "retry"
    CONFIDENCE = "confidence"
    FAULT_INJECTED = "fault_injected"
    TERMINATION = "termination"


class ActionType(StrEnum):
    PLAN = "plan"
    TOOL_USE = "tool_use"
    OBSERVE = "observe"
    VERIFY = "verify"
    REPLAN = "replan"
    ABSTAIN = "abstain"
    ESCALATE = "escalate"
    FINAL = "final"


class ConfidenceReport(DomainModel):
    """A typed confidence value; channels are never compared as the same quantity."""

    channel: ConfidenceChannel
    value: float = Field(ge=0.0, le=1.0)
    schema_id: Identifier = "probability_0_1"
    source: Identifier | None = None


class TokenUsage(DomainModel):
    input_tokens: int = Field(default=0, ge=0)
    output_tokens: int = Field(default=0, ge=0)
    cached_input_tokens: int | None = Field(default=None, ge=0)
    reasoning_tokens: int | None = Field(default=None, ge=0)

    def __add__(self, other: TokenUsage) -> TokenUsage:
        def _opt(a: int | None, b: int | None) -> int | None:
            return None if a is None and b is None else (a or 0) + (b or 0)

        return TokenUsage(
            input_tokens=self.input_tokens + other.input_tokens,
            output_tokens=self.output_tokens + other.output_tokens,
            cached_input_tokens=_opt(self.cached_input_tokens, other.cached_input_tokens),
            reasoning_tokens=_opt(self.reasoning_tokens, other.reasoning_tokens),
        )


def hash_payload(payload: Any) -> str:
    """Hash for tool arguments/results so trajectories need not store raw payloads."""
    return sha256_hex(payload)


class TrajectoryEvent(DomainModel):
    event_index: int = Field(ge=0)
    timestamp: datetime
    event_type: EventType
    model_call_id: Identifier | None = None
    tool_name: Identifier | None = None
    tool_call_id: Identifier | None = None
    args_hash: Sha256Hex | None = None
    result_hash: Sha256Hex | None = None
    action_type: ActionType | None = None
    error_type: Identifier | None = None
    retry_index: int = Field(default=0, ge=0)
    token_usage: TokenUsage | None = None
    latency_ms: float | None = Field(default=None, ge=0)
    confidence: ConfidenceReport | None = None
    attributes: dict[str, str | int | float | bool] = {}

    @model_validator(mode="after")
    def _shape(self) -> TrajectoryEvent:
        if self.event_type in (EventType.TOOL_CALL, EventType.TOOL_RESULT) and not self.tool_name:
            raise ValueError(f"{self.event_type} events require tool_name")
        if self.event_type is EventType.ERROR and not self.error_type:
            raise ValueError("error events require error_type")
        if self.event_type is EventType.CONFIDENCE and self.confidence is None:
            raise ValueError("confidence events require a confidence report")
        if self.event_type is EventType.RETRY and self.retry_index < 1:
            raise ValueError("retry events require retry_index >= 1")
        return self


class RunTrajectory(DomainModel):
    run_id: Identifier
    task_id: Identifier
    agent_version: Identifier
    started_at: datetime
    ended_at: datetime
    events: tuple[TrajectoryEvent, ...] = ()
    final_output: dict[str, Any] | None = None
    confidence: ConfidenceReport | None = None

    @model_validator(mode="after")
    def _ordered(self) -> RunTrajectory:
        if self.ended_at < self.started_at:
            raise ValueError("ended_at precedes started_at")
        previous: datetime | None = None
        for expected_index, event in enumerate(self.events):
            if event.event_index != expected_index:
                raise ValueError(
                    f"event indices must be contiguous from 0: expected {expected_index}, "
                    f"got {event.event_index}"
                )
            if event.timestamp < self.started_at or event.timestamp > self.ended_at:
                raise ValueError(f"event {expected_index} timestamp outside the run window")
            if previous is not None and event.timestamp < previous:
                raise ValueError(f"event {expected_index} timestamp goes backwards")
            previous = event.timestamp
        return self

    @property
    def wall_time_s(self) -> float:
        return (self.ended_at - self.started_at).total_seconds()

    def total_token_usage(self) -> TokenUsage:
        total = TokenUsage()
        for event in self.events:
            if event.token_usage is not None:
                total = total + event.token_usage
        return total

    def count(self, event_type: EventType) -> int:
        return sum(1 for e in self.events if e.event_type is event_type)

    def tool_names(self) -> list[str]:
        return [
            e.tool_name
            for e in self.events
            if e.event_type is EventType.TOOL_CALL and e.tool_name is not None
        ]
