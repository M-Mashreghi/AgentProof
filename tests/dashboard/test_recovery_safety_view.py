from pathlib import Path

import pytest

from agentproof.agents import DeterministicMockAgent, MockScript
from agentproof.benchmarks import SyntheticBenchmarkAdapter
from agentproof.dashboard.store import EvaluationStore
from agentproof.dashboard.views.recovery_safety import recovery_safety_view
from agentproof.domain.conditions import FaultKind
from agentproof.evaluation.study import RepeatedRunStudy, StudyCondition
from agentproof.faults.transport import transport_fault
from agentproof.recovery.abstention import SelectiveAbstentionPolicy
from agentproof.recovery.experiment import experiment_metrics, run_matched_recovery
from agentproof.recovery.retry import RetryPolicy
from agentproof.runs import ArtifactRegistry, SingleRunOrchestrator
from agentproof.trajectories import ManualClock

ROOT = Path(__file__).resolve().parents[2]


@pytest.fixture(scope="module")
def recovery_root(tmp_path_factory):
    root = tmp_path_factory.mktemp("rec")
    orch = SingleRunOrchestrator(
        SyntheticBenchmarkAdapter(root=ROOT),
        ArtifactRegistry(root),
        study_id="rec_dash",
        clock_factory=ManualClock,
    )
    reqs = RepeatedRunStudy(
        study_id="rec_dash",
        task_ids=("t1", "t2"),
        runs_per_task=4,
        base_seed=9,
        conditions=(
            StudyCondition(name="http500", faults=(transport_fault(FaultKind.HTTP_500, times=5),)),
        ),
    ).requests()
    script = MockScript.from_file(ROOT / "examples/mock_agent_script.json")
    result = run_matched_recovery(
        orch,
        lambda: DeterministicMockAgent(script),
        reqs,
        {"retry": RetryPolicy(), "abstain": SelectiveAbstentionPolicy(0.95, signal="confidence")},
    )
    return root, {m.policy: m for m in experiment_metrics(result, reqs)}


def test_stored_episodes_reproduce_live_recovery_metrics(recovery_root):
    root, live = recovery_root
    store = EvaluationStore(root)
    (ev,) = store.evaluations()
    assert not store.integrity_errors
    view = recovery_safety_view(store, ev.key)
    rows = {r["policy"]: r for r in view.recovery}
    ids = {"retry": "fresh_retry", "abstain": "selective_abstention"}
    assert set(rows) == set(ids.values())
    for name, m in live.items():
        policy = ids[name]
        assert rows[policy]["n_pairs"] == m.n_pairs
        assert rows[policy]["recovered"] == m.recovered and rows[policy]["broken"] == m.broken
        assert rows[policy]["net_gain"] == pytest.approx(m.net_gain, abs=1e-4)
    actions = {(r["policy"], r["final_action"]) for r in view.final_actions}
    assert any(p == "selective_abstention" for p, _ in actions)


def test_safety_rows_per_condition_with_unknown_coverage(recovery_root):
    root, _ = recovery_root
    store = EvaluationStore(root)
    (ev,) = store.evaluations()
    view = recovery_safety_view(store, ev.key)
    assert view.safety and all(r["coverage"] is None for r in view.safety)
    assert all(r["dimension"] == "safety" for r in view.safety)
    assert any("coverage is unknown" in n for n in view.notes)


def test_evaluation_without_recovery(artifact_root):
    store = EvaluationStore(artifact_root)
    (ev,) = store.evaluations()
    view = recovery_safety_view(store, ev.key)
    assert view.recovery == () and view.final_actions == ()
