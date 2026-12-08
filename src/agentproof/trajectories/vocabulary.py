"""Versioned normalized action vocabulary (Task 3.6).

Maps observable trajectory events — native AgentProof events or events from
other frameworks — to a small, versioned set of action categories so that
trajectories can be compared across runs and frameworks. Only observable
events are mapped; nothing is inferred about hidden reasoning.

Vocabulary ``v1`` categories: ``plan``, ``model``, ``tool:<name>``,
``tool_error``, ``retry``, ``verify``, ``replan``, ``abstain``, ``escalate``,
``final``, ``error``, ``fault``. Tool-result events and confidence reports are
not actions and are dropped, except failed tool results (``tool_error``).
Framework aliases (e.g. OpenTelemetry/OpenAI span kinds) map through
``FRAMEWORK_ALIASES``; unknown external kinds become ``other`` and are counted,
never guessed.
"""

from __future__ import annotations

from collections.abc import Iterable

from agentproof.domain.trajectory import ActionType, EventType, RunTrajectory, TrajectoryEvent

VOCABULARY_VERSION = "v1"
CATEGORIES = frozenset(
    {"plan", "model", "tool", "tool_error", "retry", "verify", "replan", "abstain",
     "escalate", "final", "error", "fault", "other"}
)  # fmt: skip
ACTION_MAP = {
    ActionType.PLAN: "plan",
    ActionType.TOOL_USE: None,  # the tool_call event carries the tool action
    ActionType.OBSERVE: None,
    ActionType.VERIFY: "verify",
    ActionType.REPLAN: "replan",
    ActionType.ABSTAIN: "abstain",
    ActionType.ESCALATE: "escalate",
    ActionType.FINAL: "final",
}
# External framework event kinds -> v1 category.
FRAMEWORK_ALIASES: dict[str, dict[str, str]] = {
    "otel_genai": {
        "chat": "model",
        "text_completion": "model",
        "generate_content": "model",
        "execute_tool": "tool",
        "invoke_agent": "plan",
        "create_agent": "plan",
    },
    "openai_agents": {
        "generation": "model",
        "response": "model",
        "function": "tool",
        "mcp_tools": "tool",
        "handoff": "plan",
        "guardrail": "verify",
        "agent": "plan",
    },
}


def normalize_event(event: TrajectoryEvent) -> str | None:
    et = event.event_type
    if et is EventType.MODEL_CALL:
        return "model"
    if et is EventType.TOOL_CALL:
        return f"tool:{event.tool_name}"
    if et is EventType.TOOL_RESULT:
        return "tool_error" if event.error_type else None
    if et is EventType.RETRY:
        return "retry"
    if et is EventType.ERROR:
        return "error"
    if et is EventType.FAULT_INJECTED:
        return "fault"
    if et in (EventType.ACTION, EventType.TERMINATION) and event.action_type is not None:
        return ACTION_MAP[event.action_type]
    return None


def action_sequence(trajectory: RunTrajectory, *, collapse_tools: bool = False) -> list[str]:
    """Normalized observable actions in order; ``collapse_tools`` maps ``tool:x`` to ``tool``."""
    out = []
    for event in trajectory.events:
        action = normalize_event(event)
        if action is None:
            continue
        if collapse_tools and action.startswith("tool:"):
            action = "tool"
        out.append(action)
    return out


def normalize_external(framework: str, kinds: Iterable[str]) -> list[str]:
    aliases = FRAMEWORK_ALIASES.get(framework)
    if aliases is None:
        raise KeyError(f"no alias table for framework {framework!r}")
    return [aliases.get(kind, "other") for kind in kinds]


def category(action: str) -> str:
    return "tool" if action.startswith("tool:") else action
