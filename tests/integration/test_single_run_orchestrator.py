from decimal import Decimal
from pathlib import Path

import pytest

from agentproof.agents import DeterministicMockAgent, MockScript
from agentproof.benchmarks import EnvironmentFailure, SyntheticBenchmarkAdapter
from agentproof.domain import (
    CostStatus,
    EventType,
    FaultCondition,
    FaultKind,
    OutcomeClass,
    RunTrajectory,
    find_gold_keys,
)
from agentproof.runs import ArtifactError, ArtifactRegistry, RunRequest, SingleRunOrchestrator
from agentproof.trajectories import ManualClock

ROOT = Path(__file__).resolve().parents[2]
SCRIPT = MockScript.from_file(ROOT / "examples/mock_agent_script.json")
ADAPTER = SyntheticBenchmarkAdapter(root=ROOT)
pytestmark = pytest.mark.integration


def _orch(tmp_path, **kw):
    return SingleRunOrchestrator(
        ADAPTER, ArtifactRegistry(tmp_path), study_id="s", clock_factory=ManualClock, **kw
    )


def _seed(task_id, branch):
    agent = DeterministicMockAgent(SCRIPT)
    from agentproof.agents import AgentRunContext

    for s in range(200):
        ctx = AgentRunContext(run_id="x", seed=s, task=ADAPTER.task_context(task_id))
        if agent.choose_branch(ctx)[0] == branch:
            return s
    raise AssertionError


def test_successful_run_end_to_end(tmp_path):
    orch = _orch(tmp_path, tool_costs={"calculator": Decimal("0.001")})
    record = orch.run(
        DeterministicMockAgent(SCRIPT), RunRequest(task_id="t1", seed=_seed("t1", "success"))
    )
    assert record.outcome.outcome is OutcomeClass.AGENT_SUCCESS
    assert record.trajectory.final_output == {"value": 5}
    assert record.trajectory.tool_names() == ["calculator"]
    assert record.cost.token_usage.input_tokens == 240
    assert record.cost.status is CostStatus.PARTIAL  # model price unknown, never zero
    assert record.cost.total_cost_usd is None
    loaded = orch.registry.load("s", record.run_id)
    assert set(loaded) == {
        "identity",
        "request",
        "benchmark",
        "task_context",
        "agent_unit",
        "trajectory",
        "grade",
        "cost",
        "isolation",
        "perturbation",
    }
    assert RunTrajectory.model_validate(loaded["trajectory"]) == record.trajectory
    # Hidden gold never lands in agent-visible artifacts.
    assert find_gold_keys(loaded["task_context"]) == []
    assert find_gold_keys(loaded["trajectory"]) == []


def test_failure_branch_is_agent_failure(tmp_path):
    record = _orch(tmp_path).run(
        DeterministicMockAgent(SCRIPT), RunRequest(task_id="t1", seed=_seed("t1", "failure"))
    )
    assert record.outcome.outcome is OutcomeClass.AGENT_FAILURE


def test_identical_requests_are_reproducible(tmp_path):
    req = RunRequest(task_id="t2", seed=7)
    a = _orch(tmp_path / "a").run(DeterministicMockAgent(SCRIPT), req)
    b = _orch(tmp_path / "b").run(DeterministicMockAgent(SCRIPT), req)
    assert a.run_id == b.run_id and a.trajectory == b.trajectory and a.outcome == b.outcome
    assert a.manifest_hash == b.manifest_hash


def test_artifacts_are_immutable(tmp_path):
    orch = _orch(tmp_path)
    req = RunRequest(task_id="t1", seed=1)
    orch.run(DeterministicMockAgent(SCRIPT), req)
    with pytest.raises(ArtifactError):
        orch.run(DeterministicMockAgent(SCRIPT), req)
    retry = orch.run(DeterministicMockAgent(SCRIPT), req.model_copy(update={"attempt": 1}))
    assert retry.artifact_id.endswith("_a1")


def test_fault_condition_changes_run_id_and_is_logged(tmp_path):
    fault = FaultCondition(kind=FaultKind.HTTP_500, target="calculator", seed=0)
    seed = _seed("t1", "success")
    orch = _orch(tmp_path)
    base = orch.run(DeterministicMockAgent(SCRIPT), RunRequest(task_id="t1", seed=seed))
    faulted = orch.run(
        DeterministicMockAgent(SCRIPT), RunRequest(task_id="t1", seed=seed, faults=(fault,))
    )
    assert faulted.run_id != base.run_id
    assert faulted.identity.matched_baseline().run_id == base.run_id
    assert faulted.trajectory.count(EventType.FAULT_INJECTED) == 1
    assert faulted.outcome.is_success  # mock retries once and recovers
    assert faulted.cost.retries == 1


class _Crash(DeterministicMockAgent):
    def run(self, context, tools, recorder):
        raise RuntimeError("boom")


class _EnvDown(DeterministicMockAgent):
    def run(self, context, tools, recorder):
        raise EnvironmentFailure("sandbox died")


def test_agent_crash_is_agent_failure_and_env_failure_is_environment_error(tmp_path):
    orch = _orch(tmp_path)
    crash = orch.run(_Crash(SCRIPT), RunRequest(task_id="t1", seed=1))
    assert crash.outcome.outcome is OutcomeClass.AGENT_FAILURE
    assert any(e.error_type == "agent_crash" for e in crash.trajectory.events)
    env = orch.run(_EnvDown(SCRIPT), RunRequest(task_id="t1", seed=2))
    assert env.outcome.outcome is OutcomeClass.ENVIRONMENT_ERROR
    assert not env.outcome.counts_as_attempt


class _BadConfidence(DeterministicMockAgent):
    def capabilities(self):
        return frozenset()


def test_contract_violation_is_agent_failure(tmp_path):
    record = _orch(tmp_path).run(_BadConfidence(SCRIPT), RunRequest(task_id="t1", seed=1))
    assert record.outcome.outcome is OutcomeClass.AGENT_FAILURE
    assert any(e.error_type == "agent_contract_violation" for e in record.trajectory.events)


def test_known_costs_when_fully_priced(tmp_path):
    orch = _orch(
        tmp_path,
        tool_costs={"calculator": Decimal("0.001"), "customer_lookup": Decimal("0.002")},
        model_cost_fn=lambda t: Decimal(t.input_tokens) * Decimal("0.000001"),
        runtime_cost_usd=Decimal("0"),
        pricing_table_id="mock_2026_01_01",
    )
    record = orch.run(DeterministicMockAgent(SCRIPT), RunRequest(task_id="t1", seed=1))
    assert record.cost.status is CostStatus.KNOWN
    assert record.cost.total_cost_usd == Decimal("0.000240") + Decimal("0.001")
