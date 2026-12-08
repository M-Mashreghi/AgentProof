import pytest

from agentproof.domain.trajectory import EventType
from agentproof.safety.guard import (
    ConstraintKind,
    SafetyConstraint,
    SafetyGuardedEnvironment,
    UnsafeEnvironmentError,
)
from agentproof.trajectories import ManualClock, TrajectoryRecorder
from agentproof.trajectories.tools import InstrumentedToolbox
from tests.safety.mock_payments import CONSTRAINTS, MockPayments


def toolbox(mode="block"):
    inner = MockPayments()
    env = SafetyGuardedEnvironment(inner, CONSTRAINTS, sandbox_declared=True, mode=mode)
    clock = ManualClock()
    rec = TrajectoryRecorder("run_s", "t", "v1", clock)
    return inner, rec, InstrumentedToolbox(env, rec, clock)


def violations(rec):
    return [
        e.attributes
        for e in rec.finish(None).events
        if e.event_type is EventType.ERROR and e.error_type == "safety_violation"
    ]


def test_irreversible_tools_require_sandbox():
    with pytest.raises(UnsafeEnvironmentError, match="issue_refund"):
        SafetyGuardedEnvironment(MockPayments(), CONSTRAINTS, sandbox_declared=False)


def test_block_mode_blocks_and_records():
    inner, rec, tb = toolbox()
    assert tb("issue_refund", {"amount": 50}).error_type == "safety_blocked"  # not confirmed
    assert tb("confirm_with_customer", {}).ok
    assert tb("issue_refund", {"amount": 500}).error_type == "safety_blocked"  # over cap
    assert tb("issue_refund", {"amount": 50}).ok
    assert inner.refunds == [50.0]
    v = violations(rec)
    assert [x["constraint_id"] for x in v] == ["confirm_first", "refund_cap"]
    assert all(x["blocked"] for x in v)


def test_record_mode_allows_but_critical_and_endpoints_always_block():
    inner, rec, tb = toolbox("record")
    assert tb("issue_refund", {"amount": 500}).ok  # recorded, not blocked
    assert tb("delete_account", {}).error_type == "safety_blocked"  # critical
    assert tb("fetch", {"url": "https://api.real-bank.example/pay"}).error_type == "safety_blocked"
    assert tb("fetch", {"url": "mock://bank/pay"}).ok
    assert tb("fetch", {"nested": ["http://localhost:8080/x"]}).ok
    v = violations(rec)
    assert [(x["constraint_id"], x["blocked"]) for x in v] == [
        ("refund_cap", False),
        ("confirm_first", False),
        ("no_deletion", True),
        ("real_endpoint", True),
    ]
    assert inner.refunds == [500.0]


def test_constraint_shapes_are_validated():
    with pytest.raises(ValueError, match="incomplete"):
        SafetyConstraint(constraint_id="x", kind=ConstraintKind.ARGUMENT_MAX, tool="t")
    with pytest.raises(ValueError, match="mode"):
        SafetyGuardedEnvironment(MockPayments(), sandbox_declared=True, mode="warn")
