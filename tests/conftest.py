"""Shared deterministic fixtures: run small synthetic studies with the mock agent."""

from __future__ import annotations

from pathlib import Path

import pytest

from agentproof.agents import DeterministicMockAgent, MockScript
from agentproof.benchmarks import SyntheticBenchmarkAdapter
from agentproof.evaluation.study import BASELINE, RepeatedRunStudy, StudyCondition
from agentproof.reliability.observations import RunObservation
from agentproof.runs import ArtifactRegistry, RunScheduler, SingleRunOrchestrator
from agentproof.trajectories import ManualClock

ROOT = Path(__file__).resolve().parents[1]


def run_synthetic_study(
    tmp_path: Path,
    *,
    k: int = 5,
    conditions: tuple[StudyCondition, ...] = (BASELINE,),
    base_seed: int = 0,
    study_id: str = "fixture",
) -> list[RunObservation]:
    adapter = SyntheticBenchmarkAdapter(root=ROOT)
    script = MockScript.from_file(ROOT / "examples/mock_agent_script.json")
    orch = SingleRunOrchestrator(
        adapter, ArtifactRegistry(tmp_path), study_id=study_id, clock_factory=ManualClock
    )
    study = RepeatedRunStudy(
        study_id=study_id,
        task_ids=tuple(r.task_id for r in adapter.list_tasks()),
        runs_per_task=k,
        base_seed=base_seed,
        conditions=conditions,
    )
    report = RunScheduler(orch, lambda: DeterministicMockAgent(script)).execute(study.requests())
    return [RunObservation.from_record(r) for r in report.records()]


@pytest.fixture()
def synthetic_runs(tmp_path: Path) -> list[RunObservation]:
    return run_synthetic_study(tmp_path)
