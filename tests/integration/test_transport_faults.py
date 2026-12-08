from pathlib import Path

import pytest

from agentproof.agents import DeterministicMockAgent, MockScript
from agentproof.benchmarks import SyntheticBenchmarkAdapter
from agentproof.domain.conditions import FaultKind
from agentproof.domain.grading import OutcomeClass
from agentproof.evaluation.study import RepeatedRunStudy
from agentproof.faults.transport import (
    FaultIntegrityError,
    GraderSnapshot,
    check_fault_observability,
    check_fault_reproducibility,
    fault_trace,
    transport_arms,
    transport_fault,
    verify_grader_integrity,
)
from agentproof.runs import ArtifactRegistry, RunScheduler, SingleRunOrchestrator
from agentproof.trajectories import ManualClock

ROOT = Path(__file__).resolve().parents[2]
ARMS = transport_arms(seed=3)


def _execute(tmp_path, arms=ARMS, k=3):
    adapter = SyntheticBenchmarkAdapter(root=ROOT)
    script = MockScript.from_file(ROOT / "examples/mock_agent_script.json")
    orch = SingleRunOrchestrator(
        adapter, ArtifactRegistry(tmp_path), study_id="faults", clock_factory=ManualClock
    )
    study = RepeatedRunStudy(
        study_id="faults",
        task_ids=tuple(r.task_id for r in adapter.list_tasks()),
        runs_per_task=k,
        base_seed=11,
        conditions=arms,
    )
    plan = study.plan()
    report = RunScheduler(orch, lambda: DeterministicMockAgent(script)).execute(study.requests())
    return adapter, plan, report.records()


def test_transport_faults_are_observable_and_typed(tmp_path):
    _, plan, records = _execute(tmp_path)
    faults_by_run = {}
    for p, rec in zip(plan, records, strict=True):
        assert p.request.task_id == rec.identity.task.task_id
        faults_by_run[rec.run_id] = (p.condition, p.request.faults)
    for rec in records:
        arm, faults = faults_by_run[rec.run_id]
        assert check_fault_observability(rec, faults) == []
        trace = fault_trace(rec.trajectory)
        if arm == "baseline":
            assert trace == ()
        else:
            assert [f.kind.value for f in trace] == [arm]
            assert trace[0].observed_error == arm
    timeouts = [r for r in records if faults_by_run[r.run_id][0] == "timeout"]
    assert all(fault_trace(r.trajectory)[0].latency_ms >= 1000 for r in timeouts)


def test_fault_runs_are_reproducible(tmp_path):
    _, _, first = _execute(tmp_path / "a")
    _, _, second = _execute(tmp_path / "b")
    assert check_fault_reproducibility(first, second) == []
    assert check_fault_reproducibility(first, second[:-1])  # missing run is reported


def test_faults_never_touch_grader_truth(tmp_path):
    adapter = SyntheticBenchmarkAdapter(root=ROOT)
    refs = adapter.list_tasks()
    before = GraderSnapshot.take(adapter.grader, refs, adapter._hidden_state)
    adapter, _, records = _execute(tmp_path)
    after = GraderSnapshot.take(adapter.grader, refs, adapter._hidden_state)
    verify_grader_integrity(before, after, records)
    assert before.digest() == after.digest()
    # Faults are agent-observed conditions, never grader/environment errors.
    assert {r.outcome.outcome for r in records} <= {
        OutcomeClass.AGENT_SUCCESS,
        OutcomeClass.AGENT_FAILURE,
    }


def test_grader_tampering_is_detected():
    adapter = SyntheticBenchmarkAdapter(root=ROOT)
    refs = adapter.list_tasks()
    before = GraderSnapshot.take(adapter.grader, refs, adapter._hidden_state)
    key = next(iter(before.gold_hashes))
    tampered = before.model_copy(update={"gold_hashes": {**before.gold_hashes, key: "0" * 64}})
    with pytest.raises(FaultIntegrityError, match="gold state changed"):
        verify_grader_integrity(before, tampered)
    other = before.model_copy(update={"grader_fingerprint": "x"})
    with pytest.raises(FaultIntegrityError, match="grader configuration"):
        verify_grader_integrity(before, other)


def test_unrequested_fault_is_flagged(tmp_path):
    _, plan, records = _execute(tmp_path, k=1)
    rec = next(r for p, r in zip(plan, records, strict=True) if p.condition == "http_500")
    assert any("unrequested" in p for p in check_fault_observability(rec, ()))


def test_builders_validate_kind_and_durations():
    assert transport_fault(FaultKind.TIMEOUT).duration_ms == 1000.0
    assert transport_fault(FaultKind.RATE_LIMIT, on_call=2).trigger.on_call == 2
    with pytest.raises(ValueError, match="not a transport fault"):
        transport_fault(FaultKind.MALFORMED_JSON)
    assert [a.name for a in ARMS] == ["baseline", "timeout", "http_500", "rate_limit"]
    assert len({a.key for a in ARMS}) == 4
