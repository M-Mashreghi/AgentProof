import pytest
from pydantic import ValidationError

from agentproof.domain import RunIdentity, SeedPlan, TaskRef, derive_seed

REF = TaskRef(benchmark_id="synthetic", benchmark_version=1, task_id="t1", task_version=1)


def _identity(**overrides):
    base = dict(task=REF, environment_hash="a" * 64, agent_unit_hash="b" * 64, seed=7)
    base.update(overrides)
    return RunIdentity(**base)


def test_run_id_is_deterministic():
    assert _identity().run_id == _identity().run_id
    assert _identity().run_id.startswith("run_")


@pytest.mark.parametrize(
    "overrides",
    [
        {"task": REF.model_copy(update={"task_version": 2})},
        {"environment_hash": "c" * 64},
        {"agent_unit_hash": "c" * 64},
        {"seed": 8},
        {"repeat_index": 1},
        {"perturbation_id": "paraphrase_v1_s1"},
        {"fault_id": "timeout_once"},
        {"recovery_id": "retry_once"},
    ],
)
def test_every_identity_field_changes_run_id(overrides):
    assert _identity().run_id != _identity(**overrides).run_id


def test_hashes_must_be_sha256_hex():
    with pytest.raises(ValidationError):
        _identity(environment_hash="not-a-hash")


def test_matched_baseline_strips_conditions_only():
    cond = _identity(perturbation_id="p1", fault_id="f1", recovery_id="retry_once")
    base = cond.matched_baseline()
    assert base.is_baseline and not cond.is_baseline
    assert base.run_id == _identity().run_id


def test_derive_seed_is_stable_and_labelled():
    assert derive_seed(42, "t1", 0) == derive_seed(42, "t1", 0)
    assert derive_seed(42, "t1", 0) != derive_seed(42, "t1", 1)
    assert derive_seed(42, "t1", 0) != derive_seed(43, "t1", 0)
    assert 0 <= derive_seed(42, "x") < 2**63
    with pytest.raises(ValueError):
        derive_seed(-1)


def test_seed_plan_repeats_are_distinct_and_prefix_stable():
    plan = SeedPlan(base_seed=1, task_key=REF.key)
    five = plan.seeds(5)
    assert len(set(five)) == 5
    assert plan.seeds(3) == five[:3]  # adding repeats never changes earlier seeds
    other = SeedPlan(base_seed=1, task_key=REF.key, condition_key="fault")
    assert set(other.seeds(5)).isdisjoint(five)
