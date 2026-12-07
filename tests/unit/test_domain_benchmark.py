import pytest
from pydantic import ValidationError

from agentproof.domain import (
    BenchmarkMetadata,
    BenchmarkTask,
    HiddenGraderState,
    PublicTaskContext,
    TaskRef,
    find_gold_keys,
    sha256_hex,
)

REF = TaskRef(benchmark_id="synthetic", benchmark_version=1, task_id="t1", task_version=1)


def _meta(**overrides):
    base = dict(
        benchmark_id="synthetic",
        benchmark_version=1,
        adapter_id="synthetic",
        adapter_version=1,
        grader_id="structured",
        grader_version=1,
    )
    base.update(overrides)
    return BenchmarkMetadata(**base)


def test_comparability_key_is_deterministic():
    assert _meta().comparability_key() == _meta().comparability_key()


@pytest.mark.parametrize(
    "field,value",
    [
        ("benchmark_version", 2),
        ("split", "test"),
        ("adapter_version", 2),
        ("environment_version", 2),
        ("grader_version", 2),
    ],
)
def test_any_version_change_breaks_comparability(field, value):
    assert not _meta().is_comparable_with(_meta(**{field: value}))


def test_description_does_not_affect_comparability():
    assert _meta().is_comparable_with(_meta(description="changed"))


def test_versions_must_be_positive():
    with pytest.raises(ValidationError):
        _meta(grader_version=0)


def test_task_ref_key():
    assert REF.key == "synthetic@1/t1@1"


def test_public_context_rejects_gold_keys_at_any_depth():
    with pytest.raises(ValidationError, match="grader-only"):
        PublicTaskContext(ref=REF, instruction="x", inputs={"a": [{"expected": 5}]})
    with pytest.raises(ValidationError, match="grader-only"):
        PublicTaskContext(ref=REF, instruction="x", metadata={"gold": 1})


def test_public_context_accepts_clean_input_and_hashes_stably():
    ctx = PublicTaskContext(ref=REF, instruction="Add", inputs={"a": 2}, tool_names=("calc",))
    assert ctx.content_hash() == sha256_hex(ctx)
    assert ctx.content_hash() == PublicTaskContext.model_validate(ctx.model_dump()).content_hash()


def test_public_context_is_frozen_and_strict():
    ctx = PublicTaskContext(ref=REF, instruction="Add")
    with pytest.raises(ValidationError):
        ctx.instruction = "other"  # type: ignore[misc]
    with pytest.raises(ValidationError):
        PublicTaskContext(ref=REF, instruction="Add", expected={"value": 5})  # type: ignore[call-arg]


def test_hidden_state_repr_does_not_leak_expected():
    hidden = HiddenGraderState(ref=REF, expected={"value": 987654})
    assert "987654" not in repr(hidden)
    assert "987654" not in str(hidden)


def test_benchmark_task_requires_matching_refs_and_hides_gold():
    hidden = HiddenGraderState(ref=REF, expected={"value": 987654})
    task = BenchmarkTask(public=PublicTaskContext(ref=REF, instruction="Add"), hidden=hidden)
    assert "987654" not in repr(task)
    other = REF.model_copy(update={"task_version": 2})
    with pytest.raises(ValidationError, match="differ"):
        BenchmarkTask(public=PublicTaskContext(ref=other, instruction="Add"), hidden=hidden)


def test_find_gold_keys_reports_paths():
    assert find_gold_keys({"a": {"expected": 1}, "b": [{"gold": 2}]}) == ["a.expected", "b[0].gold"]
