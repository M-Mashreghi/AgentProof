from pathlib import Path

import pytest
from pydantic import ValidationError

from agentproof.agents import DeterministicMockAgent, MockScript
from agentproof.benchmarks import SyntheticBenchmarkAdapter
from agentproof.domain import FaultCondition, FaultKind
from agentproof.evaluation.study import RepeatedRunStudy, StudyCondition
from agentproof.runs import ArtifactRegistry, RunScheduler, SingleRunOrchestrator
from agentproof.trajectories import ManualClock

ROOT = Path(__file__).resolve().parents[2]
FAULT = FaultCondition(kind=FaultKind.HTTP_500, target="calculator", seed=0)


def _study(**kw):
    base = dict(
        study_id="s",
        task_ids=("t1", "t2"),
        runs_per_task=4,
        conditions=(
            StudyCondition(name="baseline"),
            StudyCondition(name="http500", faults=(FAULT,)),
        ),
    )
    base.update(kw)
    return RepeatedRunStudy(**base)


def test_plan_shape_and_independent_seeds():
    plan = _study().plan()
    assert len(plan) == 2 * 2 * 4
    t1_base = [p.request for p in plan if p.request.task_id == "t1" and p.condition == "baseline"]
    assert len({r.seed for r in t1_base}) == 4
    assert [r.repeat_index for r in t1_base] == [0, 1, 2, 3]


def test_conditions_are_matched_on_seeds():
    plan = _study().plan()
    for task in ("t1", "t2"):
        base = [
            p.request.seed for p in plan if p.request.task_id == task and p.condition == "baseline"
        ]
        fault = [
            p.request.seed for p in plan if p.request.task_id == task and p.condition == "http500"
        ]
        assert base == fault
    assert _study().seeds("t1") != _study().seeds("t2")


def test_plan_hash_is_stable_and_sensitive():
    assert _study().plan_hash() == _study().plan_hash()
    assert _study().plan_hash() != _study(runs_per_task=5).plan_hash()
    assert _study().plan_hash() != _study(base_seed=1).plan_hash()


def test_more_repeats_keep_earlier_seeds():
    assert _study(runs_per_task=6).seeds("t1")[:4] == _study().seeds("t1")


def test_requests_carry_no_outputs():
    for req in _study().requests():
        dumped = req.model_dump()
        assert set(dumped) == {
            "task_id",
            "seed",
            "repeat_index",
            "perturbation_id",
            "faults",
            "recovery_id",
            "attempt",
        }


def test_invalid_studies_rejected():
    with pytest.raises(ValidationError, match="duplicate task"):
        _study(task_ids=("t1", "t1"))
    with pytest.raises(ValidationError, match="identical"):
        _study(conditions=(StudyCondition(name="a"), StudyCondition(name="b")))


def test_study_executes_with_unique_run_ids(tmp_path):
    adapter = SyntheticBenchmarkAdapter(root=ROOT)
    script = MockScript.from_file(ROOT / "examples/mock_agent_script.json")
    orch = SingleRunOrchestrator(
        adapter, ArtifactRegistry(tmp_path), study_id="s", clock_factory=ManualClock
    )
    report = RunScheduler(orch, lambda: DeterministicMockAgent(script)).execute(_study().requests())
    ids = [r.record.run_id for r in report.runs]
    assert len(set(ids)) == len(ids) == 16
