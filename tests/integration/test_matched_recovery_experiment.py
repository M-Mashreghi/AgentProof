from pathlib import Path

import pytest

from agentproof.agents import DeterministicMockAgent, MockScript
from agentproof.benchmarks import SyntheticBenchmarkAdapter
from agentproof.domain.conditions import FaultKind
from agentproof.evaluation.study import RepeatedRunStudy, StudyCondition
from agentproof.faults.transport import transport_fault
from agentproof.recovery.abstention import SelectiveAbstentionPolicy
from agentproof.recovery.experiment import (
    experiment_metrics,
    recovery_metrics,
    run_matched_recovery,
)
from agentproof.recovery.retry import RetryPolicy
from agentproof.recovery.verifier import RuleVerifier, VerifierThenRetryPolicy
from agentproof.runs import ArtifactRegistry, RunRequest, SingleRunOrchestrator
from agentproof.trajectories import ManualClock

ROOT = Path(__file__).resolve().parents[2]
SCRIPT = MockScript.from_file(ROOT / "examples/mock_agent_script.json")
FAULT = transport_fault(FaultKind.HTTP_500, times=5)


def requests():
    study = RepeatedRunStudy(
        study_id="mr",
        task_ids=("t1", "t2"),
        runs_per_task=5,
        base_seed=9,
        conditions=(StudyCondition(name="http500", faults=(FAULT,)),),
    )
    return study.requests()


def experiment(tmp_path):
    orch = SingleRunOrchestrator(
        SyntheticBenchmarkAdapter(root=ROOT),
        ArtifactRegistry(tmp_path),
        study_id="mr",
        clock_factory=ManualClock,
    )
    reqs = requests()
    result = run_matched_recovery(
        orch,
        lambda: DeterministicMockAgent(SCRIPT),
        reqs,
        {
            "retry": RetryPolicy(),
            "verifier": VerifierThenRetryPolicy(RuleVerifier()),
            "abstain": SelectiveAbstentionPolicy(0.95, signal="confidence"),
        },
    )
    return reqs, result


def test_matched_metrics(tmp_path):
    reqs, result = experiment(tmp_path)
    metrics = {m.policy: m for m in experiment_metrics(result, reqs)}
    retry = metrics["retry"]
    assert retry.n_pairs == 10 and retry.unmatched == 0 and retry.excluded_pairs == 0
    assert retry.recovered > 0 and retry.recovery_success_rate > retry.base_success_rate
    assert retry.net_gain == pytest.approx((retry.recovered - retry.broken) / 10)
    assert retry.intervention_rate == 1.0  # every faulted first attempt triggered a retry
    assert retry.intervention_precision is not None
    assert retry.mean_token_overhead > 0 and retry.mean_cost_overhead_usd is None
    abstain = metrics["abstain"]
    assert abstain.recovery_coverage < 1.0 and abstain.intervention_rate == 0.0
    assert abstain.intervention_precision is None
    # first recovery attempt matches the base run (same seed and faults)
    for base, ep in zip(result.base, result.episodes["retry"], strict=True):
        assert ep.base_seed == base.identity.seed and ep.attempts[0].seed == base.identity.seed
        assert ep.first_outcome.outcome == base.outcome.outcome


def test_deterministic_and_unmatched_counted(tmp_path):
    reqs, a = experiment(tmp_path / "a")
    _, b = experiment(tmp_path / "b")
    assert experiment_metrics(a, reqs) == experiment_metrics(b, reqs)
    partial = recovery_metrics("retry", a.base[:-1], a.episodes["retry"], base_requests=reqs)
    assert partial.unmatched == 1 and partial.n_pairs == 9


def test_base_requests_must_be_unrecovered(tmp_path):
    orch = SingleRunOrchestrator(
        SyntheticBenchmarkAdapter(root=ROOT),
        ArtifactRegistry(tmp_path),
        study_id="mr",
        clock_factory=ManualClock,
    )
    with pytest.raises(ValueError, match="recovery condition"):
        run_matched_recovery(
            orch,
            lambda: DeterministicMockAgent(SCRIPT),
            [RunRequest(task_id="t1", seed=1, recovery_id="recovery_x")],
            {},
        )
