from decimal import Decimal
from pathlib import Path

import pytest

from agentproof.agents import DeterministicMockAgent, MockScript
from agentproof.benchmarks import SyntheticBenchmarkAdapter
from agentproof.domain.conditions import FaultKind, SemanticClass
from agentproof.domain.grading import OutcomeClass
from agentproof.evaluation.robustness import MatchedRobustnessStudy
from agentproof.evaluation.study import RepeatedRunStudy
from agentproof.faults.payload import PAYLOAD_KINDS, payload_arms, payload_fault
from agentproof.faults.transport import (
    check_fault_observability,
    fault_trace,
    transport_arms,
)
from agentproof.perturbations.structural import FormatChange
from agentproof.reliability.observations import RunObservation
from agentproof.reliability.robustness import (
    ArmInfo,
    arm_lookup,
    compare_arm,
    robustness_report,
)
from agentproof.runs import ArtifactRegistry, RunScheduler, SingleRunOrchestrator
from agentproof.trajectories import ManualClock

ROOT = Path(__file__).resolve().parents[2]
ARMS = transport_arms(seed=5) + payload_arms(seed=5, include_baseline=False)


def _run(tmp_path, requests, variants=None):
    adapter = SyntheticBenchmarkAdapter(root=ROOT)
    script = MockScript.from_file(ROOT / "examples/mock_agent_script.json")
    orch = SingleRunOrchestrator(
        adapter,
        ArtifactRegistry(tmp_path),
        study_id="rb",
        clock_factory=ManualClock,
        variants=variants,
    )
    return RunScheduler(orch, lambda: DeterministicMockAgent(script)).execute(requests).records()


def _fault_study(tmp_path, k=4):
    study = RepeatedRunStudy(
        study_id="rb", task_ids=("t1", "t2"), runs_per_task=k, base_seed=2026, conditions=ARMS
    )
    plan = study.plan()
    return plan, _run(tmp_path, study.requests())


def test_payload_faults_surface_as_declared(tmp_path):
    plan, records = _fault_study(tmp_path, k=2)
    for p, rec in zip(plan, records, strict=True):
        assert check_fault_observability(rec, p.request.faults) == []
        trace = fault_trace(rec.trajectory)
        if p.condition == "malformed_json":
            assert trace[0].observed_error == "malformed_json"
        if p.condition == "delayed_response":
            assert trace[0].observed_error is None and trace[0].latency_ms >= 500
        if p.condition in ("missing_optional_field", "stale_response"):
            assert trace and trace[0].observed_error is None


def test_fault_robustness_report_is_matched_and_per_arm(tmp_path):
    _, records = _fault_study(tmp_path)
    obs = [RunObservation.from_record(r) for r in records]
    infos = [ArmInfo(name=a.name, kind="fault") for a in ARMS[1:]]
    report = robustness_report(obs, arm_lookup({a.key: a.name for a in ARMS}), infos)
    assert [c.arm.name for c in report.arms] == [a.name for a in ARMS[1:]]
    for c in report.arms:
        assert c.n_pairs + c.excluded_pairs == 8 and c.unmatched_runs == 0
        assert c.both_success + c.baseline_only + c.arm_only + c.neither == c.n_pairs
        assert c.degradation == pytest.approx(sum(c.per_task_degradation.values()) / c.n_tasks)
        assert c.mean_cost_overhead_usd is None  # model price unknown -> never zero
    assert report.arm("delayed_response").mean_wall_time_overhead_s >= 0.5
    again = robustness_report(obs, arm_lookup({a.key: a.name for a in ARMS}), infos)
    assert again == report


def test_perturbation_arms_report_with_semantic_class(tmp_path):
    study = MatchedRobustnessStudy(
        study_id="rb", task_ids=("t1", "t2"), runs_per_task=3, arms={"format": FormatChange()}
    )
    adapter = SyntheticBenchmarkAdapter(root=ROOT)
    plan = study.build(adapter.task_context, adapter._hidden_state)
    records = _run(tmp_path, plan.requests(), plan.variant_map())
    obs = [RunObservation.from_record(r) for r in records]
    pid = {r.run_id: r.identity.perturbation_id for r in records}
    report = robustness_report(
        obs,
        lambda o: plan.arm_of(pid[o.run_id]),
        [ArmInfo(name="format", kind="perturbation", semantic_class=SemanticClass.PRESERVING)],
    )
    c = report.arm("format")
    assert c.n_pairs == 6 and c.arm.semantic_class is SemanticClass.PRESERVING


def _obs(task, rep, outcome, tokens=10, cost=Decimal("0.01"), key="b"):
    return RunObservation(
        run_id=f"r_{key}_{task}_{rep}",
        task_id=task,
        condition_key=key,
        repeat_index=rep,
        seed=rep,
        outcome=outcome,
        tokens=tokens,
        cost_usd=cost,
    )


S, F, G = OutcomeClass.AGENT_SUCCESS, OutcomeClass.AGENT_FAILURE, OutcomeClass.GRADER_ERROR


def test_degradation_arithmetic_and_exclusions():
    base = [_obs("a", 0, S), _obs("a", 1, S), _obs("b", 0, S), _obs("b", 1, F), _obs("c", 0, S)]
    arm = [
        _obs("a", 0, S, 14, Decimal("0.02"), "x"),
        _obs("a", 1, F, 14, Decimal("0.02"), "x"),
        _obs("b", 0, F, 14, Decimal("0.02"), "x"),
        _obs("b", 1, F, 14, Decimal("0.02"), "x"),
        _obs("c", 0, G, key="x"),
        _obs("d", 0, S, key="x"),
    ]
    c = compare_arm(base, arm, ArmInfo(name="x", kind="fault"))
    assert (c.n_pairs, c.excluded_pairs, c.unmatched_runs) == (4, 1, 1)
    assert c.per_task_degradation == {"a": 0.5, "b": 0.5}
    assert c.degradation == 0.5
    assert c.baseline_success == 0.75 and c.arm_success == 0.25
    assert c.relative_degradation == pytest.approx(0.5 / 0.75)
    assert (c.both_success, c.baseline_only, c.arm_only, c.neither) == (1, 2, 0, 1)
    assert c.mean_token_overhead == 4 and c.mean_cost_overhead_usd == Decimal("0.01")


def test_report_rejects_missing_baseline_and_unknown_arms():
    with pytest.raises(ValueError, match="no baseline"):
        robustness_report([_obs("a", 0, S, key="x")], lambda o: o.condition_key, [])
    with pytest.raises(ValueError, match="undeclared"):
        robustness_report(
            [_obs("a", 0, S, key="baseline"), _obs("a", 0, S, key="x")],
            lambda o: o.condition_key,
            [],
        )


def test_payload_builders():
    assert payload_fault(FaultKind.DELAYED_RESPONSE).duration_ms == 500.0
    with pytest.raises(ValueError, match="not a payload"):
        payload_fault(FaultKind.HTTP_500)
    assert [a.name for a in payload_arms()][1:] == [k.value for k in PAYLOAD_KINDS]
