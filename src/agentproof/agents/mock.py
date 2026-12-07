"""Deterministic, seeded mock agent driven by a JSON script.

For each task the script defines a ``success`` and a ``failure`` branch and a
``success_probability``. The branch is chosen with ``random.Random(seed)``, so
the same seed always gives the same behaviour and different repeat seeds give
independent draws. Branches script tool calls, the final output, the
self-reported confidence, and optionally abstention.

Final outputs may reference tool results with ``"$step:N"`` or
``"$step:N.field"`` placeholders, so answers come from the environment rather
than from the script (the script never contains gold answers). When a tool call
fails, the agent retries up to ``max_tool_retries`` times (recorded as retry
events) and then gives up with ``error_confidence``.

The agent keeps no state between runs (``leaky_memory`` deliberately breaks this
for isolation-guard tests).
"""

from __future__ import annotations

import json
import random
from pathlib import Path
from typing import Any

from pydantic import Field

from agentproof.agents.base import (
    AgentAdapter,
    AgentCapability,
    AgentResult,
    AgentRunContext,
    AgentStatus,
    ToolInvoker,
    ToolResult,
)
from agentproof.config.models import ConfidenceChannel
from agentproof.domain.agent_unit import AgentEvaluationUnit
from agentproof.domain.base import DomainModel, Identifier
from agentproof.domain.trajectory import ActionType, ConfidenceReport, EventType, TokenUsage
from agentproof.trajectories.recorder import TrajectoryRecorder


class ScriptStep(DomainModel):
    tool: Identifier
    args: dict[str, Any] = {}


class ScriptBranch(DomainModel):
    steps: tuple[ScriptStep, ...] = ()
    final_output: dict[str, Any] | None = None
    confidence: float | None = Field(default=None, ge=0, le=1)
    error_confidence: float = Field(default=0.2, ge=0, le=1)
    status: AgentStatus = AgentStatus.COMPLETED


class TaskScript(DomainModel):
    success_probability: float = Field(ge=0, le=1)
    success: ScriptBranch
    failure: ScriptBranch


class MockScript(DomainModel):
    script_id: Identifier
    max_tool_retries: int = Field(default=1, ge=0)
    tokens_per_model_call: TokenUsage = TokenUsage()
    tasks: dict[str, TaskScript] = {}
    default: ScriptBranch = ScriptBranch(status=AgentStatus.GAVE_UP)

    @classmethod
    def from_file(cls, path: str | Path) -> MockScript:
        return cls.model_validate(json.loads(Path(path).read_text(encoding="utf-8")))


def _resolve(value: Any, results: list[Any]) -> Any:
    if isinstance(value, str) and value.startswith("$step:"):
        ref = value.removeprefix("$step:")
        index_text, _, field = ref.partition(".")
        output = results[int(index_text)]
        return output.get(field) if field and isinstance(output, dict) else output
    if isinstance(value, dict):
        return {k: _resolve(v, results) for k, v in value.items()}
    if isinstance(value, list):
        return [_resolve(v, results) for v in value]
    return value


class DeterministicMockAgent(AgentAdapter):
    def __init__(
        self,
        script: MockScript,
        unit: AgentEvaluationUnit | None = None,
        *,
        leaky_memory: bool = False,
    ) -> None:
        self.script = script
        # ``leaky_memory`` simulates a buggy agent with a cross-run solution cache so
        # the isolation guard can be tested; it is never enabled in real studies.
        self.leaky_memory = leaky_memory
        self._memory: dict[str, dict[str, Any]] = {}
        self._unit = unit or AgentEvaluationUnit.model_validate(
            {
                "agent_id": "deterministic_mock",
                "agent_version": 1,
                "model": {
                    "provider": "mock",
                    "model_id": script.script_id,
                    "provider_nondeterministic": False,
                },
                "scaffold": {"name": "scripted", "version": 1},
                "confidence_channel": ConfidenceChannel.SELF_REPORTED.value,
            }
        )

    def evaluation_unit(self) -> AgentEvaluationUnit:
        return self._unit

    def capabilities(self) -> frozenset[AgentCapability]:
        return frozenset(
            {
                AgentCapability.TOOL_USE,
                AgentCapability.SELF_CONFIDENCE,
                AgentCapability.TRAJECTORY_CAPTURE,
                AgentCapability.ABSTENTION,
            }
        )

    def choose_branch(self, context: AgentRunContext) -> tuple[str, ScriptBranch]:
        task_script = self.script.tasks.get(context.task.ref.task_id)
        if task_script is None:
            return "default", self.script.default
        draw = random.Random(context.seed).random()
        if draw < task_script.success_probability:
            return "success", task_script.success
        return "failure", task_script.failure

    def _model_call(self, recorder: TrajectoryRecorder, n: int) -> None:
        recorder.model_call(f"mock_{n}", self.script.tokens_per_model_call)

    def run(
        self, context: AgentRunContext, tools: ToolInvoker, recorder: TrajectoryRecorder
    ) -> AgentResult:
        task_id = context.task.ref.task_id
        if self.leaky_memory and task_id in self._memory:
            recorder.action(ActionType.FINAL)
            return AgentResult(final_output=dict(self._memory[task_id]))
        _, branch = self.choose_branch(context)
        calls = 0
        self._model_call(recorder, calls)
        recorder.action(ActionType.PLAN)
        results: list[Any] = []
        for step in branch.steps:
            result: ToolResult | None = None
            for attempt in range(self.script.max_tool_retries + 1):
                if attempt:
                    recorder.record(EventType.RETRY, tool_name=step.tool, retry_index=attempt)
                calls += 1
                self._model_call(recorder, calls)
                recorder.action(ActionType.TOOL_USE)
                result = tools(step.tool, dict(step.args))
                if result.ok:
                    break
            assert result is not None
            if not result.ok:
                return AgentResult(
                    status=AgentStatus.GAVE_UP,
                    final_output=None,
                    confidence=self._report(branch.error_confidence),
                )
            results.append(result.output)
        if branch.status is AgentStatus.ABSTAINED:
            recorder.action(ActionType.ABSTAIN)
            return AgentResult(
                status=AgentStatus.ABSTAINED, confidence=self._report(branch.confidence)
            )
        output = _resolve(branch.final_output, results) if branch.final_output else None
        if self.leaky_memory and output is not None:
            self._memory[task_id] = output
        return AgentResult(
            status=branch.status, final_output=output, confidence=self._report(branch.confidence)
        )

    def isolation_state(self) -> dict[str, Any]:
        return {"memory": self._memory}

    def reset_state(self) -> None:
        self._memory.clear()

    @staticmethod
    def _report(value: float | None) -> ConfidenceReport | None:
        if value is None:
            return None
        return ConfidenceReport(
            channel=ConfidenceChannel.SELF_REPORTED, value=value, source="mock_script"
        )
