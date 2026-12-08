import pytest
from pydantic import ValidationError

from agentproof.domain import PublicTaskContext, TaskRef
from agentproof.domain.grading import OutcomeClass
from agentproof.reliability.observations import RunObservation
from agentproof.reliability.stratify import StratumSpec, stratify


def ctx(task, difficulty=None, words=3):
    meta = {"difficulty": difficulty} if difficulty else {}
    return PublicTaskContext(
        ref=TaskRef(benchmark_id="b", benchmark_version=1, task_id=task, task_version=1),
        instruction=" ".join(["w"] * words),
        metadata=meta,
    )


def obs(task, i, ok):
    return RunObservation(
        run_id=f"r_{task}_{i}",
        task_id=task,
        condition_key="k",
        repeat_index=i,
        seed=i,
        outcome=OutcomeClass.AGENT_SUCCESS if ok else OutcomeClass.AGENT_FAILURE,
    )


CONTEXTS = {
    "t1": ctx("t1", "easy", 4),
    "t2": ctx("t2", "easy", 12),
    "t3": ctx("t3", "hard", 30),
    "t4": ctx("t4", None, 8),
}
OBS = [
    obs("t1", 0, True),
    obs("t1", 1, True),
    obs("t2", 0, False),
    obs("t2", 1, True),
    obs("t3", 0, False),
    obs("t4", 0, True),
]


def test_categorical_strata_with_counts_and_unknown():
    spec = StratumSpec(
        name="difficulty",
        field="metadata.difficulty",
        kind="categorical",
        categories=("easy", "hard"),
    )
    s = stratify(OBS, CONTEXTS, spec, min_tasks=2)
    by = {x.label: x for x in s.strata}
    assert by["easy"].metric == pytest.approx((1.0 + 0.5) / 2) and by["easy"].n_runs == 4
    assert by["hard"].low_sample and by["hard"].metric == 0.0
    assert by["unknown"].tasks == ("t4",)
    assert s.spec_hash == spec.spec_hash()


def test_numeric_length_bins_are_fixed():
    spec = StratumSpec(name="length", field="instruction_words", kind="numeric", edges=(5, 20))
    labels = [x.label for x in stratify(OBS, CONTEXTS, spec).strata]
    assert labels == ["<5", "[5,20)", ">=20", "unknown"]
    by = {x.label: x.tasks for x in stratify(OBS, CONTEXTS, spec).strata}
    assert by == {"<5": ("t1",), "[5,20)": ("t2", "t4"), ">=20": ("t3",), "unknown": ()}


def test_result_derived_or_bad_specs_refused():
    for field in ("metadata.pass_rate", "metadata.expected", "metadata.success_count"):
        with pytest.raises(ValidationError, match="results or gold"):
            StratumSpec(name="x", field=field, kind="categorical", categories=("a",))
    with pytest.raises(ValidationError, match="increasing"):
        StratumSpec(name="x", field="instruction_words", kind="numeric", edges=(5, 5))
    with pytest.raises(ValidationError, match="must be"):
        StratumSpec(name="x", field="trajectory_length", kind="numeric", edges=(5,))
    with pytest.raises(ValueError, match="no task context"):
        stratify(
            [obs("zz", 0, True)],
            CONTEXTS,
            StratumSpec(name="l", field="instruction_words", kind="numeric", edges=(5,)),
        )
