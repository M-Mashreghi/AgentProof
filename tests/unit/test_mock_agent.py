from pathlib import Path
from typing import Any

import pytest

from agentproof.agents import (
    AgentRunContext,
    AgentStatus,
    DeterministicMockAgent,
    MockScript,
    ToolResult,
    run_agent,
)
from agentproof.benchmarks import RunSubmission, SyntheticBenchmarkAdapter
from agentproof.domain import EventType, OutcomeClass, SeedPlan, find_gold_keys
from agentproof.trajectories import ManualClock, TrajectoryRecorder

ROOT = Path(__file__).resolve().parents[2]
SCRIPT = MockScript.from_file(ROOT / "examples/mock_agent_script.json")
ADAPTER = SyntheticBenchmarkAdapter(root=ROOT)


def _invoker(env, fail_times=0):
    state = {"failures": 0}

    def call(name: str, args: dict[str, Any]) -> ToolResult:
        if state["failures"] < fail_times:
            state["failures"] += 1
            return ToolResult(tool_name=name, ok=False, error_type="http_500")
        try:
            return ToolResult(tool_name=name, ok=True, output=env.call_tool(name, args))
        except ValueError as exc:
            return ToolResult(
                tool_name=name, ok=False, error_type="invalid_args", error_message=str(exc)
            )

    return call


def _run(task_id, seed, fail_times=0, script=SCRIPT, agent=None):
    agent = agent or DeterministicMockAgent(script)
    ctx = AgentRunContext(
        run_id="r",
        seed=seed,
        task=ADAPTER.task_context(task_id),
        tools=ADAPTER.reset_environment(task_id, seed).tool_specs(),
    )
    env = ADAPTER.reset_environment(task_id, seed)
    rec = TrajectoryRecorder("r", task_id, "1", ManualClock())
    result = run_agent(agent, ctx, _invoker(env, fail_times), rec)
    return agent, ctx, result, rec.finish(result.final_output, result.confidence)


def _grade(task_id, result):
    ref = ADAPTER.load_task(task_id)
    return ADAPTER.grade(RunSubmission(run_id="r", task=ref, final_output=result.final_output))


def test_script_contains_no_gold():
    assert find_gold_keys(SCRIPT.model_dump()) == []


def test_same_seed_same_behaviour():
    a, b = _run("t1", 11), _run("t1", 11)
    assert a[2] == b[2] and a[3] == b[3]


def test_seeded_branches_give_scripted_success_and_failure():
    seeds = SeedPlan(base_seed=0, task_key="t1").seeds(40)
    outcomes = []
    for seed in seeds:
        agent, ctx, result, _ = _run("t1", seed)
        branch, _ = agent.choose_branch(ctx)
        grade = _grade("t1", result)
        assert grade.is_success == (branch == "success")
        outcomes.append(grade.is_success)
    assert any(outcomes) and not all(outcomes)  # both behaviours occur


def test_success_uses_tool_output_and_confidence():
    seed = next(
        s for s in range(100) if _run("t2", s)[0].choose_branch(_run("t2", s)[1])[0] == "success"
    )
    _, _, result, traj = _run("t2", seed)
    assert result.final_output == {"city": "Lausanne"}
    assert result.confidence.value == 0.8
    assert traj.count(EventType.MODEL_CALL) == 2
    assert traj.count(EventType.CONFIDENCE) == 1


def test_tool_error_retry_then_recover():
    _, _, result, traj = _run("t1", 1, fail_times=1)
    assert result.status is AgentStatus.COMPLETED
    assert traj.count(EventType.RETRY) == 1


def test_tool_error_exhausts_retries_and_gives_up():
    _, _, result, traj = _run("t1", 1, fail_times=5)
    assert result.status is AgentStatus.GAVE_UP and result.final_output is None
    assert result.confidence.value == pytest.approx(0.2)
    assert _grade("t1", result).outcome is OutcomeClass.AGENT_FAILURE


def test_unknown_task_uses_default_branch_and_abstention():
    script = SCRIPT.model_copy(update={"tasks": {}})
    _, _, result, _ = _run("t1", 1, script=script)
    assert result.status is AgentStatus.GAVE_UP
    abstain = SCRIPT.model_copy(
        update={"default": SCRIPT.default.model_copy(update={"status": AgentStatus.ABSTAINED})}
    )
    _, _, result, traj = _run("t1", 1, script=abstain.model_copy(update={"tasks": {}}))
    assert result.status is AgentStatus.ABSTAINED


def test_no_state_between_runs():
    agent = DeterministicMockAgent(SCRIPT)
    before = dict(vars(agent))
    first = _run("t1", 3, agent=agent)
    assert vars(agent) == before
    assert _run("t1", 3, agent=agent)[2] == first[2]
