"""AgentAdapter interface.

An agent adapter wraps one ``AgentEvaluationUnit`` (model, scaffold, prompt,
tools, memory, reasoning kept separate) and exposes hooks:

* ``setup(context)`` before a run, ``teardown()`` after it;
* ``run(context, tools, recorder)``: solve one task using only the public task
  context and the ``ToolInvoker``; observable steps go to the recorder;
* ``confidence(context, result)``: the typed confidence report for the run.

Capabilities are explicit. An agent that does not declare ``self_confidence``
may not return a confidence value, and reported confidence must use the
channel declared in its evaluation unit, so channels are never mixed.
"""

from __future__ import annotations

from abc import ABC, abstractmethod
from enum import StrEnum
from typing import Any, Protocol

from pydantic import Field

from agentproof.benchmarks.base import ToolSpec
from agentproof.domain.agent_unit import AgentEvaluationUnit
from agentproof.domain.base import DomainModel, Identifier, sha256_hex
from agentproof.domain.benchmark import PublicTaskContext
from agentproof.domain.trajectory import ConfidenceReport
from agentproof.trajectories.recorder import TrajectoryRecorder


class AgentCapability(StrEnum):
    TOOL_USE = "tool_use"
    SELF_CONFIDENCE = "self_confidence"
    TRAJECTORY_CAPTURE = "trajectory_capture"
    ABSTENTION = "abstention"


class AgentContractError(RuntimeError):
    """The agent violated its declared capabilities or result contract."""


class ToolResult(DomainModel):
    """What the agent sees from a tool call: output or a typed error, never a raise."""

    tool_name: Identifier
    ok: bool
    output: Any = None
    error_type: Identifier | None = None
    error_message: str = ""


class ToolInvoker(Protocol):
    def __call__(self, tool_name: str, args: dict[str, Any]) -> ToolResult: ...


class AgentStatus(StrEnum):
    COMPLETED = "completed"
    ABSTAINED = "abstained"
    GAVE_UP = "gave_up"


class AgentRunContext(DomainModel):
    run_id: Identifier
    seed: int = Field(ge=0)
    repeat_index: int = Field(default=0, ge=0)
    task: PublicTaskContext
    tools: tuple[ToolSpec, ...] = ()


class AgentResult(DomainModel):
    status: AgentStatus = AgentStatus.COMPLETED
    final_output: dict[str, Any] | None = None
    confidence: ConfidenceReport | None = None


class AgentAdapter(ABC):
    @abstractmethod
    def evaluation_unit(self) -> AgentEvaluationUnit:
        """The canonical unit this adapter evaluates."""

    def capabilities(self) -> frozenset[AgentCapability]:
        return frozenset()

    def setup(self, context: AgentRunContext) -> None:  # noqa: B027 - optional hook
        """Prepare for one run. Must not carry state from earlier runs."""

    @abstractmethod
    def run(
        self, context: AgentRunContext, tools: ToolInvoker, recorder: TrajectoryRecorder
    ) -> AgentResult: ...

    def confidence(self, context: AgentRunContext, result: AgentResult) -> ConfidenceReport | None:
        return result.confidence

    def teardown(self) -> None:  # noqa: B027 - optional hook
        """Release per-run resources."""

    def isolation_state(self) -> dict[str, Any]:
        """Observable cross-run state (memory, caches). Must be empty-equivalent between runs."""
        return {}

    def state_fingerprint(self) -> str:
        return sha256_hex(self.isolation_state())

    def reset_state(self) -> None:  # noqa: B027 - optional hook
        """Drop any cross-run state; called by the isolation guard when state is found."""


def validate_result(agent: AgentAdapter, result: AgentResult) -> ConfidenceReport | None:
    """Check a result against the agent's declared capabilities; return its confidence."""
    caps = agent.capabilities()
    unit = agent.evaluation_unit()
    if result.status is AgentStatus.ABSTAINED and AgentCapability.ABSTENTION not in caps:
        raise AgentContractError("agent abstained without declaring the abstention capability")
    report = result.confidence
    if report is None:
        return None
    if AgentCapability.SELF_CONFIDENCE not in caps:
        raise AgentContractError("agent returned confidence without declaring self_confidence")
    if unit.confidence_channel is not None and report.channel.value != unit.confidence_channel:
        raise AgentContractError(
            f"confidence channel {report.channel.value!r} does not match the declared "
            f"{unit.confidence_channel!r}"
        )
    return report


def run_agent(
    agent: AgentAdapter,
    context: AgentRunContext,
    tools: ToolInvoker,
    recorder: TrajectoryRecorder,
) -> AgentResult:
    """setup → run → confidence hook → teardown, with contract checks."""
    agent.setup(context)
    try:
        result = agent.run(context, tools, recorder)
        report = agent.confidence(context, result)
        result = result.model_copy(update={"confidence": report})
        validate_result(agent, result)
        if report is not None:
            recorder.confidence(report)
        return result
    finally:
        agent.teardown()
