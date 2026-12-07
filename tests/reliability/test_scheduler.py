import threading
import time
from decimal import Decimal
from pathlib import Path

import pytest
from pydantic import ValidationError

from agentproof.agents import DeterministicMockAgent, MockScript
from agentproof.benchmarks import EnvironmentFailure, SyntheticBenchmarkAdapter
from agentproof.domain import OutcomeClass, SeedPlan
from agentproof.runs import (
    ArtifactRegistry,
    RunIsolationGuard,
    RunRequest,
    RunScheduler,
    RunStatus,
    SchedulerPolicy,
    SingleRunOrchestrator,
)
from agentproof.trajectories import ManualClock

ROOT = Path(__file__).resolve().parents[2]
SCRIPT = MockScript.from_file(ROOT / "examples/mock_agent_script.json")
ADAPTER = SyntheticBenchmarkAdapter(root=ROOT)
PRICED = dict(
    tool_costs={"calculator": Decimal("0.01"), "customer_lookup": Decimal("0.01")},
    model_cost_fn=lambda t: Decimal("0"),
    runtime_cost_usd=Decimal("0"),
    pricing_table_id="mock_v1",
)


def _orch(tmp_path, **kw):
    return SingleRunOrchestrator(
        ADAPTER,
        ArtifactRegistry(tmp_path),
        study_id="s",
        clock_factory=ManualClock,
        guard=RunIsolationGuard(),
        **kw,
    )


def _requests(task_id="t1", k=5):
    seeds = SeedPlan(base_seed=0, task_key=task_id).seeds(k)
    return [RunRequest(task_id=task_id, seed=s, repeat_index=i) for i, s in enumerate(seeds)]


def test_parallel_results_match_sequential(tmp_path):
    reqs = _requests("t1", 6) + _requests("t2", 6)
    seq = RunScheduler(_orch(tmp_path / "a"), lambda: DeterministicMockAgent(SCRIPT)).execute(reqs)
    par = RunScheduler(
        _orch(tmp_path / "b"),
        lambda: DeterministicMockAgent(SCRIPT),
        SchedulerPolicy(max_concurrency=4),
    ).execute(reqs)
    assert [r.record.run_id for r in seq.runs] == [r.record.run_id for r in par.runs]
    assert [r.record.outcome for r in seq.runs] == [r.record.outcome for r in par.runs]
    assert seq.count(RunStatus.COMPLETED) == 12


def test_fresh_agent_per_run_keeps_runs_independent(tmp_path):
    reqs = _requests("t1", 8)
    leaky = RunScheduler(
        _orch(tmp_path / "leaky"), lambda: DeterministicMockAgent(SCRIPT, leaky_memory=True)
    ).execute(reqs)
    clean = RunScheduler(_orch(tmp_path / "clean"), lambda: DeterministicMockAgent(SCRIPT)).execute(
        reqs
    )
    assert [r.record.outcome for r in leaky.runs] == [r.record.outcome for r in clean.runs]
    assert all(r.record.isolation_findings == () for r in leaky.runs)


def test_reused_agent_instance_is_refused(tmp_path):
    shared = DeterministicMockAgent(SCRIPT)
    report = RunScheduler(_orch(tmp_path), lambda: shared).execute(_requests("t1", 2))
    assert [r.status for r in report.runs] == [RunStatus.COMPLETED, RunStatus.ISOLATION_VIOLATION]


def test_duplicate_requests_rejected(tmp_path):
    req = _requests("t1", 1)
    with pytest.raises(ValueError, match="duplicate"):
        RunScheduler(_orch(tmp_path), lambda: DeterministicMockAgent(SCRIPT)).execute(req * 2)


def test_run_budget(tmp_path):
    report = RunScheduler(
        _orch(tmp_path), lambda: DeterministicMockAgent(SCRIPT), SchedulerPolicy(max_runs=3)
    ).execute(_requests("t1", 5))
    assert report.count(RunStatus.COMPLETED) == 3
    assert report.count(RunStatus.SKIPPED_BUDGET) == 2
    assert "run budget" in report.stopped_reason


def test_cost_budget_with_known_costs(tmp_path):
    report = RunScheduler(
        _orch(tmp_path, **PRICED),
        lambda: DeterministicMockAgent(SCRIPT),
        SchedulerPolicy(max_cost_usd=Decimal("0.02")),
    ).execute(_requests("t1", 5))
    assert report.known_cost_usd >= Decimal("0.02")
    assert report.count(RunStatus.SKIPPED_BUDGET) >= 1
    assert "cost budget" in report.stopped_reason


def test_unknown_cost_stops_cost_budgeted_study(tmp_path):
    report = RunScheduler(
        _orch(tmp_path),
        lambda: DeterministicMockAgent(SCRIPT),
        SchedulerPolicy(max_cost_usd=Decimal("10")),
    ).execute(_requests("t1", 3))
    assert report.count(RunStatus.COMPLETED) == 1
    assert "cost unknown" in report.stopped_reason
    allowed = RunScheduler(
        _orch(tmp_path / "b"),
        lambda: DeterministicMockAgent(SCRIPT),
        SchedulerPolicy(max_cost_usd=Decimal("10"), allow_unknown_cost=True),
    ).execute(_requests("t1", 3))
    assert allowed.count(RunStatus.COMPLETED) == 3 and allowed.unknown_cost_runs == 3


def test_wall_time_budget_and_rate_limit(tmp_path):
    clock = ManualClock()
    t0 = clock.now()

    def monotonic():
        return (clock.now() - t0).total_seconds()

    report = RunScheduler(
        _orch(tmp_path),
        lambda: DeterministicMockAgent(SCRIPT),
        SchedulerPolicy(min_interval_s=2.0, max_wall_s=5.0),
        sleep=clock.sleep,
        monotonic=monotonic,
    ).execute(_requests("t1", 6))
    # starts at t=0,2,4; the 4th would start at t>=5 -> wall budget stops it
    assert report.count(RunStatus.COMPLETED) == 3
    assert "wall-time" in report.stopped_reason


class _Slow(DeterministicMockAgent):
    def run(self, context, tools, recorder):
        time.sleep(1.0)
        return super().run(context, tools, recorder)


def test_per_run_timeout(tmp_path):
    report = RunScheduler(
        _orch(tmp_path), lambda: _Slow(SCRIPT), SchedulerPolicy(run_timeout_s=0.1)
    ).execute(_requests("t1", 1))
    assert report.runs[0].status is RunStatus.TIMED_OUT
    assert report.records() == []


class _FlakyEnvAgent(DeterministicMockAgent):
    failures = 0
    lock = threading.Lock()

    def run(self, context, tools, recorder):
        with _FlakyEnvAgent.lock:
            if _FlakyEnvAgent.failures < 1:
                _FlakyEnvAgent.failures += 1
                raise EnvironmentFailure("sandbox restarted")
        return super().run(context, tools, recorder)


def test_explicit_retry_of_environment_errors_keeps_all_attempts(tmp_path):
    _FlakyEnvAgent.failures = 0
    report = RunScheduler(
        _orch(tmp_path),
        lambda: _FlakyEnvAgent(SCRIPT),
        SchedulerPolicy(retry_on=(OutcomeClass.ENVIRONMENT_ERROR,), max_retries=2),
    ).execute(_requests("t1", 1))
    run = report.runs[0]
    assert run.status is RunStatus.COMPLETED
    assert [a.outcome.outcome for a in run.attempts][0] is OutcomeClass.ENVIRONMENT_ERROR
    assert len(run.attempts) == 2 and run.record.artifact_id.endswith("_a1")


def test_agent_failures_cannot_be_retried_away():
    with pytest.raises(ValidationError, match="infrastructure"):
        SchedulerPolicy(retry_on=(OutcomeClass.AGENT_FAILURE,), max_retries=3)
    with pytest.raises(ValidationError, match="max_retries"):
        SchedulerPolicy(retry_on=(OutcomeClass.ENVIRONMENT_ERROR,))
