from pathlib import Path

import pytest

from agentproof.agents import DeterministicMockAgent, MockScript
from agentproof.benchmarks import SyntheticBenchmarkAdapter
from agentproof.domain import HiddenGraderState
from agentproof.domain.conditions import PerturbationFamily, SemanticClass
from agentproof.domain.grading import OutcomeClass
from agentproof.domain.run_identity import BASELINE_CONDITION
from agentproof.evaluation.robustness import BASELINE_ARM, MatchedRobustnessStudy
from agentproof.perturbations import PerturbationError, PerturbationGenerator
from agentproof.perturbations.distractors import DistractorContext
from agentproof.perturbations.structural import FormatChange
from agentproof.runs import ArtifactRegistry, RunRequest, RunScheduler, SingleRunOrchestrator
from agentproof.trajectories import ManualClock

ROOT = Path(__file__).resolve().parents[2]
ADAPTER = SyntheticBenchmarkAdapter(root=ROOT)
TASKS = tuple(r.task_id for r in ADAPTER.list_tasks())


class OnlyT1(PerturbationGenerator):
    """Fails on every task except t1, to exercise matched exclusion."""

    generator_id = "only_t1"
    version = 1
    family = PerturbationFamily.HARMLESS_FORMAT_CHANGE

    def _perturb(self, context, seed):
        if context.ref.task_id != "t1":
            raise PerturbationError("unsupported task")
        return context.model_copy(update={"instruction": " " + context.instruction}), None


class AddFour(PerturbationGenerator):
    generator_id = "add_four"
    version = 1
    family = PerturbationFamily.SEMANTIC_CHANGE
    semantic_class = SemanticClass.CHANGING
    invariant = "second operand changes to 4; expected sum becomes 6"

    def _perturb(self, context, seed):
        if "Add 2 and 3" not in context.instruction:
            raise PerturbationError("not an addition task")
        text = context.instruction.replace("Add 2 and 3", "Add 2 and 4")
        gold = HiddenGraderState(ref=context.ref, expected={"value": 6})
        return context.model_copy(update={"instruction": text}), gold


def build(arms, k=3, **kw):
    study = MatchedRobustnessStudy(
        study_id="rob", task_ids=TASKS, runs_per_task=k, arms=arms, base_seed=7, **kw
    )
    return study.build(
        ADAPTER.task_context,
        ADAPTER._hidden_state,
        grader=ADAPTER.grader,
        reference_output_for=lambda ref: ADAPTER._hidden_state(ref).expected,
        metadata=ADAPTER.benchmark_metadata(),
    )


def test_arms_share_tasks_and_seeds():
    plan = build({"format": FormatChange(), "distractor": DistractorContext()})
    assert plan.task_ids == TASKS and not plan.excluded
    assert [a.name for a in plan.arms] == [BASELINE_ARM, "format", "distractor"]
    for task_id in TASKS:
        seeds = {
            arm: [
                p.request.seed
                for p in plan.planned
                if p.condition == arm and p.request.task_id == task_id
            ]
            for arm in ("baseline", "format", "distractor")
        }
        assert len(seeds["baseline"]) == 3
        assert seeds["baseline"] == seeds["format"] == seeds["distractor"]
    assert all(r.admitted for r in plan.reports)
    assert plan.grader_fingerprint == ADAPTER.grader.fingerprint()
    assert (
        plan.plan_hash()
        == build({"format": FormatChange(), "distractor": DistractorContext()}).plan_hash()
    )
    variant_ids = {v.perturbation_id for v in plan.variants}
    assert {plan.arm_of(i) for i in variant_ids} == {"format", "distractor"}
    assert plan.arm_of(BASELINE_CONDITION) == BASELINE_ARM


def test_failing_arm_excludes_task_from_every_arm():
    plan = build({"format": FormatChange(), "only_t1": OnlyT1()})
    assert plan.task_ids == ("t1",)
    excluded = {e.task_id for e in plan.excluded}
    assert excluded == set(TASKS) - {"t1"}
    assert {p.request.task_id for p in plan.planned} == {"t1"}


def test_perturbation_seed_changes_variants_not_run_seeds():
    a = build({"distractor": DistractorContext()}, perturbation_seed=0)
    b = build({"distractor": DistractorContext()}, perturbation_seed=1)
    assert [p.request.seed for p in a.planned] == [p.request.seed for p in b.planned]
    assert a.variants != b.variants


def _execute(plan, tmp_path):
    script = MockScript.from_file(ROOT / "examples/mock_agent_script.json")
    orch = SingleRunOrchestrator(
        ADAPTER,
        ArtifactRegistry(tmp_path),
        study_id="rob",
        clock_factory=ManualClock,
        variants=plan.variant_map(),
    )
    report = RunScheduler(orch, lambda: DeterministicMockAgent(script)).execute(plan.requests())
    return orch, report.records()


def test_variant_context_is_served_and_recorded(tmp_path):
    plan = build({"distractor": DistractorContext()}, k=2)
    orch, records = _execute(plan, tmp_path)
    assert len(records) == len(plan.planned)
    for rec in records:
        loaded = orch.registry.load("rob", rec.run_id)
        pid = rec.identity.perturbation_id
        if pid == BASELINE_CONDITION:
            assert loaded["perturbation"] == {"perturbation_id": BASELINE_CONDITION}
        else:
            variant = plan.variant_map()[pid]
            assert loaded["task_context"]["instruction"] == variant.variant.instruction
            assert loaded["perturbation"]["generator"] == "distractor_context"


def test_semantic_arm_is_graded_against_variant_gold(tmp_path):
    plan = build({"add_four": AddFour()}, k=2)
    assert plan.task_ids == ("t1",)
    assert plan.arms[1].semantic_class is SemanticClass.CHANGING
    _, records = _execute(plan, tmp_path)
    variant_runs = [r for r in records if r.identity.perturbation_id != BASELINE_CONDITION]
    # The mock agent ignores the changed operand, so the new gold correctly fails it.
    assert variant_runs and all(
        r.outcome.outcome is OutcomeClass.AGENT_FAILURE for r in variant_runs
    )


def test_unknown_or_foreign_variant_is_rejected(tmp_path):
    plan = build({"format": FormatChange()}, k=1)
    orch, _ = _execute(
        build({"format": FormatChange()}, k=1).model_copy(update={"planned": ()}), tmp_path
    )
    agent = DeterministicMockAgent(MockScript.from_file(ROOT / "examples/mock_agent_script.json"))
    with pytest.raises(ValueError, match="unknown perturbation"):
        orch.run(agent, RunRequest(task_id="t1", seed=1, perturbation_id="pert_missing"))
    t2_variant = next(v for v in plan.variants if v.base.ref.task_id == "t2")
    with pytest.raises(ValueError, match="another task"):
        orch.run(
            agent, RunRequest(task_id="t1", seed=1, perturbation_id=t2_variant.perturbation_id)
        )


def test_baseline_arm_name_is_reserved():
    with pytest.raises(ValueError, match="reserved"):
        MatchedRobustnessStudy(
            study_id="x", task_ids=TASKS, runs_per_task=1, arms={"baseline": FormatChange()}
        )
