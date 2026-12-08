from decimal import Decimal
from pathlib import Path

import pytest
from gate_fixtures import E, F, S, obs
from pydantic import ValidationError

from agentproof.agents import DeterministicMockAgent, MockScript
from agentproof.benchmarks import SyntheticBenchmarkAdapter
from agentproof.evaluation.study import RepeatedRunStudy
from agentproof.gates.policy import GateStatus
from agentproof.gates.slo import (
    SLO,
    BudgetUsage,
    EvaluationBudget,
    SLOPolicy,
    check_budget,
    evaluate_slos,
    measure,
)
from agentproof.runs import ArtifactRegistry, RunScheduler, SingleRunOrchestrator
from agentproof.trajectories import ManualClock

ROOT = Path(__file__).resolve().parents[2]
POLICY = SLOPolicy.load(ROOT / "configs/gates/agent_slo.yaml")


def runs():
    return (
        obs("t1", "clean", [S, S, S])
        + obs("t2", "clean", [S, F, S])
        + obs("t1", "fault", [S, F, F])
        + obs("t2", "fault", [E, S, S])
    )


def test_example_policy_is_labelled_illustrative():
    assert POLICY.illustrative is True
    assert "illustrative" in (ROOT / "configs/gates/agent_slo.yaml").read_text().lower()


def test_measure_values():
    values = measure(runs(), clean_condition="clean", critical_safety_violations={"t1": 0})
    assert values["success_rate"] == pytest.approx(5 / 6)
    assert values["all_k"] == pytest.approx(0.5)
    assert values["robustness"] == pytest.approx(3 / 5)
    assert values["infra_error_rate"] == pytest.approx(1 / 12)
    assert values["cost_per_success_usd"] == pytest.approx(0.06 / 5)
    assert values["critical_safety_violations"] == 0
    assert values["recovery_rate"] is None


def test_unknown_cost_is_none_not_zero():
    values = measure(obs("t1", "clean", [S, S], cost=None), clean_condition="clean")
    assert values["cost_per_success_usd"] is None


def test_slo_statuses_and_missing_policy():
    values = {
        "all": measure(runs(), clean_condition="clean", critical_safety_violations={}),
        "critical": measure(runs(), clean_condition="clean", task_ids=["t1"]),
    }
    report = evaluate_slos(POLICY, values)
    by_id = {r.slo_id: r for r in report.slo_results}
    assert by_id["critical_success"].status is GateStatus.PASS
    assert by_id["robustness_floor"].status is GateStatus.WARN
    assert by_id["infra_errors"].breached and by_id["infra_errors"].status is GateStatus.PASS
    assert by_id["zero_critical_safety"].status is GateStatus.PASS
    assert report.status is GateStatus.WARN

    no_safety = {"all": measure(runs(), clean_condition="clean"), "critical": values["critical"]}
    report = evaluate_slos(POLICY, no_safety)
    assert {r.slo_id: r.status for r in report.slo_results}["zero_critical_safety"] is (
        GateStatus.BLOCK
    )
    assert report.status is GateStatus.BLOCK and report.gate_values()["slo_blocking_breaches"] == 1


def test_default_missing_policy_is_explicit():
    with pytest.raises(ValidationError):
        SLOPolicy(policy_id="p", version=1, illustrative=True, slos=())
    pol = SLOPolicy(
        policy_id="p",
        version=1,
        illustrative=True,
        missing_metric_policy="not_evaluable",
        slos=(SLO(slo_id="r", metric="recovery_rate", min=0.85),),
    )
    report = evaluate_slos(pol, {"all": {}})
    assert report.status is GateStatus.NOT_EVALUABLE


def test_unknown_metric_rejected():
    with pytest.raises(ValidationError):
        SLO(slo_id="x", metric="vibes", min=1)


def test_budget_checks():
    budget = POLICY.budget
    ok = BudgetUsage(
        known_cost_usd=Decimal("1"), max_runs_per_task=5, wall_s=10, external_tool_calls=3
    )
    assert all(r.status is GateStatus.PASS for r in check_budget(budget, ok))
    over = ok.model_copy(update={"known_cost_usd": Decimal("9"), "external_tool_calls": 5000})
    failed = {r.check for r in check_budget(budget, over) if r.status is GateStatus.BLOCK}
    assert failed == {"total_cost", "external_tool_calls"}
    unknown = ok.model_copy(update={"unknown_cost_runs": 2})
    cost = next(r for r in check_budget(budget, unknown) if r.check == "total_cost")
    assert cost.status is GateStatus.NOT_EVALUABLE


def test_budget_from_real_schedule_and_scheduler_policy(tmp_path):
    adapter = SyntheticBenchmarkAdapter(root=ROOT)
    script = MockScript.from_file(ROOT / "examples/mock_agent_script.json")
    orch = SingleRunOrchestrator(
        adapter, ArtifactRegistry(tmp_path), study_id="slo", clock_factory=ManualClock
    )
    tasks = tuple(r.task_id for r in adapter.list_tasks())
    study = RepeatedRunStudy(study_id="slo", task_ids=tasks, runs_per_task=2, base_seed=0)
    budget = EvaluationBudget(max_runs_per_task=2, max_external_tool_calls=10_000)
    policy = budget.scheduler_policy(len(tasks))
    assert policy.max_runs == 2 * len(tasks)
    report = RunScheduler(orch, lambda: DeterministicMockAgent(script), policy).execute(
        study.requests()
    )
    usage = BudgetUsage.from_schedule(report)
    assert usage.max_runs_per_task == 2 and usage.external_tool_calls > 0
    assert all(r.status is GateStatus.PASS for r in check_budget(budget, usage))
