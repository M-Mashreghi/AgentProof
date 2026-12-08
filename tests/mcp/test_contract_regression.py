import json
from pathlib import Path

import pytest

from agentproof.gates.diff import paired_diff
from agentproof.gates.policy import GatePolicy, GateRule, GateStatus, evaluate_gate
from agentproof.mcp.contracts import ContractError, declared_registry, load_declared
from agentproof.mcp.regression import (
    FixtureMCPServer,
    compare_contracts,
    negative_cases,
    run_contract_tests,
)
from agentproof.mcp.schema import example_value, validate

ROOT = Path(__file__).resolve().parents[2]
DECLARED = ROOT / "examples/mcp_tool_contract_fixture.json"
_approvals = iter(range(1000))


def handlers():
    counter = {"n": 0}

    def refund(args):
        counter["n"] += 1
        return {"approval_id": f"APR-{counter['n']}"}

    return {"get_order": lambda args: {"status": "in_transit"}, "request_refund": refund}


def registry():
    return load_declared(DECLARED)


def mutated(fn):
    data = json.loads(DECLARED.read_text())
    fn(data)
    return declared_registry(data)


def test_schema_validator_subset():
    schema = registry().tool("request_refund").input_schema
    assert validate(example_value(schema), schema) == []
    errors = validate({"order_id": "", "amount": -1, "x": 1}, schema)
    assert any("required" in e for e in errors) and any("unknown" in e for e in errors)
    assert any("minimum" in e for e in errors) and any("shorter" in e for e in errors)
    assert validate(True, {"type": "number"}) != []


def test_negative_cases_are_deterministic_and_cover_kinds():
    tool = registry().tool("request_refund")
    cases = negative_cases(tool)
    assert [c.model_dump() for c in cases] == [c.model_dump() for c in negative_cases(tool)]
    ids = {c.case_id.split(":", 1)[1].split(":")[0] for c in cases}
    assert {"valid", "missing", "wrong_type", "above_max", "below_min", "unknown_field"} <= ids
    get_order = {c.case_id: c for c in negative_cases(registry().tool("get_order"))}
    assert get_order["get_order:max_length_ok:order_id"].expect == "accept"
    assert get_order["get_order:too_long:order_id"].expect == "reject"


def test_healthy_fixture_server_passes():
    reg = registry()
    report = run_contract_tests(reg, FixtureMCPServer(reg, handlers()))
    assert report.failures == () and report.cases_run > 10
    assert report.gate_values()["mcp_contract_blocking_failures"] == 0


def test_regressed_server_detected():
    reg = registry()
    server = FixtureMCPServer(
        reg, handlers(), skip_validation=("request_refund",), malformed_output=("get_order",)
    )
    report = run_contract_tests(reg, server)
    checks = {(f.tool, f.check, f.blocking) for f in report.failures}
    assert ("request_refund", "accepted_invalid_input", True) in checks
    assert ("get_order", "output_unparseable", True) in checks


def test_missing_tool_and_timeout():
    reg = registry()
    server = FixtureMCPServer(
        reg, handlers(), hidden_tools=("request_refund",), latency_s={"get_order": 5.0}
    )
    report = run_contract_tests(reg, server, timeout_s=1.0)
    checks = {(f.tool, f.check) for f in report.failures}
    assert ("request_refund", "discovery") in checks
    timeout = next(f for f in report.failures if f.check == "timeout")
    assert timeout.tool == "get_order" and not timeout.blocking  # declared idempotent retry
    assert "safe" in timeout.detail


def test_retry_safety_with_idempotency_key():
    reg = registry()
    server = FixtureMCPServer(reg, handlers())
    run_contract_tests(reg, server)
    probes = [a for n, a in server.calls if a.get("request_id") == "agentproof-retry-probe"]
    assert len(probes) == 2  # second call served from the idempotency cache


def test_retry_not_idempotent_detected():
    reg = registry()

    class Leaky(FixtureMCPServer):
        def call_tool(self, name, arguments, timeout_s):
            arguments = {k: v for k, v in arguments.items() if k != "request_id"} | {
                "request_id": str(next(_approvals))
            }
            return super().call_tool(name, arguments, timeout_s)

    report = run_contract_tests(reg, Leaky(reg, handlers()))
    assert any(f.check == "retry_not_idempotent" for f in report.failures)


def test_third_party_server_refused():
    data = json.loads(DECLARED.read_text())
    data["ownership"] = "third_party"
    reg = declared_registry(data)
    server = FixtureMCPServer(reg, handlers())
    with pytest.raises(ContractError):
        run_contract_tests(reg, server)
    assert server.calls == []


@pytest.mark.parametrize(
    "mutate, kind, severity",
    [
        (lambda d: d["tools"].pop(0), "tool_removed", "block"),
        (
            lambda d: (
                d["tools"][0]["input_schema"]["required"].append("x")
                or d["tools"][0]["input_schema"]["properties"].update(x={"type": "string"})
            ),
            "required_field_added",
            "block",
        ),
        (
            lambda d: d["tools"][1]["input_schema"]["properties"]["amount"].update(type="string"),
            "type_changed",
            "block",
        ),
        (
            lambda d: d["tools"][0].update(side_effect="reversible", requires_approval=False),
            "side_effect_escalated",
            "block",
        ),
        (
            lambda d: d["tools"][1].update(requires_approval=False, side_effect="reversible"),
            "approval_dropped",
            "block",
        ),
        (lambda d: d["tools"][0].update(retry=None), "retry_policy_dropped", "block"),
        (
            lambda d: d["tools"][1]["input_schema"]["properties"]["amount"].update(maximum=10),
            "bound_tightened",
            "block",
        ),
        (
            lambda d: d["tools"][0]["permissions"].append("orders:write"),
            "permissions_expanded",
            "warn",
        ),
        (lambda d: d.update(server_version="1.1.0"), "server_version_changed", "warn"),
        (
            lambda d: d["tools"].append({"name": "wipe", "input_schema": {"type": "object"}}),
            "tool_added",
            "block",
        ),
    ],
)
def test_contract_regressions(mutate, kind, severity):
    changes = compare_contracts(registry(), mutated(mutate))
    assert (kind, severity) in {(c.kind, c.severity) for c in changes}


def test_no_changes_for_identical_contracts():
    assert compare_contracts(registry(), registry()) == []


def test_blocking_contract_failures_feed_release_gate():
    import sys

    sys.path.insert(0, str(ROOT / "tests/gates"))
    from gate_fixtures import S, side

    reg = registry()
    report = run_contract_tests(
        reg,
        FixtureMCPServer(reg, handlers()),
        baseline=mutated(lambda d: d["tools"][1]["input_schema"]["required"].remove("request_id")),
    )
    assert report.gate_values()["mcp_contract_blocking_failures"] == 1
    policy = GatePolicy(
        gate_id="mcp",
        version=1,
        rules=(GateRule(metric="mcp_contract_blocking_failures", severity="block", max=0),),
    )
    diff = paired_diff(side("b", {("t1", "clean"): [S]}), side("c", {("t1", "clean"): [S]}))
    decision = evaluate_gate(policy, diff, extra_values=report.gate_values())
    assert decision.status is GateStatus.BLOCK
