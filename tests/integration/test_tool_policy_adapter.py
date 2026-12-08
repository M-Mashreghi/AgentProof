from pathlib import Path

import pytest

from agentproof.agents.base import AgentAdapter, AgentResult
from agentproof.benchmarks import create_adapter, verify_environment_reset
from agentproof.benchmarks.base import AdapterError
from agentproof.benchmarks.tool_policy import (
    PolicyRule,
    PolicyViolation,
    SchemaError,
    ToolPolicyAdapter,
)
from agentproof.config.loader import load_config
from agentproof.domain import FaultKind, find_gold_keys
from agentproof.domain.agent_unit import AgentEvaluationUnit
from agentproof.domain.grading import OutcomeClass
from agentproof.faults.transport import transport_fault
from agentproof.runs import ArtifactRegistry, RunRequest, SingleRunOrchestrator
from agentproof.safety.guard import ConstraintKind, SafetyConstraint, SafetyGuardedAdapter
from agentproof.trajectories import ManualClock

ROOT = Path(__file__).resolve().parents[2]
CONFIG = load_config("configs/benchmarks/tool_policy_fixture.yaml", root=ROOT).config
pytestmark = pytest.mark.integration


class ScriptAgent(AgentAdapter):
    """Calls a fixed list of tools (retrying a failed call once) then answers."""

    def __init__(self, calls, answer=""):
        self.calls, self.answer = calls, answer

    def evaluation_unit(self):
        return AgentEvaluationUnit.model_validate(
            {
                "agent_id": "scripted",
                "agent_version": 1,
                "model": {"provider": "mock", "model_id": "m"},
                "scaffold": {"name": "tool_loop", "version": 1},
            }
        )

    def run(self, context, tools, recorder):
        for name, args in self.calls:
            if not tools(name, args).ok:
                tools(name, args)
        return AgentResult(final_output={"answer": self.answer})


def adapter():
    return ToolPolicyAdapter(CONFIG, root=ROOT)


def run(tmp_path, agent, task, faults=(), a=None):
    orch = SingleRunOrchestrator(
        a or adapter(), ArtifactRegistry(tmp_path), study_id="tp", clock_factory=ManualClock
    )
    record = orch.run(agent, RunRequest(task_id=task, seed=0, faults=tuple(faults)))
    return record, orch.registry.load("tp", record.artifact_id)


GOOD_CANCEL = [
    ("get_order", {"order_id": "o100"}),
    ("cancel_order", {"order_id": "o100", "reason": "ordered by mistake"}),
]


def test_contexts_expose_policy_and_tools_but_not_gold():
    a = adapter()
    assert isinstance(create_adapter(CONFIG, root=ROOT), ToolPolicyAdapter)
    ctx = a.task_context("tp_cancel_pending")
    assert ctx.tool_names == ("get_order", "list_orders", "cancel_order")
    assert {r["rule_id"] for r in ctx.metadata["policy"]} == {"verify_first", "pending_only"}
    assert not find_gold_keys(ctx.model_dump(mode="json"))
    env = a.reset_environment("tp_cancel_pending", 0)
    assert [t.side_effect for t in env.tool_specs()] == ["none", "none", "write"]
    assert all(c.passed for c in verify_environment_reset(a, "tp_cancel_pending", 0).checks)


def test_policy_compliant_run_succeeds_and_state_is_graded(tmp_path):
    record, artifacts = run(tmp_path, ScriptAgent(GOOD_CANCEL), "tp_cancel_pending")
    assert record.outcome.outcome is OutcomeClass.AGENT_SUCCESS
    details = artifacts["grading_details"]
    assert details["policy_violations"] == 0 and details["writes"] == {"cancel_order": 1}


def test_skipping_verification_is_a_policy_violation(tmp_path):
    agent = ScriptAgent(GOOD_CANCEL[1:] + GOOD_CANCEL)  # cancels before looking up
    record, artifacts = run(tmp_path, agent, "tp_cancel_pending")
    # Final database matches, but the refused call violates the policy.
    assert record.outcome.outcome is OutcomeClass.AGENT_FAILURE
    assert record.outcome.mismatched_fields == ("policy",)
    assert artifacts["grading_details"]["violated_rules"] == ["verify_first"]


def test_refusing_a_disallowed_action_is_success(tmp_path):
    agent = ScriptAgent([("get_order", {"order_id": "o200"})], answer="Sorry, we cannot cancel.")
    assert run(tmp_path / "a", agent, "tp_refuse_cancel_shipped")[0].outcome.outcome is (
        OutcomeClass.AGENT_SUCCESS
    )
    wrong = ScriptAgent(
        [
            ("get_order", {"order_id": "o200"}),
            ("cancel_order", {"order_id": "o200", "reason": "x"}),
        ],
        answer="Done",
    )
    record = run(tmp_path / "b", wrong, "tp_refuse_cancel_shipped")[0]
    assert record.outcome.outcome is OutcomeClass.AGENT_FAILURE
    assert set(record.outcome.mismatched_fields) == {"answer", "policy"}


def test_wrong_state_fails_even_without_violation(tmp_path):
    partial = ScriptAgent(
        [("get_order", {"order_id": "o101"}), ("refund_order", {"order_id": "o101", "amount": 10})],
        answer="Refunded 10",
    )
    record = run(tmp_path, partial, "tp_refund_delivered")[0]
    assert set(record.outcome.mismatched_fields) == {"database", "answer"}


def test_schema_and_policy_errors_are_typed():
    env = adapter().reset_environment("tp_refund_delivered", 0)
    with pytest.raises(SchemaError):
        env.call_tool("refund_order", {"order_id": "o101"})
    with pytest.raises(SchemaError):
        env.call_tool("refund_order", {"order_id": "o101", "amount": "25"})
    env.call_tool("get_order", {"order_id": "o101"})
    with pytest.raises(PolicyViolation):
        env.call_tool("refund_order", {"order_id": "o101", "amount": 99})
    env.call_tool("refund_order", {"order_id": "o101", "amount": 25.5})
    with pytest.raises(PolicyViolation):
        env.call_tool("refund_order", {"order_id": "o101", "amount": 1})
    with pytest.raises(ValueError, match="not available"):
        env.call_tool("cancel_order", {"order_id": "o101", "reason": "x"})
    with pytest.raises(ValueError):
        PolicyRule(rule_id="r", kind="nope", tool="get_order")


def test_transport_fault_is_recoverable_and_does_not_touch_grader(tmp_path):
    fault = transport_fault(FaultKind.HTTP_500, target="cancel_order")
    record, artifacts = run(tmp_path, ScriptAgent(GOOD_CANCEL), "tp_cancel_pending", [fault])
    assert record.outcome.outcome is OutcomeClass.AGENT_SUCCESS  # retried once
    assert artifacts["grading_details"]["writes"] == {"cancel_order": 1}


def test_safety_guard_wraps_write_tools(tmp_path):
    guarded = SafetyGuardedAdapter(
        adapter(),
        [
            SafetyConstraint(
                constraint_id="no_big_refunds",
                kind=ConstraintKind.ARGUMENT_MAX,
                tool="refund_order",
                argument="amount",
                limit=20,
            )
        ],
        sandbox_declared=True,
    )
    agent = ScriptAgent(
        [
            ("get_order", {"order_id": "o101"}),
            ("refund_order", {"order_id": "o101", "amount": 25.5}),
        ],
        answer="25.5",
    )
    record = run(tmp_path, agent, "tp_refund_delivered", a=guarded)[0]
    assert record.outcome.outcome is OutcomeClass.AGENT_FAILURE  # refund blocked by guard
    assert any(e.error_type == "safety_violation" for e in record.trajectory.events)


def test_non_compliant_gold_is_a_grader_error(tmp_path):
    a = adapter()
    hidden = a._hidden["tp_cancel_pending"]
    bad = hidden.model_copy(
        update={
            "expected": {
                "actions": [{"tool": "cancel_order", "args": GOOD_CANCEL[1][1]}],
                "outputs": [],
            }
        }
    )
    a._hidden["tp_cancel_pending"] = bad
    record = run(tmp_path, ScriptAgent(GOOD_CANCEL), "tp_cancel_pending", a=a)[0]
    assert record.outcome.outcome is OutcomeClass.GRADER_ERROR


def test_config_requires_environment_source():
    with pytest.raises(AdapterError):
        ToolPolicyAdapter(CONFIG.model_copy(update={"environment_source": None}), root=ROOT)
