import pytest
from pydantic import ValidationError

from agentproof.domain import (
    HiddenGraderState,
    PerturbationFamily,
    PublicTaskContext,
    SemanticClass,
    TaskRef,
)
from agentproof.perturbations import PerturbationError, PerturbationGenerator, changed_fields

REF = TaskRef(benchmark_id="b", benchmark_version=1, task_id="t1", task_version=1)
BASE = PublicTaskContext(ref=REF, instruction="Add 2 and 3.", inputs={"a": 2, "b": 3})


class Suffix(PerturbationGenerator):
    generator_id, version = "suffix", 1
    family = PerturbationFamily.HARMLESS_FORMAT_CHANGE

    def __init__(self, update=None, ref=None, noop=False):
        self.update, self.ref, self.noop = update, ref, noop

    def _perturb(self, context, seed):
        if self.noop:
            return context, self.update
        changes = {"instruction": context.instruction + " " * (seed % 3 + 1)}
        if self.ref:
            changes["ref"] = self.ref
        return context.model_copy(update=changes), self.update


class Change(Suffix):
    generator_id = "change"
    family = PerturbationFamily.SEMANTIC_CHANGE
    semantic_class = SemanticClass.CHANGING
    invariant = "expected value becomes a - b"


def test_generate_builds_condition():
    p = Suffix().generate(BASE, seed=4)
    c = p.condition
    assert c.base_task_id == "t1" and c.generator == "suffix" and c.seed == 4
    assert c.changed_fields == ("instruction",)
    assert c.semantic_class is SemanticClass.PRESERVING and c.grader_update_id is None
    assert p.perturbation_id == Suffix().generate(BASE, seed=4).perturbation_id
    assert p.perturbation_id != Suffix().generate(BASE, seed=5).perturbation_id


def test_contract_violations():
    gold = HiddenGraderState(ref=REF, expected={"value": -1})
    with pytest.raises(PerturbationError, match="original grader"):
        Suffix(update=gold).generate(BASE, 0)
    with pytest.raises(PerturbationError, match="new grader state"):
        Change().generate(BASE, 0)
    with pytest.raises(PerturbationError, match="task reference"):
        Suffix(ref=REF.model_copy(update={"task_id": "t2"})).generate(BASE, 0)
    with pytest.raises(PerturbationError, match="no change"):
        Suffix(noop=True).generate(BASE, 0)


def test_semantics_changing_requires_new_gold():
    gold = HiddenGraderState(ref=REF, expected={"value": -1})
    p = Change(update=gold).generate(BASE, 0)
    assert p.condition.grader_update_id.startswith("gold_")
    assert p.condition.semantic_class is SemanticClass.CHANGING


def test_changed_fields_detects_order_and_nested():
    reordered = BASE.model_copy(update={"inputs": {"b": 3, "a": 2}})
    assert changed_fields(BASE, reordered) == ("inputs.<order>",)
    added = BASE.model_copy(update={"metadata": {"note": "x"}})
    assert changed_fields(BASE, added) == ("metadata.note",)
    assert changed_fields(BASE, BASE) == ()


def test_variant_contexts_still_reject_gold():
    with pytest.raises(ValidationError):
        PublicTaskContext.model_validate({**BASE.model_dump(), "inputs": {"expected": 5}})
