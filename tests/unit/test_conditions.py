import pytest
from pydantic import ValidationError

from agentproof.domain import (
    FaultCondition,
    FaultKind,
    PerturbationCondition,
    PerturbationFamily,
    RecoveryCondition,
    RecoveryPolicyKind,
    RunIdentity,
    SemanticClass,
    TaskRef,
)


def _pert(**kw):
    base = dict(
        base_task_id="t1",
        generator="paraphrase",
        generator_version=1,
        family=PerturbationFamily.PROMPT_PARAPHRASE,
        semantic_class=SemanticClass.PRESERVING,
        seed=3,
        changed_fields=("instruction",),
        invariant="expected output unchanged",
    )
    base.update(kw)
    return PerturbationCondition(**base)


def test_perturbation_id_is_deterministic_and_seed_sensitive():
    assert _pert().condition_id == _pert().condition_id
    assert _pert().condition_id != _pert(seed=4).condition_id
    assert _pert().condition_id.startswith("pert_")


def test_semantics_preserving_cannot_update_grader():
    with pytest.raises(ValidationError, match="original grader"):
        _pert(grader_update_id="g2")


def test_semantics_changing_requires_grader_update_and_family():
    with pytest.raises(ValidationError, match="grader_update_id"):
        _pert(family=PerturbationFamily.SEMANTIC_CHANGE, semantic_class=SemanticClass.CHANGING)
    with pytest.raises(ValidationError, match="inconsistent"):
        _pert(semantic_class=SemanticClass.CHANGING, grader_update_id="g2")
    ok = _pert(
        family=PerturbationFamily.SEMANTIC_CHANGE,
        semantic_class=SemanticClass.CHANGING,
        grader_update_id="g2",
    )
    assert ok.condition_id != _pert().condition_id


def test_perturbation_requires_changed_fields_and_invariant():
    with pytest.raises(ValidationError):
        _pert(changed_fields=())
    with pytest.raises(ValidationError):
        _pert(invariant="")


def test_fault_rules():
    f = FaultCondition(kind=FaultKind.HTTP_500, target="calculator", seed=1)
    assert f.condition_id.startswith("fault_")
    with pytest.raises(ValidationError, match="grader truth"):
        FaultCondition(kind=FaultKind.HTTP_500, target="x", seed=1, alters_grader_truth=True)
    with pytest.raises(ValidationError, match="duration_ms"):
        FaultCondition(kind=FaultKind.TIMEOUT, target="x", seed=1)
    timed = FaultCondition(kind=FaultKind.TIMEOUT, target="x", seed=1, duration_ms=500)
    assert timed.trigger.on_call == 1 and timed.trigger.times == 1


def test_recovery_is_gold_free():
    with pytest.raises(ValidationError, match="gold"):
        RecoveryCondition(policy=RecoveryPolicyKind.RETRY, gold_answer_access=True)
    with pytest.raises(ValidationError, match="evidence"):
        RecoveryCondition(policy=RecoveryPolicyKind.RETRY, allowed_evidence=("expected",))
    assert RecoveryCondition(policy=RecoveryPolicyKind.NONE).condition_id == "none"
    assert RecoveryCondition(policy=RecoveryPolicyKind.RETRY).condition_id.startswith("recovery_")


def test_condition_ids_feed_run_identity():
    ref = TaskRef(benchmark_id="b", benchmark_version=1, task_id="t1", task_version=1)
    common = dict(task=ref, environment_hash="a" * 64, agent_unit_hash="b" * 64, seed=1)
    base = RunIdentity(**common)
    perturbed = RunIdentity(**common, perturbation_id=_pert().condition_id)
    assert perturbed.run_id != base.run_id
    assert perturbed.matched_baseline().run_id == base.run_id
