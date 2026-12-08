from datetime import date
from decimal import Decimal
from pathlib import Path

import pytest

from agentproof.agents import DeterministicMockAgent, MockScript
from agentproof.benchmarks import SyntheticBenchmarkAdapter
from agentproof.dashboard.store import EvaluationStore
from agentproof.dashboard.views.economics import (
    BASELINE_KEY,
    cost_rows,
    drift_rows,
    frontier_groups,
)
from agentproof.domain.agent_unit import AgentEvaluationUnit
from agentproof.domain.run_identity import RunIdentity, TaskRef
from agentproof.evaluation.longitudinal import DriftRegistry, DriftSnapshot, slice_from_tasks
from agentproof.evaluation.study import RepeatedRunStudy
from agentproof.reliability.cross_benchmark import TaskStructure, benchmark_profile
from agentproof.reliability.observations import RunObservation
from agentproof.runs import ArtifactRegistry, RunScheduler, SingleRunOrchestrator
from agentproof.trajectories import ManualClock

ROOT = Path(__file__).resolve().parents[2]


def unit(agent_id):
    return AgentEvaluationUnit.model_validate(
        {
            "agent_id": agent_id,
            "agent_version": 1,
            "model": {"provider": "mock", "model_id": agent_id},
            "scaffold": {"name": "s", "version": 1},
        }
    )


@pytest.fixture(scope="module")
def two_agents(tmp_path_factory):
    root = tmp_path_factory.mktemp("econ")
    adapter = SyntheticBenchmarkAdapter(root=ROOT)
    script = MockScript.from_file(ROOT / "examples/mock_agent_script.json")
    for agent_id, tool_cost in (("cheap", Decimal("0.001")), ("pricey", Decimal("0.01"))):
        orch = SingleRunOrchestrator(
            adapter,
            ArtifactRegistry(root),
            study_id=f"s_{agent_id}",
            clock_factory=ManualClock,
            tool_costs={"calculator": tool_cost, "customer_lookup": tool_cost},
            runtime_cost_usd=Decimal("0"),
            model_cost_fn=lambda usage, c=tool_cost: c * usage.input_tokens,
            pricing_table_id="example_pricing_v1",
        )
        study = RepeatedRunStudy(
            study_id=f"s_{agent_id}",
            task_ids=tuple(r.task_id for r in adapter.list_tasks()),
            runs_per_task=3,
            base_seed=1,
        )
        RunScheduler(orch, lambda a=agent_id: DeterministicMockAgent(script, unit(a))).execute(
            study.requests()
        )
    return root


def test_baseline_key_matches_identity_default():
    ident = RunIdentity(
        task=TaskRef(benchmark_id="b", benchmark_version=1, task_id="t", task_version=1),
        environment_hash="a" * 64,
        agent_unit_hash="b" * 64,
        seed=0,
    )
    assert ident.condition_key == BASELINE_KEY


def test_cost_rows_never_turn_unknown_into_zero(artifact_root):
    store = EvaluationStore(artifact_root)
    (ev,) = store.evaluations()
    rows = cost_rows(store.observations(ev.key), store.runs(ev.key))
    assert len(rows) == 2
    for row in rows:
        assert row["unknown_cost_runs"] == row["runs"]
        assert row["total_cost_usd"] is None and row["cost_per_success_usd"] is None
        assert row["pricing_tables"] == "unpriced" and row["p95_wall_time_s"] is not None


def test_frontier_ranks_nothing_and_lists_dominance(two_agents):
    store = EvaluationStore(two_agents)
    (group,) = frontier_groups(store)
    rows = {r["system"].split("·")[0]: r for r in group.rows}
    assert rows["cheap@v1"]["cost_per_success_usd"] < rows["pricey@v1"]["cost_per_success_usd"]
    assert rows["cheap@v1"]["status"] == "frontier"
    assert rows["pricey@v1"]["status"].startswith("dominated by cheap@v1")
    ev = store.evaluations()[0]
    (row,) = cost_rows(store.observations(ev.key), store.runs(ev.key))
    assert row["pricing_tables"] == "example_pricing_v1" and row["unknown_cost_runs"] == 0


def test_drift_rows_from_registry(tmp_path):
    assert drift_rows(tmp_path / "none.jsonl") == []
    stable = slice_from_tasks("s1", "synthetic", 1, ["t1", "t2"])
    reg = DriftRegistry(tmp_path / "drift.jsonl")
    reg.register_slice(stable)
    from agentproof.domain import OutcomeClass

    for day, ok in ((1, True), (2, False)):
        obs = [
            RunObservation(
                run_id=f"{t}{i}{day}",
                task_id=t,
                condition_key="b",
                repeat_index=i,
                seed=i,
                outcome=OutcomeClass.AGENT_SUCCESS if ok else OutcomeClass.AGENT_FAILURE,
                cost_usd=Decimal("0.01"),
            )
            for t in ("t1", "t2")
            for i in range(3)
        ]
        prof = benchmark_profile(
            "synthetic",
            1,
            "a",
            TaskStructure(scoring="binary", horizon="short", interaction="tool"),
            obs,
            n_boot=50,
        )
        reg.record(
            DriftSnapshot.from_profile(
                prof,
                stable,
                snapshot_id=f"d{day}",
                evaluated_on=date(2026, day, 1),
                agent_unit_hash="u",
                model_id="m",
                model_version="v",
                environment_version=1,
                grader="g@1",
                pricing_table_id="p",
            )
        )
    rows = drift_rows(tmp_path / "drift.jsonl")
    rel = next(r for r in rows if r["series"] == "reliability")
    assert rel["classification"] == "unexplained_drift" and rel["delta"] == -1.0
