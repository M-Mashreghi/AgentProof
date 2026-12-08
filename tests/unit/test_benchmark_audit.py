from pathlib import Path

from agentproof.benchmarks import SyntheticBenchmarkAdapter
from agentproof.benchmarks.environment_contract import (
    ResetCheck,
    ResetReport,
    verify_environment_reset,
)
from agentproof.domain.grading import OutcomeClass
from agentproof.grading.audit import audit_benchmark
from agentproof.grading.quality import load_quality_cases, run_grader_quality_suite
from agentproof.reliability.observations import RunObservation

ROOT = Path(__file__).resolve().parents[2]
ADAPTER = SyntheticBenchmarkAdapter(root=ROOT)


def obs(task, i, outcome):
    return RunObservation(
        run_id=f"r_{task}_{i}",
        task_id=task,
        condition_key="k",
        repeat_index=i,
        seed=i,
        outcome=outcome,
    )


S, F = OutcomeClass.AGENT_SUCCESS, OutcomeClass.AGENT_FAILURE
G, E, A = OutcomeClass.GRADER_ERROR, OutcomeClass.ENVIRONMENT_ERROR, OutcomeClass.AMBIGUOUS


def test_clean_synthetic_audit(synthetic_runs):
    resets = [verify_environment_reset(ADAPTER, t.task_id, 0) for t in ADAPTER.list_tasks()]
    quality = run_grader_quality_suite(
        load_quality_cases(ROOT / "examples/grader_quality_fixtures.json")
    )
    tasks = {t.task_id for t in ADAPTER.list_tasks()}
    r = audit_benchmark(
        synthetic_runs,
        metadata=ADAPTER.benchmark_metadata(),
        reset_reports=resets,
        grader_quality=quality,
        verified_subset=tasks,
    )
    assert r.clean and r.verified_status == "verified" and r.grader_quality_ok
    assert r.outcome_counts["grader_error"] == 0 and r.grader == "synthetic_structured@v1"


def test_problems_are_reported_separately():
    runs = [
        obs("t1", 0, S),
        obs("t1", 1, G),
        obs("t2", 0, E),
        obs("t2", 1, E),
        obs("t3", 0, A),
        obs("t3", 1, F),
    ]
    bad_reset = ResetReport(
        adapter_id="a",
        task_id="t2",
        seed=0,
        clean_hash="0" * 64,
        checks=(ResetCheck(name="same_hash", passed=False, detail="drift"),),
    )
    r = audit_benchmark(
        runs,
        invalid_tasks={"t9": "missing gold"},
        reset_reports=[bad_reset],
        verified_subset={"t1"},
        review_threshold=0.5,
    )
    assert not r.clean
    assert r.outcome_counts == {
        "agent_success": 1,
        "agent_failure": 1,
        "grader_error": 1,
        "environment_error": 2,
        "ambiguous": 1,
    }
    assert r.tasks_with_grader_errors == ("t1",)
    assert r.tasks_with_environment_errors == ("t2",)
    assert r.tasks_with_ambiguous_outcomes == ("t3",)
    assert r.review_candidates == {"t1": 0.5, "t2": 1.0}
    assert r.invalid_tasks == {"t9": "missing gold"}
    assert r.reset_failures == {"t2": ("same_hash: drift",)}
    assert r.verified_status == "partial" and r.unverified_tasks == ("t2", "t3")
    assert r.grader_quality_ok is None


def test_empty_and_unverified():
    r = audit_benchmark([])
    assert r.n_runs == 0 and r.outcome_rates["agent_success"] is None
    assert audit_benchmark([obs("t1", 0, S)]).verified_status == "unverified"
