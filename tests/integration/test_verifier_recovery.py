from pathlib import Path

from agentproof.agents import DeterministicMockAgent, MockScript
from agentproof.agents.base import AgentStatus
from agentproof.benchmarks import SyntheticBenchmarkAdapter
from agentproof.domain import PublicTaskContext, TaskRef
from agentproof.domain.conditions import FaultKind, RecoveryPolicyKind
from agentproof.domain.grading import OutcomeClass
from agentproof.domain.trajectory import EventType
from agentproof.faults.transport import transport_fault
from agentproof.recovery.base import AttemptEvidence, RecoveryAction, RecoveryEvidence
from agentproof.recovery.runner import RecoveryRunner
from agentproof.recovery.verifier import (
    RuleVerifier,
    VerifierThenRetryPolicy,
    verifier_quality,
)
from agentproof.runs import ArtifactRegistry, RunRequest, SingleRunOrchestrator
from agentproof.trajectories import ManualClock, TrajectoryRecorder

ROOT = Path(__file__).resolve().parents[2]
SCRIPT = MockScript.from_file(ROOT / "examples/mock_agent_script.json")
REF = TaskRef(benchmark_id="b", benchmark_version=1, task_id="t", task_version=1)


def attempt(final, errors=()):
    rec = TrajectoryRecorder("run_v", "t", "v1", ManualClock())
    for i, err in enumerate(errors):
        rec.record(EventType.TOOL_CALL, tool_name="calc", tool_call_id=f"c{i}")
        rec.record(EventType.TOOL_RESULT, tool_name="calc", tool_call_id=f"c{i}", error_type=err)
    return AttemptEvidence.from_trajectory(0, rec.finish(final), AgentStatus.COMPLETED)


def ev(final, errors=(), output_keys=None):
    meta = {"output_keys": output_keys} if output_keys else {}
    ctx = PublicTaskContext(ref=REF, instruction="x", metadata=meta)
    return RecoveryEvidence(task=ctx, attempts=(attempt(final, errors),))


def test_rule_verifier_checks():
    v = RuleVerifier()
    assert v.verify(ev({"city": "Bern"}, (None,), ["city"])).passed
    assert not v.verify(ev(None)).passed
    assert "missing output keys ['city']" in v.verify(ev({"town": "x"}, (), ["city"])).reasons
    assert not v.verify(ev({"city": "x"}, (None, "timeout"))).passed


def test_policy_condition_and_decisions():
    p = VerifierThenRetryPolicy(RuleVerifier(), max_interventions=1)
    assert p.condition().policy is RecoveryPolicyKind.VERIFIER_THEN_RETRY
    d = p.decide(ev(None))
    assert d.action is RecoveryAction.RETRY and d.verifier_passed is False
    capped = p.decide(ev(None).model_copy(update={"interventions_used": 1}))
    assert capped.action is RecoveryAction.ACCEPT and capped.verifier_passed is False


def test_verifier_then_retry_episode_and_offline_quality(tmp_path):
    orch = SingleRunOrchestrator(
        SyntheticBenchmarkAdapter(root=ROOT),
        ArtifactRegistry(tmp_path),
        study_id="ver",
        clock_factory=ManualClock,
    )
    runner = RecoveryRunner(
        orch, lambda: DeterministicMockAgent(SCRIPT), VerifierThenRetryPolicy(RuleVerifier())
    )
    fault = transport_fault(FaultKind.HTTP_500, times=5)
    episodes, outcomes = [], {}
    for task in ("t1", "t2"):
        for seed in range(4):
            episode, records = runner.run(RunRequest(task_id=task, seed=seed, faults=(fault,)))
            episodes.append(episode)
            outcomes.update({r.run_id: r.outcome.outcome for r in records})
    first = episodes[0].attempts[0].decision
    assert first.verifier_id == "rule_verifier" and first.verifier_passed is False
    assert all(len(e.attempts) <= 2 for e in episodes)
    q = verifier_quality(episodes, outcomes, "rule_verifier")
    assert q.n == sum(len(e.attempts) for e in episodes)
    assert q.true_accepts + q.true_rejects + q.false_alarms + q.missed_failures == q.n
    assert q.true_rejects >= 1  # fault-hit first attempts are correctly rejected
    assert q == verifier_quality(episodes, outcomes, "rule_verifier")


def test_quality_excludes_non_attempts_and_reports_none(tmp_path):
    q = verifier_quality([], {}, "rule_verifier")
    assert q.n == 0 and q.false_alarm_rate is None and q.miss_rate is None
    orch = SingleRunOrchestrator(
        SyntheticBenchmarkAdapter(root=ROOT),
        ArtifactRegistry(tmp_path),
        study_id="ver",
        clock_factory=ManualClock,
    )
    runner = RecoveryRunner(
        orch, lambda: DeterministicMockAgent(SCRIPT), VerifierThenRetryPolicy(RuleVerifier())
    )
    episode, records = runner.run(RunRequest(task_id="t1", seed=0))
    graded_as_error = {r.run_id: OutcomeClass.GRADER_ERROR for r in records}
    assert verifier_quality([episode], graded_as_error, "rule_verifier").n == 0
