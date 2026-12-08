import pytest

from agentproof.domain import PublicTaskContext, SemanticClass, TaskRef
from agentproof.perturbations import PerturbationError
from agentproof.perturbations.structural import (
    FieldRename,
    FormatChange,
    OptionalMetadataInsertion,
    ReorderInputFields,
)

REF = TaskRef(benchmark_id="b", benchmark_version=1, task_id="t", task_version=1)
CTX = PublicTaskContext(
    ref=REF,
    instruction="Is a refund allowed for this order today?",
    inputs={"days_since_purchase": 20, "refund_window_days": 30, "country": "CH"},
)


@pytest.mark.parametrize("seed", range(6))
def test_reorder_keeps_values(seed):
    p = ReorderInputFields().generate(CTX, seed)
    assert list(p.variant.inputs) != list(CTX.inputs)
    assert p.variant.inputs == CTX.inputs  # dict equality ignores order
    assert p.condition.changed_fields == ("inputs.<order>",)
    assert p.condition.semantic_class is SemanticClass.PRESERVING


def test_reorder_needs_two_fields():
    with pytest.raises(PerturbationError):
        ReorderInputFields().generate(CTX.model_copy(update={"inputs": {"a": 1}}), 0)


def test_optional_metadata_adds_new_key_only():
    p = OptionalMetadataInsertion().generate(CTX, 3)
    (field,) = p.condition.changed_fields
    assert field.startswith("metadata.") and p.variant.inputs == CTX.inputs


@pytest.mark.parametrize("seed", range(8))
def test_format_change_keeps_word_sequence(seed):
    p = FormatChange().generate(CTX, seed)
    words = [w for w in p.variant.instruction.split() if w != "-"]  # bullet marker
    assert words == CTX.instruction.split()
    assert p.variant.instruction != CTX.instruction


def test_field_rename_is_declared():
    p = FieldRename({"country": "destination_country"}).generate(CTX, 0)
    assert p.variant.inputs["destination_country"] == "CH" and "country" not in p.variant.inputs
    assert p.variant.metadata["schema_mapping"] == {"destination_country": "country"}
    with pytest.raises(PerturbationError, match="no input field"):
        FieldRename({"zzz": "y"}).generate(CTX, 0)
    with pytest.raises(PerturbationError, match="already exist"):
        FieldRename({"country": "refund_window_days"}).generate(CTX, 0)
    with pytest.raises(ValueError):
        FieldRename({})


def test_generators_are_deterministic():
    for gen in (ReorderInputFields(), OptionalMetadataInsertion(), FormatChange()):
        assert gen.generate(CTX, 7) == gen.generate(CTX, 7)
