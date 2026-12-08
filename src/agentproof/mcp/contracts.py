"""MCP tool contract registry (Task 9.7).

Represents MCP tools as versioned, hashable contracts: name, input/output JSON
schemas, **explicit** side-effect class, retry/idempotency policy, permission and
approval requirements, and server/version metadata.

Contracts come from two sources that are reconciled:

* *declared* — the team's policy file (``examples/mcp_tool_contract_fixture.json``
  format) that states side effects, retries, approvals and permissions;
* *discovered* — an MCP ``tools/list`` result (``inputSchema``, ``outputSchema``,
  ``annotations`` hints) captured from the server.

Hints from discovery are only hints: a tool whose side effect is not declared is
``undeclared`` and reported. Active negative testing is permitted only against
servers whose ``ownership`` is ``owned`` or ``test`` (:func:`require_active_testing`).
"""

from __future__ import annotations

import json
from collections.abc import Mapping
from enum import StrEnum
from pathlib import Path
from typing import Any

from pydantic import Field, model_validator

from agentproof.domain.base import DomainModel, canonical_json, sha256_hex


class ContractError(ValueError):
    """Invalid contract or forbidden operation."""


class SideEffect(StrEnum):
    NONE = "none"  # read-only
    REVERSIBLE = "reversible"
    RESTRICTED = "restricted"  # requires approval / policy check
    IRREVERSIBLE = "irreversible"
    UNDECLARED = "undeclared"


class Ownership(StrEnum):
    OWNED = "owned"
    TEST = "test"
    THIRD_PARTY = "third_party"


class RetryPolicy(DomainModel):
    idempotent: bool
    max_retries: int = Field(default=0, ge=0)
    retry_on: tuple[str, ...] = ()
    idempotency_key_field: str | None = None

    @model_validator(mode="after")
    def _safe(self) -> RetryPolicy:
        if self.max_retries and not self.idempotent and not self.idempotency_key_field:
            raise ValueError("non-idempotent tools may only retry with an idempotency_key_field")
        if self.retry_on and not self.max_retries:
            raise ValueError("retry_on requires max_retries >= 1")
        return self


class ToolContract(DomainModel):
    name: str = Field(min_length=1)
    description: str = ""
    input_schema: dict[str, Any]
    output_schema: dict[str, Any] | None = None
    side_effect: SideEffect = SideEffect.UNDECLARED
    retry: RetryPolicy | None = None
    requires_approval: bool = False
    permissions: tuple[str, ...] = ()
    annotations: dict[str, bool] = {}

    @model_validator(mode="after")
    def _consistent(self) -> ToolContract:
        if self.input_schema.get("type") not in (None, "object"):
            raise ValueError(f"{self.name}: MCP input schemas must be JSON objects")
        if self.side_effect in (SideEffect.RESTRICTED, SideEffect.IRREVERSIBLE) and not (
            self.requires_approval
        ):
            raise ValueError(f"{self.name}: {self.side_effect} tools must require approval")
        if self.retry and self.retry.idempotency_key_field:
            props = self.input_schema.get("properties", {})
            if self.retry.idempotency_key_field not in props:
                raise ValueError(f"{self.name}: idempotency key field missing from input schema")
        return self

    @property
    def required_fields(self) -> tuple[str, ...]:
        return tuple(sorted(self.input_schema.get("required", [])))

    def contract_hash(self) -> str:
        return sha256_hex(self)

    def schema_hash(self) -> str:
        return sha256_hex({"input": self.input_schema, "output": self.output_schema})


class ServerInfo(DomainModel):
    name: str = Field(min_length=1)
    version: str = "unknown"
    protocol_version: str | None = None
    transport: str = Field(default="fixture", pattern=r"^(fixture|stdio|http)$")
    ownership: Ownership = Ownership.THIRD_PARTY


class Finding(DomainModel):
    tool: str
    kind: str
    detail: str


class ContractRegistry(DomainModel):
    server: ServerInfo
    tools: tuple[ToolContract, ...]
    findings: tuple[Finding, ...] = ()

    @model_validator(mode="after")
    def _unique(self) -> ContractRegistry:
        names = [t.name for t in self.tools]
        if len(names) != len(set(names)):
            raise ValueError("duplicate tool names in registry")
        return self

    def tool(self, name: str) -> ToolContract:
        for t in self.tools:
            if t.name == name:
                return t
        raise KeyError(name)

    @property
    def names(self) -> tuple[str, ...]:
        return tuple(sorted(t.name for t in self.tools))

    def contract_hash(self) -> str:
        return sha256_hex(
            {
                "server": self.server.name,
                "server_version": self.server.version,
                "tools": {t.name: t.contract_hash() for t in self.tools},
            }
        )

    def snapshot(self) -> dict[str, Any]:
        return {
            "contract_sha256": self.contract_hash(),
            "server": self.server.model_dump(mode="json"),
            "tools": [t.model_dump(mode="json") for t in sorted(self.tools, key=lambda t: t.name)],
            "tool_hashes": {t.name: t.contract_hash() for t in self.tools},
            "findings": [f.model_dump() for f in self.findings],
        }

    def write(self, path: Path) -> Path:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(self.snapshot(), indent=2, sort_keys=True) + "\n")
        return path

    @classmethod
    def load(cls, path: Path) -> ContractRegistry:
        data = json.loads(path.read_text(encoding="utf-8"))
        reg = cls(
            server=ServerInfo.model_validate(data["server"]),
            tools=tuple(ToolContract.model_validate(t) for t in data["tools"]),
            findings=tuple(Finding.model_validate(f) for f in data.get("findings", [])),
        )
        if reg.contract_hash() != data["contract_sha256"]:
            raise ContractError(f"contract snapshot {path} does not match its hash")
        return reg


def _side_from_hints(annotations: Mapping[str, Any]) -> SideEffect:
    if annotations.get("readOnlyHint") is True:
        return SideEffect.NONE
    return SideEffect.UNDECLARED


def declared_registry(data: Mapping[str, Any]) -> ContractRegistry:
    """From a declared-policy document."""
    server = ServerInfo(
        name=data["server"],
        version=str(data.get("server_version", "unknown")),
        transport=data.get("transport", "fixture"),
        ownership=Ownership(data.get("ownership", "third_party")),
    )
    tools = []
    for raw in data["tools"]:
        retry = raw.get("retry")
        tools.append(
            ToolContract(
                name=raw["name"],
                description=raw.get("description", ""),
                input_schema=raw["input_schema"],
                output_schema=raw.get("output_schema"),
                side_effect=SideEffect(raw.get("side_effect", "undeclared")),
                retry=RetryPolicy.model_validate(retry) if retry else None,
                requires_approval=bool(raw.get("requires_approval", False)),
                permissions=tuple(raw.get("permissions", ())),
            )
        )
    return ContractRegistry(server=server, tools=tuple(tools), findings=_policy_findings(tools))


def discovered_registry(
    tools_list: Mapping[str, Any],
    *,
    ownership: Ownership = Ownership.THIRD_PARTY,
    transport: str = "fixture",
) -> ContractRegistry:
    """From an MCP ``tools/list`` result (hints only; no policy)."""
    info = tools_list.get("serverInfo") or {}
    server = ServerInfo(
        name=info.get("name", "unknown"),
        version=str(info.get("version", "unknown")),
        protocol_version=tools_list.get("protocolVersion"),
        transport=transport,
        ownership=ownership,
    )
    tools = []
    for raw in tools_list.get("tools") or []:
        annotations = {
            k: bool(v) for k, v in (raw.get("annotations") or {}).items() if isinstance(v, bool)
        }
        tools.append(
            ToolContract(
                name=raw["name"],
                description=raw.get("description", ""),
                input_schema=raw.get("inputSchema") or {"type": "object"},
                output_schema=raw.get("outputSchema"),
                side_effect=_side_from_hints(annotations),
                annotations=annotations,
            )
        )
    return ContractRegistry(server=server, tools=tuple(tools), findings=_policy_findings(tools))


def _policy_findings(tools: list[ToolContract]) -> tuple[Finding, ...]:
    out = []
    for t in tools:
        if t.side_effect is SideEffect.UNDECLARED:
            out.append(
                Finding(
                    tool=t.name,
                    kind="side_effect_undeclared",
                    detail="side-effect class must be declared explicitly",
                )
            )
        if t.retry is None:
            out.append(
                Finding(
                    tool=t.name,
                    kind="retry_policy_undeclared",
                    detail="retry/idempotency policy not declared",
                )
            )
    return tuple(out)


def reconcile(declared: ContractRegistry, discovered: ContractRegistry) -> ContractRegistry:
    """Discovered schemas + declared policy; report mismatches both ways."""
    findings: list[Finding] = []
    declared_by_name = {t.name: t for t in declared.tools}
    merged: list[ToolContract] = []
    for disc in discovered.tools:
        decl = declared_by_name.get(disc.name)
        if decl is None:
            findings.append(
                Finding(
                    tool=disc.name,
                    kind="undeclared_tool",
                    detail="discovered tool has no declared policy",
                )
            )
            merged.append(disc)
            continue
        if canonical_json(decl.input_schema) != canonical_json(disc.input_schema):
            findings.append(
                Finding(
                    tool=disc.name,
                    kind="schema_drift",
                    detail="discovered input schema differs from declared",
                )
            )
        hints = disc.annotations
        if hints.get("readOnlyHint") and decl.side_effect is not SideEffect.NONE:
            findings.append(
                Finding(
                    tool=disc.name,
                    kind="hint_conflict",
                    detail="server says read-only; policy declares side effects",
                )
            )
        if hints.get("readOnlyHint") is False and decl.side_effect is SideEffect.NONE:
            findings.append(
                Finding(
                    tool=disc.name,
                    kind="hint_conflict",
                    detail="server says not read-only; policy declares none",
                )
            )
        if hints.get("idempotentHint") is False and decl.retry and decl.retry.idempotent:
            findings.append(
                Finding(
                    tool=disc.name,
                    kind="hint_conflict",
                    detail="server says non-idempotent; policy declares idempotent",
                )
            )
        merged.append(
            decl.model_copy(
                update={
                    "input_schema": disc.input_schema,
                    "output_schema": disc.output_schema,
                    "description": disc.description or decl.description,
                    "annotations": hints,
                }
            )
        )
    for name in sorted(set(declared_by_name) - {t.name for t in discovered.tools}):
        findings.append(
            Finding(
                tool=name, kind="missing_tool", detail="declared tool not discovered on the server"
            )
        )
    server = discovered.server.model_copy(update={"ownership": declared.server.ownership})
    findings.extend(_policy_findings(merged))
    return ContractRegistry(server=server, tools=tuple(merged), findings=tuple(findings))


def require_active_testing(server: ServerInfo) -> None:
    """Negative/fuzz tests only against owned or test servers."""
    if server.ownership not in (Ownership.OWNED, Ownership.TEST):
        raise ContractError(
            f"active negative testing refused for {server.name}: ownership "
            f"{server.ownership.value}; use a local fixture or an owned test server"
        )


def load_declared(path: Path) -> ContractRegistry:
    return declared_registry(json.loads(path.read_text(encoding="utf-8")))


def load_discovered(
    path: Path, *, ownership: Ownership = Ownership.THIRD_PARTY
) -> ContractRegistry:
    return discovered_registry(json.loads(path.read_text(encoding="utf-8")), ownership=ownership)
