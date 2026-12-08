from pathlib import Path

import pytest

from agentproof.benchmarks.gaia import GaiaAdapter
from agentproof.config.loader import load_config, load_research_study
from agentproof.config.models import PerturbationConfig, TaskSliceSpec
from agentproof.evaluation.study_builder import (
    StudyPlanError,
    build_study_plan,
    perturbation_arms,
    select_task_slice,
)

ROOT = Path(__file__).resolve().parents[2]
STUDY = load_research_study("configs/research/gaia_multirun_v1.yaml", root=ROOT)
ADAPTER = GaiaAdapter(STUDY.benchmark.config, root=ROOT)


def test_plan_is_prespecified_and_frozen():
    plan = build_study_plan(STUDY, ADAPTER)
    assert plan.task_ids == ("gaia_fx_001", "gaia_fx_002", "gaia_fx_003", "gaia_fx_004")
    assert plan.repeated.runs_per_task == 5 and plan.repeated.base_seed == 2026
    assert plan.perturbation_families == (
        "prompt_paraphrase",
        "add_irrelevant_context",
        "harmless_format_change",
    )
    assert plan.calibration.channel == "self_reported" and plan.calibration.target_risks == [
        0.1,
        0.2,
    ]
    assert set(plan.config_fingerprints) == {
        "study",
        "benchmark",
        "agent",
        "reliability",
        "perturbation",
    }
    assert plan.plan_hash() == build_study_plan(STUDY, ADAPTER).plan_hash()
    assert len(plan.repeated.requests()) == 20


def test_slice_uses_metadata_and_seed_only():
    one_per_level = TaskSliceSpec(
        metadata_field="level", allowed_values=[1, 2], max_tasks_per_value=1, selection_seed=3
    )
    picked = select_task_slice(ADAPTER, one_per_level)
    assert len(picked) == 2 and "gaia_fx_004" not in picked
    assert picked == select_task_slice(ADAPTER, one_per_level)


def test_invalid_perturbation_policy_is_rejected():
    structural = PerturbationConfig(version=1, structural=["optional_metadata_insertion"])
    with pytest.raises(StudyPlanError, match="does not support"):
        perturbation_arms(structural, ADAPTER)
    tool_order = PerturbationConfig(version=1, structural=["tool_response_field_order"])
    with pytest.raises(StudyPlanError, match="no context-level generator"):
        perturbation_arms(tool_order, ADAPTER)
    assert load_config("configs/perturbations/gaia_perturbations_v1.yaml", root=ROOT)


def test_robustness_arm_variants_are_validated():
    plan = build_study_plan(STUDY, ADAPTER)
    rob = plan.robustness_study(ADAPTER).build(ADAPTER.task_context, ADAPTER._hidden_state)
    assert rob.task_ids  # at least some tasks admit every arm
    assert all(r.admitted for r in rob.reports)
    assert set(rob.task_ids) | {e.task_id for e in rob.excluded} == set(plan.task_ids)
