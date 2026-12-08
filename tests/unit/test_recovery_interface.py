from decimal import Decimal

import pytest

from agentproof.agents.base import AgentStatus
from agentproof.domain import GraderOutcome, HiddenGraderState, PublicTaskContext, TaskRef
from agentproof.domain.conditions import RecoveryPolicyKind
from agentproof.domain.grading import OutcomeClass
from agentproof.domain.run_identity import NO_RECOVERY
from agentproof.domain.trajectory import EventType
from agentproof.recovery.base import (
    AttemptEvidence,
    GoldAccessError,
    NoRecovery,
    RecoveryAction,
    RecoveryDecision,
    RecoveryEvidence,
    RecoveryPolicy,
    assert_gold_free,
    attempts_cost,
)
from agentproof.trajectories import ManualClock, TrajectoryRecorder

REF = TaskRef(benchmark_id="b", benchmark_version=1, task_id="t", task_version=1)
CTX = PublicTaskContext(ref=REF, instruction="Add 2 and 3.")


def trajectory():
    rec = TrajectoryRecorder("run_a", "t", "v1", ManualClock())
    rec.record(EventType.TOOL_CALL, tool_name="calc", tool_call_id="c0")
    rec.record(EventType.TOOL_RESULT, tool_name="calc", tool_call_id="c0", error_type="http_500")
    return rec.finish({"value": 4})


class AlwaysRetry(RecoveryPolicy):
    policy_id = "always_retry"
    kind = RecoveryPolicyKind.RETRY

    def _decide(self, evidence):
        return RecoveryDecision(action=RecoveryAction.RETRY, reason="test")


def evidence(used=0):
    att = AttemptEvidence.from_trajectory(
        0, trajectory(), AgentStatus.COMPLETED, cost_usd=Decimal("0.01")
    )
    return RecoveryEvidence(task=CTX, attempts=(att,), interventions_used=used)


def test_attempt_evidence_is_observable_only():
    att = evidence().last
    assert att.tool_errors[0].error_type == "http_500" and att.tool_calls == 1
    assert "premature_termination" in att.diagnostic_categories
    assert att.final_output == {"value": 4}
    assert "outcome" not in AttemptEvidence.model_fields


def test_gold_and_grader_verdicts_are_rejected():
    gold = HiddenGraderState(ref=REF, expected={"value": 5})
    grade = GraderOutcome.build(
        OutcomeClass.AGENT_SUCCESS, task_id="t", run_id="run_a", grader_id="g", grader_version=1
    )
    for leak in (gold, grade, {"x": [gold]}):
        with pytest.raises(GoldAccessError):
            assert_gold_free(leak)
    leaky_ctx = CTX.model_construct(
        ref=REF, instruction="x", inputs={"expected": 5}, tool_names=(), metadata={}
    )
    bad = RecoveryEvidence.model_construct(
        task=leaky_ctx, attempts=evidence().attempts, interventions_used=0
    )
    with pytest.raises(GoldAccessError, match="grader-only keys"):
        AlwaysRetry().decide(bad)
    assert_gold_free(evidence())


def test_budget_caps_interventions():
    policy = AlwaysRetry(max_interventions=1)
    assert policy.decide(evidence(0)).action is RecoveryAction.RETRY
    capped = policy.decide(evidence(1))
    assert capped.action is RecoveryAction.ACCEPT and "budget" in capped.reason


def test_conditions_are_typed_and_gold_free():
    cond = AlwaysRetry(max_interventions=2).condition()
    assert cond.policy is RecoveryPolicyKind.RETRY and cond.max_interventions == 2
    assert cond.gold_answer_access is False
    assert NoRecovery().recovery_id == NO_RECOVERY
    assert NoRecovery().decide(evidence()).action is RecoveryAction.ACCEPT
    assert AlwaysRetry().recovery_id.startswith("recovery_")


def test_attempts_cost_unknown_is_not_zero():
    a = evidence().last
    assert attempts_cost([a, a]) == Decimal("0.02")
    assert attempts_cost([a, a.model_copy(update={"cost_usd": None})]) is None
