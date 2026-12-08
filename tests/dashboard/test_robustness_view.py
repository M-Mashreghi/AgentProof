from pathlib import Path

import pytest

from agentproof.agents import DeterministicMockAgent, MockScript
from agentproof.benchmarks import SyntheticBenchmarkAdapter
from agentproof.dashboard.store import EvaluationStore
from agentproof.dashboard.views.robustness import assign_arms, robustness_view
from agentproof.evaluation.robustness import MatchedRobustnessStudy
from agentproof.perturbations.distractors import DistractorContext
from agentproof.perturbations.structural import FormatChange
from agentproof.runs import ArtifactRegistry, RunScheduler, SingleRunOrchestrator
from agentproof.trajectories import ManualClock

ROOT = Path(__file__).resolve().parents[2]


@pytest.fixture(scope="module")
def perturbed_root(tmp_path_factory):
    adapter = SyntheticBenchmarkAdapter(root=ROOT)
    study = MatchedRobustnessStudy(
        study_id="rob_dash",
        task_ids=tuple(r.task_id for r in adapter.list_tasks()),
        runs_per_task=2,
        arms={"format": FormatChange(), "distractor": DistractorContext()},
        base_seed=3,
    )
    plan = study.build(
        adapter.task_context,
        adapter._hidden_state,
        grader=adapter.grader,
        reference_output_for=lambda ref: adapter._hidden_state(ref).expected,
        metadata=adapter.benchmark_metadata(),
    )
    root = tmp_path_factory.mktemp("rob")
    orch = SingleRunOrchestrator(
        adapter,
        ArtifactRegistry(root),
        study_id="rob_dash",
        clock_factory=ManualClock,
        variants=plan.variant_map(),
    )
    script = MockScript.from_file(ROOT / "examples/mock_agent_script.json")
    RunScheduler(orch, lambda: DeterministicMockAgent(script)).execute(plan.requests())
    return root


def test_perturbation_arms_have_provenance_and_heatmap(perturbed_root):
    store = EvaluationStore(perturbed_root)
    (ev,) = store.evaluations()
    arm_of, provenance = assign_arms(store, ev.key)
    names = {p.arm for p in provenance}
    assert "baseline" in names and len(names) == 3
    pert = [p for p in provenance if p.kind == "perturbation"]
    assert all(p.generators and p.families and p.semantic_class for p in pert)
    view = robustness_view(store.observations(ev.key), arm_of, provenance)
    assert {r["arm"] for r in view.arms} == names - {"baseline"}
    assert all(r["pairs"] > 0 for r in view.arms)
    assert view.heatmap and set(view.heatmap[0]) >= {"task_id"}
    assert "matched" in view.formula or "pair" in view.formula
    assert not any("pooled" in str(r) for r in view.arms)


def test_fault_arms_from_stored_requests(artifact_root):
    store = EvaluationStore(artifact_root)
    (ev,) = store.evaluations()
    arm_of, provenance = assign_arms(store, ev.key)
    fault = next(p for p in provenance if p.kind == "fault")
    assert fault.arm == "fault:http_500->calculator" and "seed=" in fault.faults[0]
    view = robustness_view(store.observations(ev.key), arm_of, provenance)
    (row,) = view.arms
    assert row["kind"] == "fault" and row["semantic_class"] is None


def test_missing_baseline_is_rejected(artifact_root):
    store = EvaluationStore(artifact_root)
    (ev,) = store.evaluations()
    obs = store.observations(ev.key)
    with pytest.raises(ValueError, match="baseline"):
        robustness_view(obs, {o.run_id: "x" for o in obs}, [])
