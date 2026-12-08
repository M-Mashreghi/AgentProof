from decimal import Decimal
from pathlib import Path

from agentproof.agents import DeterministicMockAgent, MockScript
from agentproof.benchmarks import SyntheticBenchmarkAdapter
from agentproof.domain.conditions import RecoveryPolicyKind
from agentproof.domain.grading import OutcomeClass
from agentproof.recovery.abstention import (
    SelectiveAbstentionPolicy,
    SimulatedEscalationPolicy,
    selective_report,
)
from agentproof.recovery.base import RecoveryAction
from agentproof.recovery.runner import RecoveryRunner
from agentproof.runs import ArtifactRegistry, RunRequest, SingleRunOrchestrator
from agentproof.trajectories import ManualClock

ROOT = Path(__file__).resolve().parents[2]
SCRIPT = MockScript.from_file(ROOT / "examples/mock_agent_script.json")


def episodes(tmp_path, policy, seeds):
    orch = SingleRunOrchestrator(
        SyntheticBenchmarkAdapter(root=ROOT),
        ArtifactRegistry(tmp_path),
        study_id="sel",
        clock_factory=ManualClock,
    )
    runner = RecoveryRunner(orch, lambda: DeterministicMockAgent(SCRIPT), policy)
    out = []
    for task in ("t1", "t2"):
        for seed in seeds:
            out.append(runner.run(RunRequest(task_id=task, seed=seed))[0])
    return out


def test_validation_selected_threshold_reduces_risk(tmp_path):
    # Validation pass: score every attempt without withholding (threshold None -> score only).
    probe = SelectiveAbstentionPolicy(None, signal="confidence")
    scored = episodes(tmp_path / "probe", probe, range(0, 20))
    scores = [float(e.attempts[-1].decision.reason.split()[1]) for e in scored]
    successes = [e.final_outcome.outcome is OutcomeClass.AGENT_SUCCESS for e in scored]
    policy = SelectiveAbstentionPolicy.from_validation(
        scores, successes, target_risk=0.1, signal="confidence"
    )
    assert policy.threshold is not None
    report = selective_report(episodes(tmp_path / "test", policy, range(100, 130)))
    assert report.n_attempts == 60 and report.abstained > 0
    assert report.answered + report.abstained == report.n_attempts
    assert report.coverage < 1.0
    assert report.selective_risk <= report.no_abstention_risk
    assert report.escalation_cost_usd is None


def test_escalation_is_simulated_and_costed(tmp_path):
    policy = SimulatedEscalationPolicy(0.95, signal="confidence")
    assert policy.condition().policy is RecoveryPolicyKind.SIMULATED_ESCALATION
    eps = episodes(tmp_path, policy, range(3))
    assert all(e.final_action is RecoveryAction.ESCALATE for e in eps)
    report = selective_report(eps, escalation_unit_cost_usd=Decimal("2.50"))
    assert report.escalated == 6 and report.answered == 0 and report.coverage == 0.0
    assert report.selective_risk is None and report.escalation_cost_usd == Decimal("15.00")
    assert all(len(e.attempts) == 1 for e in eps)  # escalation never produces new answers


def test_missing_signal_is_accepted_as_unscored(tmp_path):
    policy = SelectiveAbstentionPolicy(0.5, signal="risk")  # no risk_fn configured
    report = selective_report(episodes(tmp_path, policy, range(2)))
    assert report.unscored == report.answered == 4
