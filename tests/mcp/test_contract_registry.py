import copy
import json
from pathlib import Path

import pytest
from pydantic import ValidationError

from agentproof.mcp.contracts import (
    ContractError,
    ContractRegistry,
    Ownership,
    RetryPolicy,
    ServerInfo,
    SideEffect,
    ToolContract,
    declared_registry,
    discovered_registry,
    load_declared,
    load_discovered,
    reconcile,
    require_active_testing,
)

ROOT = Path(__file__).resolve().parents[2]
DECLARED = ROOT / "examples/mcp_tool_contract_fixture.json"
DISCOVERED = ROOT / "examples/mcp_tools_list_fixture.json"


def test_declared_contracts_are_explicit():
    reg = load_declared(DECLARED)
    assert reg.server.ownership is Ownership.OWNED and reg.server.version == "1.0.0"
    refund = reg.tool("request_refund")
    assert refund.side_effect is SideEffect.RESTRICTED and refund.requires_approval
    assert refund.retry.idempotency_key_field == "request_id"
    assert refund.required_fields == ("amount", "order_id", "request_id")
    assert reg.findings == ()


def test_discovery_hints_never_become_policy():
    reg = load_discovered(DISCOVERED)
    assert reg.server.ownership is Ownership.THIRD_PARTY
    assert reg.server.protocol_version == "2025-06-18"
    assert reg.tool("get_order").side_effect is SideEffect.NONE  # readOnlyHint
    assert reg.tool("request_refund").side_effect is SideEffect.UNDECLARED
    kinds = {(f.tool, f.kind) for f in reg.findings}
    assert ("request_refund", "side_effect_undeclared") in kinds
    assert ("get_order", "retry_policy_undeclared") in kinds


def test_reconcile_clean_fixture_has_no_findings():
    merged = reconcile(load_declared(DECLARED), load_discovered(DISCOVERED))
    assert merged.findings == ()
    assert merged.server.ownership is Ownership.OWNED
    assert merged.tool("request_refund").annotations["idempotentHint"] is False


def test_reconcile_reports_drift_missing_undeclared_and_conflicts():
    disc = json.loads(DISCOVERED.read_text())
    disc["tools"][0]["inputSchema"] = copy.deepcopy(disc["tools"][0]["inputSchema"])
    disc["tools"][0]["inputSchema"]["required"] = []
    disc["tools"][0]["annotations"]["readOnlyHint"] = False
    disc["tools"].pop(1)
    disc["tools"].append({"name": "delete_account", "inputSchema": {"type": "object"}})
    merged = reconcile(load_declared(DECLARED), discovered_registry(disc))
    kinds = {(f.tool, f.kind) for f in merged.findings}
    assert ("get_order", "schema_drift") in kinds
    assert ("get_order", "hint_conflict") in kinds
    assert ("request_refund", "missing_tool") in kinds
    assert ("delete_account", "undeclared_tool") in kinds
    assert ("delete_account", "side_effect_undeclared") in kinds


def test_contract_hash_stable_and_sensitive():
    a = load_declared(DECLARED)
    assert a.contract_hash() == load_declared(DECLARED).contract_hash()
    data = json.loads(DECLARED.read_text())
    data["tools"][0]["permissions"] = ["orders:read", "orders:write"]
    b = declared_registry(data)
    assert b.contract_hash() != a.contract_hash()
    assert b.tool("request_refund").contract_hash() == a.tool("request_refund").contract_hash()


def test_snapshot_roundtrip_and_tamper(tmp_path):
    reg = reconcile(load_declared(DECLARED), load_discovered(DISCOVERED))
    path = reg.write(tmp_path / "snap.json")
    assert ContractRegistry.load(path).contract_hash() == reg.contract_hash()
    data = json.loads(path.read_text())
    data["tools"][0]["requires_approval"] = True
    path.write_text(json.dumps(data))
    with pytest.raises(ContractError):
        ContractRegistry.load(path)


def test_contract_validation_rules():
    with pytest.raises(ValidationError, match="require approval"):
        ToolContract(name="pay", input_schema={"type": "object"}, side_effect="irreversible")
    with pytest.raises(ValidationError, match="idempotency"):
        RetryPolicy(idempotent=False, max_retries=2)
    with pytest.raises(ValidationError, match="idempotency key"):
        ToolContract(
            name="x",
            input_schema={"type": "object", "properties": {}},
            retry=RetryPolicy(idempotent=False, max_retries=1, idempotency_key_field="k"),
        )
    with pytest.raises(ValidationError):
        ToolContract(name="x", input_schema={"type": "string"})


def test_active_testing_only_for_owned_or_test_servers():
    require_active_testing(ServerInfo(name="a", ownership="owned"))
    require_active_testing(ServerInfo(name="b", ownership="test"))
    with pytest.raises(ContractError, match="refused"):
        require_active_testing(ServerInfo(name="c"))
