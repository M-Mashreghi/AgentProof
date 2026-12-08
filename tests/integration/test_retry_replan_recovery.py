from pathlib import Path

from agentproof.agents import DeterministicMockAgent, MockScript
from agentproof.benchmarks import SyntheticBenchmarkAdapter
from agentproof.domain.conditions import FaultKind
from agentproof.faults.transport import transport_fault
from agentproof.recovery.base import RecoveryAction, assert_gold_free
from agentproof.recovery.retry import ReplanPolicy, RetryPolicy
from agentproof.recovery.runner import RecoveryRunner
from agentproof.runs import ArtifactRegistry, RunRequest, SingleRunOrchestrator
from agentproof.trajectories import ManualClock

ROOT = Path(__file__).resolve().parents[2]
SCRIPT = MockScript.from_file(ROOT / "examples/mock_agent_script.json")
FAULT = transport_fault(FaultKind.HTTP_500, times=5)


def runner(tmp_path, policy, **kw):
    orch = SingleRunOrchestrator(
        SyntheticBenchmarkAdapter(root=ROOT),
        ArtifactRegistry(tmp_path),
        study_id="rec",
        clock_factory=ManualClock,
    )
    return orch, RecoveryRunner(orch, lambda: DeterministicMockAgent(SCRIPT), policy, **kw)


def test_retry_after_transient_fault(tmp_path):
    _, r = runner(tmp_path, RetryPolicy())
    episode, records = r.run(RunRequest(task_id="t1", seed=3, faults=(FAULT,)))
    assert [a.faults_injected for a in episode.attempts] == [True, False]
    assert episode.attempts[0].seed == 3 and episode.attempts[1].seed != 3
    assert episode.attempts[0].decision.action is RecoveryAction.RETRY
    assert "http_500" in episode.attempts[0].decision.reason
    assert episode.final_action is RecoveryAction.ACCEPT and episode.interventions == 1
    assert episode.final_outcome == records[-1].outcome
    assert (
        episode.token_overhead
        == records[1].cost.token_usage.input_tokens + records[1].cost.token_usage.output_tokens
    )
    assert episode.latency_overhead_s >= 0
    assert episode.total_cost_usd is None and episode.cost_overhead_usd is None  # unknown price
    assert {rec.identity.recovery_id for rec in records} == {episode.recovery_id}


def test_replan_guidance_is_evidence_limited(tmp_path):
    orch, r = runner(tmp_path, ReplanPolicy())
    episode, records = r.run(RunRequest(task_id="t1", seed=3, faults=(FAULT,)))
    guidance = episode.attempts[1].guidance
    assert "http_500" in guidance and "calculator" in guidance
    assert "value" not in guidance and "expected" not in guidance
    artifacts = orch.registry.load("rec", records[1].run_id)
    assert artifacts["task_context"]["metadata"]["recovery_guidance"] == guidance
    assert artifacts["recovery"]["inject_faults"] is False
    assert (
        "recovery_guidance"
        not in orch.registry.load("rec", records[0].run_id)["task_context"]["metadata"]
    )


def test_interventions_are_capped(tmp_path):
    _, r = runner(tmp_path, RetryPolicy(max_interventions=2), faults_on_retry=True)
    always = transport_fault(FaultKind.HTTP_500, times=50)
    episode, records = r.run(RunRequest(task_id="t1", seed=3, faults=(always,)))
    assert len(records) == 3 and episode.interventions == 2
    assert "budget" in episode.attempts[-1].decision.reason


def test_no_trigger_accepts_first_attempt_and_is_deterministic(tmp_path):
    _, r = runner(tmp_path / "a", RetryPolicy())
    ep1, recs = r.run(RunRequest(task_id="t2", seed=0))
    _, r2 = runner(tmp_path / "b", RetryPolicy())
    ep2, _ = r2.run(RunRequest(task_id="t2", seed=0))
    assert ep1 == ep2
    if len(recs) == 1:
        assert ep1.interventions == 0 and ep1.token_overhead == 0


class SpyPolicy(RetryPolicy):
    seen = []

    def _decide(self, evidence):
        assert_gold_free(evidence)
        SpyPolicy.seen.append(evidence.model_dump(mode="json"))
        return super()._decide(evidence)


def test_policy_never_sees_grades(tmp_path):
    _, r = runner(tmp_path, SpyPolicy())
    r.run(RunRequest(task_id="t1", seed=3, faults=(FAULT,)))
    dumped = str(SpyPolicy.seen)
    assert SpyPolicy.seen and "agent_success" not in dumped and "grader" not in dumped
