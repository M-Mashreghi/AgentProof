from typing import Any

import pytest

from agentproof.agents import (
    AgentAdapter,
    AgentCapability,
    AgentContractError,
    AgentResult,
    AgentRunContext,
    AgentStatus,
    ToolResult,
    run_agent,
)
from agentproof.domain import (
    AgentEvaluationUnit,
    ConfidenceChannel,
    ConfidenceReport,
    EventType,
    PublicTaskContext,
    TaskRef,
    TokenUsage,
)
from agentproof.trajectories import ManualClock, TrajectoryRecorder

REF = TaskRef(benchmark_id="b", benchmark_version=1, task_id="t1", task_version=1)
CTX = AgentRunContext(run_id="r1", seed=1, task=PublicTaskContext(ref=REF, instruction="x"))


class EchoAgent(AgentAdapter):
    def __init__(
        self,
        caps=frozenset(),
        confidence=None,
        status=AgentStatus.COMPLETED,
        channel="self_reported",
    ):
        self.caps, self.conf, self.status, self.channel = caps, confidence, status, channel
        self.calls: list[str] = []

    def evaluation_unit(self) -> AgentEvaluationUnit:
        return AgentEvaluationUnit.model_validate(
            {
                "agent_id": "echo",
                "agent_version": 1,
                "model": {"provider": "mock", "model_id": "m"},
                "scaffold": {"name": "s", "version": 1},
                "confidence_channel": self.channel,
            }
        )

    def capabilities(self):
        return self.caps

    def setup(self, context):
        self.calls.append("setup")

    def run(self, context, tools, recorder):
        self.calls.append("run")
        recorder.model_call("m1", TokenUsage(input_tokens=3, output_tokens=1))
        result: ToolResult = tools("calculator", {"a": 1})
        return AgentResult(status=self.status, final_output={"ok": result.ok}, confidence=self.conf)

    def teardown(self):
        self.calls.append("teardown")


def _tools(name: str, args: dict[str, Any]) -> ToolResult:
    return ToolResult(tool_name=name, ok=True, output={"value": 1})


def _recorder():
    return TrajectoryRecorder("r1", "t1", "1", ManualClock())


def test_hooks_run_in_order_and_trajectory_is_recorded():
    agent, rec = EchoAgent(), _recorder()
    result = run_agent(agent, CTX, _tools, rec)
    assert agent.calls == ["setup", "run", "teardown"]
    assert result.final_output == {"ok": True}
    traj = rec.finish(result.final_output)
    assert [e.event_type for e in traj.events] == [EventType.MODEL_CALL, EventType.TERMINATION]


def test_confidence_requires_declared_capability_and_channel():
    report = ConfidenceReport(channel=ConfidenceChannel.SELF_REPORTED, value=0.8)
    with pytest.raises(AgentContractError, match="self_confidence"):
        run_agent(EchoAgent(confidence=report), CTX, _tools, _recorder())
    caps = frozenset({AgentCapability.SELF_CONFIDENCE})
    wrong = ConfidenceReport(channel=ConfidenceChannel.HEURISTIC, value=0.8)
    with pytest.raises(AgentContractError, match="channel"):
        run_agent(EchoAgent(caps=caps, confidence=wrong), CTX, _tools, _recorder())
    rec = _recorder()
    result = run_agent(EchoAgent(caps=caps, confidence=report), CTX, _tools, rec)
    assert result.confidence == report
    assert rec.events[-1].event_type is EventType.CONFIDENCE


def test_teardown_runs_even_when_contract_fails():
    agent = EchoAgent(status=AgentStatus.ABSTAINED)
    with pytest.raises(AgentContractError, match="abstention"):
        run_agent(agent, CTX, _tools, _recorder())
    assert agent.calls[-1] == "teardown"


def test_recorder_is_deterministic_with_manual_clock():
    def build():
        clock = ManualClock()
        rec = TrajectoryRecorder("r1", "t1", "1", clock)
        rec.model_call("m1")
        clock.advance(1.5)
        rec.error("tool_timeout", tool="calculator")
        return rec.finish(None)

    assert build() == build()
    traj = build()
    assert traj.wall_time_s == 1.5
    with pytest.raises(ValueError):
        ManualClock().advance(-1)


def test_recorder_refuses_events_after_finish():
    rec = _recorder()
    first = rec.finish({})
    assert rec.finish({}) is first
    with pytest.raises(RuntimeError):
        rec.model_call("late")
