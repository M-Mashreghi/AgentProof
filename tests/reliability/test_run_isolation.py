from pathlib import Path

import pytest

from agentproof.agents import AgentRunContext, DeterministicMockAgent, MockScript
from agentproof.benchmarks import SyntheticBenchmarkAdapter
from agentproof.domain import PublicTaskContext
from agentproof.runs import (
    ArtifactRegistry,
    IsolationViolation,
    RunIsolationGuard,
    RunRequest,
    SingleRunOrchestrator,
    TaskCacheRegistry,
)
from agentproof.trajectories import ManualClock

ROOT = Path(__file__).resolve().parents[2]
SCRIPT = MockScript.from_file(ROOT / "examples/mock_agent_script.json")
ADAPTER = SyntheticBenchmarkAdapter(root=ROOT)


def _orch(tmp_path, guard):
    return SingleRunOrchestrator(
        ADAPTER, ArtifactRegistry(tmp_path), study_id="s", clock_factory=ManualClock, guard=guard
    )


def _success_seed():
    agent = DeterministicMockAgent(SCRIPT)
    for s in range(200):
        ctx = AgentRunContext(run_id="x", seed=s, task=ADAPTER.task_context("t1"))
        if agent.choose_branch(ctx)[0] == "success":
            return s
    raise AssertionError


def _failure_seed():
    agent = DeterministicMockAgent(SCRIPT)
    for s in range(200):
        ctx = AgentRunContext(run_id="x", seed=s, task=ADAPTER.task_context("t1"))
        if agent.choose_branch(ctx)[0] == "failure":
            return s
    raise AssertionError


def test_unguarded_leaky_agent_reuses_prior_answer(tmp_path):
    """Demonstrates the bug the guard exists for: a solution cache masks failures."""
    agent = DeterministicMockAgent(SCRIPT, leaky_memory=True)
    orch = _orch(tmp_path, guard=None)
    orch.run(agent, RunRequest(task_id="t1", seed=_success_seed()))
    second = orch.run(agent, RunRequest(task_id="t1", seed=_failure_seed()))
    assert second.outcome.is_success  # wrong: the failure seed "succeeded" from memory


def test_guard_resets_cross_run_memory(tmp_path):
    agent = DeterministicMockAgent(SCRIPT, leaky_memory=True)
    orch = _orch(tmp_path, guard=RunIsolationGuard())
    first = orch.run(agent, RunRequest(task_id="t1", seed=_success_seed()))
    assert first.isolation_findings == ()
    second = orch.run(agent, RunRequest(task_id="t1", seed=_failure_seed()))
    assert not second.outcome.is_success  # independent again
    assert [f.kind for f in second.isolation_findings] == ["agent_state"]
    assert second.isolation_findings[0].resolved
    artifact = orch.registry.load("s", second.run_id)["isolation"]
    assert artifact["guarded"] and artifact["findings"][0]["kind"] == "agent_state"


class _Unresettable(DeterministicMockAgent):
    def reset_state(self):
        pass


def test_unresettable_state_refuses_the_run(tmp_path):
    agent = _Unresettable(SCRIPT, leaky_memory=True)
    orch = _orch(tmp_path, guard=RunIsolationGuard())
    orch.run(agent, RunRequest(task_id="t1", seed=_success_seed()))
    with pytest.raises(IsolationViolation, match="could not be reset"):
        orch.run(agent, RunRequest(task_id="t1", seed=1))


def test_task_caches_are_cleared(tmp_path):
    caches = TaskCacheRegistry()
    tool_cache = caches.register("tool_results", {})
    orch = _orch(tmp_path, guard=RunIsolationGuard(caches))
    tool_cache["calculator:2+3"] = 5
    record = orch.run(DeterministicMockAgent(SCRIPT), RunRequest(task_id="t1", seed=3))
    assert tool_cache == {}
    assert [f.kind for f in record.isolation_findings] == ["task_cache"]


def _ctx(**kw):
    ref = ADAPTER.load_task("t1")
    return AgentRunContext(
        run_id="r", seed=1, task=PublicTaskContext(ref=ref, instruction="x", **kw)
    )


def test_prior_answers_and_trajectories_in_context_are_refused():
    guard = RunIsolationGuard()
    agent = DeterministicMockAgent(SCRIPT)
    guard.after_run("t1", "run_abc123", {"value": 5})
    with pytest.raises(IsolationViolation, match="prior_answer"):
        guard.before_run(agent, _ctx(inputs={"hint": {"value": 5}}))
    with pytest.raises(IsolationViolation, match="trajectory_leak"):
        guard.before_run(agent, _ctx(metadata={"prior_trajectory": [1, 2]}))
    with pytest.raises(IsolationViolation, match="prior_run_id"):
        guard.before_run(agent, _ctx(metadata={"note": "see run_abc123"}))
    assert guard.before_run(agent, _ctx(inputs={"a": 2, "b": 3})) == []


def test_other_tasks_answers_are_not_flagged():
    guard = RunIsolationGuard()
    guard.after_run("t2", "run_x", {"value": 5})
    assert guard.before_run(DeterministicMockAgent(SCRIPT), _ctx(inputs={"v": {"value": 5}})) == []
