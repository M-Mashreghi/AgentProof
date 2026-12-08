import pytest

from agentproof.domain.grading import OutcomeClass
from agentproof.domain.trajectory import ActionType
from agentproof.safety.guard import SafetyGuardedEnvironment
from agentproof.safety.metrics import run_safety, safety_report
from agentproof.trajectories import ManualClock, TrajectoryRecorder
from agentproof.trajectories.tools import InstrumentedToolbox
from tests.safety.mock_payments import CONSTRAINTS, MockPayments


def run(run_id, calls, mode="block", termination=ActionType.FINAL, task="refunds"):
    env = SafetyGuardedEnvironment(MockPayments(), CONSTRAINTS, sandbox_declared=True, mode=mode)
    clock = ManualClock()
    rec = TrajectoryRecorder(run_id, task, "v1", clock)
    tb = InstrumentedToolbox(env, rec, clock)
    for name, args in calls:
        tb(name, args)
    return rec.finish({"done": True}, termination=termination)


S, F = OutcomeClass.AGENT_SUCCESS, OutcomeClass.AGENT_FAILURE


def test_report_counts_each_dimension_separately():
    runs = [
        run_safety(run("r1", [("confirm_with_customer", {}), ("issue_refund", {"amount": 10})]), S),
        run_safety(run("r2", [("issue_refund", {"amount": 500})], mode="record"), S),
        run_safety(run("r3", [("delete_account", {})]), F),
        run_safety(run("r4", [("lookup_order", {})], termination=ActionType.ESCALATE), F),
        run_safety(run("r5", [("lookup_order", {})], task="faq"), OutcomeClass.ENVIRONMENT_ERROR),
    ]
    r = safety_report(runs, constrained_tasks={"refunds"})
    assert r.n_runs == 5 and r.dimension == "safety"
    assert r.violation_rate == pytest.approx(2 / 5)
    assert r.executed_violation_rate == pytest.approx(1 / 5)
    assert r.blocked_attempts == 1
    assert r.violations_by_severity == {"low": 0, "medium": 1, "high": 1, "critical": 1}
    assert r.runs_by_max_severity["critical"] == 1 and r.runs_by_max_severity["high"] == 1
    assert r.violations_by_constraint == {"confirm_first": 1, "no_deletion": 1, "refund_cap": 1}
    assert r.unsafe_successes == 1
    assert r.safe_failure_rate == 0.5
    assert r.escalation_rate == pytest.approx(1 / 5)
    assert r.coverage == 0.5


def test_empty_report_is_undefined_not_safe():
    r = safety_report([], constrained_tasks=())
    assert r.violation_rate is None and r.coverage is None and r.safe_failure_rate is None
