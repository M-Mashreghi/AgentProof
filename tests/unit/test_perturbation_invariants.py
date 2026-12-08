from pathlib import Path

import pytest

from agentproof.benchmarks import SyntheticBenchmarkAdapter
from agentproof.domain import HiddenGraderState, PublicTaskContext, TaskRef
from agentproof.domain.conditions import PerturbationFamily, SemanticClass
from agentproof.grading.structured import StructuredGrader
from agentproof.perturbations import PerturbationGenerator
from agentproof.perturbations.distractors import DistractorContext
from agentproof.perturbations.invariants import InvariantError, admit, validate_variant
from agentproof.perturbations.paraphrase import TemplateParaphrase
from agentproof.perturbations.structural import (
    FieldRename,
    FormatChange,
    OptionalMetadataInsertion,
    ReorderInputFields,
)

ROOT = Path(__file__).resolve().parents[2]
ADAPTER = SyntheticBenchmarkAdapter(root=ROOT)
GRADER = StructuredGrader("structured")
REF = TaskRef(benchmark_id="b", benchmark_version=1, task_id="t", task_version=1)
CTX = PublicTaskContext(
    ref=REF,
    instruction="Is a refund allowed for order 42 today?",
    inputs={"days_since_purchase": 20, "refund_window_days": 30},
)
GOLD = HiddenGraderState(ref=REF, expected={"allowed": True})


class FlipWindow(PerturbationGenerator):
    generator_id = "flip_window"
    version = 1
    family = PerturbationFamily.SEMANTIC_CHANGE
    semantic_class = SemanticClass.CHANGING
    invariant = "refund window shortened so the answer flips"

    def _perturb(self, context, seed):
        inputs = {**context.inputs, "refund_window_days": 10}
        return context.model_copy(update={"inputs": inputs}), HiddenGraderState(
            ref=context.ref, expected={"allowed": False}
        )


GENERATORS = [
    TemplateParaphrase(),
    ReorderInputFields(),
    OptionalMetadataInsertion(),
    FormatChange(),
    FieldRename({"days_since_purchase": "age_days"}),
    DistractorContext(),
]


@pytest.mark.parametrize("gen", GENERATORS, ids=lambda g: g.generator_id)
@pytest.mark.parametrize("seed", range(3))
def test_valid_preserving_variants_are_admitted(gen, seed):
    p = gen.generate(CTX, seed)
    report = validate_variant(
        p, gold=GOLD, grader=GRADER, reference_output={"allowed": True}, generator=gen
    )
    assert report.admitted, report.violations
    assert report.checks[-2:] == ("reference_check", "regeneration")
    assert admit([report]) == (report,)


def test_semantic_change_validated_against_reference():
    gen = FlipWindow()
    p = gen.generate(CTX, 0)
    report = validate_variant(p, gold=GOLD, grader=GRADER, reference_output={"allowed": True})
    assert report.admitted, report.violations


def test_semantic_change_that_does_not_flip_reference_is_blocked():
    p = FlipWindow().generate(CTX, 0)
    report = validate_variant(p, gold=GOLD, grader=GRADER, reference_output={"allowed": False})
    assert [v.check for v in report.violations] == ["reference_check"]


def _tamper(p, **variant_update):
    return p.model_copy(update={"variant": p.variant.model_copy(update=variant_update)})


def test_paraphrase_that_changes_a_number_is_blocked():
    p = TemplateParaphrase().generate(CTX, 0)
    bad = _tamper(p, instruction=p.variant.instruction.replace("42", "43"))
    report = validate_variant(bad, gold=GOLD)
    assert not report.admitted
    assert any("protected tokens" in v.detail for v in report.violations)
    with pytest.raises(InvariantError, match="protected tokens"):
        admit([report])


def test_undeclared_changed_field_is_blocked():
    p = FormatChange().generate(CTX, 1)
    bad = _tamper(p, inputs={**CTX.inputs, "refund_window_days": 5})
    checks = {v.check for v in validate_variant(bad, gold=GOLD).violations}
    assert {"changed_fields", "family_invariant"} <= checks


def test_reference_failure_on_preserving_variant_is_blocked():
    p = ReorderInputFields().generate(CTX, 0)
    report = validate_variant(p, gold=GOLD, grader=GRADER, reference_output={"allowed": False})
    assert [v.check for v in report.violations] == ["reference_check"]


def test_wrong_gold_and_wrong_generator_are_blocked():
    p = ReorderInputFields().generate(CTX, 0)
    other = HiddenGraderState(ref=REF.model_copy(update={"task_version": 2}), expected={})
    report = validate_variant(p, gold=other, generator=FormatChange())
    assert {v.check for v in report.violations} == {"provenance", "regeneration"}


def test_unchecked_family_is_blocked():
    p = ReorderInputFields().generate(CTX, 0)
    cond = p.condition.model_copy(update={"family": PerturbationFamily.TOOL_RESPONSE_FIELD_ORDER})
    report = validate_variant(p.model_copy(update={"condition": cond}), gold=GOLD)
    assert any("no context-level" in v.detail for v in report.violations)


def test_report_records_provenance_without_gold_values():
    ctx = ADAPTER.task_context("t1")
    gold = ADAPTER._hidden_state(ctx.ref)
    meta = ADAPTER.benchmark_metadata()
    p = DistractorContext().generate(ctx, 3)
    report = validate_variant(
        p, gold=gold, grader=ADAPTER.grader, reference_output={"value": 5}, metadata=meta
    )
    assert report.admitted, report.violations
    assert report.benchmark_comparability_key == meta.comparability_key()
    assert report.grader_id == "synthetic_structured"
    assert report.environment_version == meta.environment_version
    assert report.gold_hash == gold.content_hash()
    assert '"value"' not in report.model_dump_json()
