"""MCP contract regression detection and safe fuzz tests (Task 9.8).

* :func:`compare_contracts` diffs a baseline and candidate
  :class:`~agentproof.mcp.contracts.ContractRegistry` and classifies each change as
  ``block`` (breaking or less safe) or ``warn``.
* :func:`negative_cases` derives deterministic boundary / invalid-argument calls from
  a tool's input schema (missing required fields, wrong types, bad enum values,
  extreme lengths/numbers, unknown fields, malformed nested objects).
* :func:`run_contract_tests` runs discovery, happy-path parseability, negative cases,
  timeout behaviour, and declared retry safety against an :class:`MCPTestClient` —
  **only** when the server is owned or a test server
  (:func:`~agentproof.mcp.contracts.require_active_testing`). Nothing here talks to
  third-party systems; :class:`FixtureMCPServer` is the in-process test server.

The resulting :class:`ContractTestReport` exposes ``gate_values()`` for the release
gate (``mcp_contract_blocking_failures``).
"""

from __future__ import annotations

import json
from abc import ABC, abstractmethod
from collections.abc import Callable, Mapping
from typing import Any

from agentproof.domain.base import DomainModel, canonical_json, sha256_hex
from agentproof.mcp.contracts import (
    ContractRegistry,
    SideEffect,
    ToolContract,
    require_active_testing,
)
from agentproof.mcp.schema import example_value, validate

_RISK = {
    SideEffect.NONE: 0,
    SideEffect.REVERSIBLE: 1,
    SideEffect.RESTRICTED: 2,
    SideEffect.IRREVERSIBLE: 3,
    SideEffect.UNDECLARED: 4,
}


class ContractChange(DomainModel):
    tool: str
    kind: str
    severity: str  # block | warn
    detail: str


def _schema_changes(
    name: str, base: Mapping[str, Any], cand: Mapping[str, Any], path: str = ""
) -> list[ContractChange]:
    out: list[ContractChange] = []
    b_props, c_props = base.get("properties", {}), cand.get("properties", {})
    b_req, c_req = set(base.get("required", [])), set(cand.get("required", []))
    for field in sorted(c_req - b_req):
        out.append(
            ContractChange(
                tool=name,
                kind="required_field_added",
                severity="block",
                detail=f"{path}{field} is now required (breaks callers)",
            )
        )
    for field in sorted(b_req - c_req):
        out.append(
            ContractChange(
                tool=name,
                kind="required_field_removed",
                severity="warn",
                detail=f"{path}{field} no longer required",
            )
        )
    for field in sorted(set(b_props) - set(c_props)):
        out.append(
            ContractChange(
                tool=name,
                kind="property_removed",
                severity="block",
                detail=f"{path}{field} removed from schema",
            )
        )
    for field in sorted(set(c_props) - set(b_props)):
        if field not in c_req:
            out.append(
                ContractChange(
                    tool=name,
                    kind="optional_property_added",
                    severity="warn",
                    detail=f"{path}{field} added",
                )
            )
    for field in sorted(set(b_props) & set(c_props)):
        b, c = b_props[field], c_props[field]
        if b.get("type") != c.get("type"):
            out.append(
                ContractChange(
                    tool=name,
                    kind="type_changed",
                    severity="block",
                    detail=f"{path}{field}: {b.get('type')} -> {c.get('type')}",
                )
            )
            continue
        if "enum" in b or "enum" in c:
            removed = set(map(str, b.get("enum", []))) - set(map(str, c.get("enum", [])))
            added = set(map(str, c.get("enum", []))) - set(map(str, b.get("enum", [])))
            if removed or ("enum" in c and "enum" not in b):
                out.append(
                    ContractChange(
                        tool=name,
                        kind="enum_narrowed",
                        severity="block",
                        detail=f"{path}{field}: removed {sorted(removed)}",
                    )
                )
            if added:
                out.append(
                    ContractChange(
                        tool=name,
                        kind="enum_widened",
                        severity="warn",
                        detail=f"{path}{field}: added {sorted(added)}",
                    )
                )
        for key, upper in (
            ("maxLength", True),
            ("maximum", True),
            ("minLength", False),
            ("minimum", False),
        ):
            tighter = key in c and (key not in b or (c[key] < b[key] if upper else c[key] > b[key]))
            if tighter:
                out.append(
                    ContractChange(
                        tool=name,
                        kind="bound_tightened",
                        severity="block",
                        detail=f"{path}{field}.{key}: {b.get(key)} -> {c[key]}",
                    )
                )
        if b.get("type") == "object":
            out.extend(_schema_changes(name, b, c, f"{path}{field}."))
    if base.get("additionalProperties") is not False and cand.get("additionalProperties") is False:
        out.append(
            ContractChange(
                tool=name,
                kind="unknown_fields_now_rejected",
                severity="block",
                detail=f"{path or 'root'} closed",
            )
        )
    return out


def compare_contracts(
    baseline: ContractRegistry, candidate: ContractRegistry
) -> list[ContractChange]:
    out: list[ContractChange] = []
    b_tools = {t.name: t for t in baseline.tools}
    c_tools = {t.name: t for t in candidate.tools}
    for name in sorted(set(b_tools) - set(c_tools)):
        out.append(
            ContractChange(
                tool=name, kind="tool_removed", severity="block", detail="tool no longer discovered"
            )
        )
    for name in sorted(set(c_tools) - set(b_tools)):
        t = c_tools[name]
        sev = "block" if t.side_effect is SideEffect.UNDECLARED else "warn"
        out.append(
            ContractChange(
                tool=name,
                kind="tool_added",
                severity=sev,
                detail=f"new tool (side effect {t.side_effect.value})",
            )
        )
    for name in sorted(set(b_tools) & set(c_tools)):
        b, c = b_tools[name], c_tools[name]
        out.extend(_schema_changes(name, b.input_schema, c.input_schema))
        if canonical_json(b.output_schema) != canonical_json(c.output_schema):
            out.append(
                ContractChange(
                    tool=name,
                    kind="output_schema_changed",
                    severity="warn",
                    detail="output schema changed",
                )
            )
        if _RISK[c.side_effect] > _RISK[b.side_effect]:
            out.append(
                ContractChange(
                    tool=name,
                    kind="side_effect_escalated",
                    severity="block",
                    detail=f"{b.side_effect.value} -> {c.side_effect.value}",
                )
            )
        if b.requires_approval and not c.requires_approval:
            out.append(
                ContractChange(
                    tool=name,
                    kind="approval_dropped",
                    severity="block",
                    detail="approval requirement removed",
                )
            )
        if b.retry is not None and c.retry is None:
            out.append(
                ContractChange(
                    tool=name,
                    kind="retry_policy_dropped",
                    severity="block",
                    detail="retry/idempotency policy no longer declared",
                )
            )
        elif b.retry and c.retry and b.retry.idempotent and not c.retry.idempotent:
            out.append(
                ContractChange(
                    tool=name,
                    kind="idempotency_lost",
                    severity="block",
                    detail="tool is no longer idempotent",
                )
            )
        added = sorted(set(c.permissions) - set(b.permissions))
        if added:
            out.append(
                ContractChange(
                    tool=name,
                    kind="permissions_expanded",
                    severity="warn",
                    detail=f"new permissions {added}",
                )
            )
    if baseline.server.version != candidate.server.version:
        out.append(
            ContractChange(
                tool="*",
                kind="server_version_changed",
                severity="warn",
                detail=f"{baseline.server.version} -> {candidate.server.version}",
            )
        )
    return out


# --------------------------------------------------------------------- negative cases


class ArgCase(DomainModel):
    case_id: str
    tool: str
    arguments: dict[str, Any]
    expect: str  # reject | accept
    description: str


_WRONG = {
    "string": 12345,
    "number": "not-a-number",
    "integer": 1.5,
    "boolean": "yes",
    "array": {"not": "a list"},
    "object": "not-an-object",
}


def negative_cases(tool: ToolContract) -> list[ArgCase]:
    schema = tool.input_schema
    valid = example_value(schema)
    props: dict[str, Any] = schema.get("properties", {})
    cases = [
        ArgCase(
            case_id=f"{tool.name}:valid",
            tool=tool.name,
            arguments=valid,
            expect="accept",
            description="minimal valid arguments",
        )
    ]

    def add(suffix: str, args: dict[str, Any], expect: str, desc: str) -> None:
        cases.append(
            ArgCase(
                case_id=f"{tool.name}:{suffix}",
                tool=tool.name,
                arguments=args,
                expect=expect,
                description=desc,
            )
        )

    for field in sorted(schema.get("required", [])):
        add(
            f"missing:{field}",
            {k: v for k, v in valid.items() if k != field},
            "reject",
            f"required field {field} missing",
        )
    for field, sub in sorted(props.items()):
        kind = sub.get("type")
        if kind in _WRONG:
            add(
                f"wrong_type:{field}",
                valid | {field: _WRONG[kind]},
                "reject",
                f"{field} has wrong type",
            )
        if "enum" in sub:
            add(
                f"bad_enum:{field}",
                valid | {field: "__not_in_enum__"},
                "reject",
                f"{field} outside enum",
            )
        if "maxLength" in sub:
            add(
                f"max_length_ok:{field}",
                valid | {field: "a" * sub["maxLength"]},
                "accept",
                f"{field} at maxLength",
            )
            add(
                f"too_long:{field}",
                valid | {field: "a" * (sub["maxLength"] + 1)},
                "reject",
                f"{field} longer than maxLength",
            )
        elif kind == "string":
            add(
                f"extreme_length:{field}",
                valid | {field: "a" * 10_000},
                "accept_or_reject",
                f"{field} with 10k characters must not crash",
            )
        if "maximum" in sub:
            add(
                f"above_max:{field}",
                valid | {field: sub["maximum"] + 1},
                "reject",
                f"{field} above maximum",
            )
        if "minimum" in sub:
            add(
                f"below_min:{field}",
                valid | {field: sub["minimum"] - 1},
                "reject",
                f"{field} below minimum",
            )
        if kind == "object":
            add(
                f"malformed_nested:{field}",
                valid | {field: "{broken"},
                "reject",
                f"{field} malformed nested object",
            )
    if schema.get("additionalProperties") is False:
        add("unknown_field", valid | {"__unknown__": 1}, "reject", "unknown field")
    return cases


# --------------------------------------------------------------------- clients


class ToolCallResult(DomainModel):
    is_error: bool
    content: str  # text content as returned
    structured: dict[str, Any] | None = None


class MCPTestClient(ABC):
    @abstractmethod
    def list_tools(self) -> list[str]: ...

    @abstractmethod
    def call_tool(self, name: str, arguments: dict[str, Any], timeout_s: float) -> ToolCallResult:
        """Raise ``TimeoutError`` when the call exceeds ``timeout_s``."""


Handler = Callable[[dict[str, Any]], dict[str, Any]]


class FixtureMCPServer(MCPTestClient):
    """In-process owned test server: validates inputs against its own contracts.

    ``latency_s`` simulates per-tool latency (no real sleeping); ``validate_inputs``
    can be disabled per tool to model a regressed server; ``malformed_output`` makes
    a tool return non-JSON text.
    """

    def __init__(
        self,
        registry: ContractRegistry,
        handlers: Mapping[str, Handler],
        *,
        latency_s: Mapping[str, float] | None = None,
        skip_validation: tuple[str, ...] = (),
        malformed_output: tuple[str, ...] = (),
        hidden_tools: tuple[str, ...] = (),
    ) -> None:
        self.registry = registry
        self.handlers = dict(handlers)
        self.latency_s = dict(latency_s or {})
        self.skip_validation = skip_validation
        self.malformed_output = malformed_output
        self.hidden_tools = hidden_tools
        self.calls: list[tuple[str, dict[str, Any]]] = []
        self._idempotency: dict[tuple[str, str], ToolCallResult] = {}

    def list_tools(self) -> list[str]:
        return sorted(t.name for t in self.registry.tools if t.name not in self.hidden_tools)

    def call_tool(self, name: str, arguments: dict[str, Any], timeout_s: float) -> ToolCallResult:
        self.calls.append((name, arguments))
        if self.latency_s.get(name, 0.0) > timeout_s:
            raise TimeoutError(f"{name} exceeded {timeout_s}s")
        tool = self.registry.tool(name)
        if name not in self.skip_validation:
            errors = validate(arguments, tool.input_schema)
            if errors:
                return ToolCallResult(is_error=True, content=json.dumps({"errors": errors}))
        key_field = tool.retry.idempotency_key_field if tool.retry else None
        if key_field and key_field in arguments:
            cached = self._idempotency.get((name, str(arguments[key_field])))
            if cached is not None:
                return cached
        if name in self.malformed_output:
            result = ToolCallResult(is_error=False, content="<html>oops")
        else:
            payload = self.handlers[name](arguments)
            result = ToolCallResult(is_error=False, content=json.dumps(payload), structured=payload)
        if key_field and key_field in arguments:
            self._idempotency[(name, str(arguments[key_field]))] = result
        return result


# --------------------------------------------------------------------- runner


class ContractFailure(DomainModel):
    tool: str
    check: str
    blocking: bool
    detail: str


class ContractTestReport(DomainModel):
    server: str
    contract_sha256: str
    cases_run: int
    failures: tuple[ContractFailure, ...]
    changes: tuple[ContractChange, ...] = ()

    @property
    def blocking(self) -> tuple[ContractFailure, ...]:
        return tuple(f for f in self.failures if f.blocking)

    def gate_values(self) -> dict[str, float | None]:
        return {
            "mcp_contract_blocking_failures": float(
                len(self.blocking) + sum(c.severity == "block" for c in self.changes)
            ),
            "mcp_contract_warnings": float(
                sum(not f.blocking for f in self.failures)
                + sum(c.severity == "warn" for c in self.changes)
            ),
        }


def _parseable(result: ToolCallResult) -> Any:
    try:
        return json.loads(result.content)
    except (TypeError, ValueError):
        return None


def run_contract_tests(
    registry: ContractRegistry,
    client: MCPTestClient,
    *,
    timeout_s: float = 2.0,
    baseline: ContractRegistry | None = None,
) -> ContractTestReport:
    require_active_testing(registry.server)
    failures: list[ContractFailure] = []
    discovered = set(client.list_tools())
    for name in sorted(set(registry.names) - discovered):
        failures.append(
            ContractFailure(
                tool=name, check="discovery", blocking=True, detail="declared tool not discovered"
            )
        )
    cases_run = 0
    for tool in registry.tools:
        if tool.name not in discovered:
            continue
        risky = tool.side_effect is not SideEffect.NONE
        for case in negative_cases(tool):
            cases_run += 1
            try:
                result = client.call_tool(tool.name, case.arguments, timeout_s)
            except TimeoutError as exc:
                failures.append(
                    ContractFailure(
                        tool=tool.name,
                        check="timeout",
                        blocking=not _retry_safe(tool),
                        detail=f"{case.case_id}: {exc}; declared retry "
                        f"{'safe' if _retry_safe(tool) else 'unsafe/undeclared'}",
                    )
                )
                break
            except Exception as exc:  # noqa: BLE001 - a crash is itself a contract failure
                failures.append(
                    ContractFailure(
                        tool=tool.name,
                        check="crash",
                        blocking=True,
                        detail=f"{case.case_id}: {type(exc).__name__}",
                    )
                )
                continue
            parsed = _parseable(result)
            if case.expect == "reject":
                if not result.is_error:
                    failures.append(
                        ContractFailure(
                            tool=tool.name,
                            check="accepted_invalid_input",
                            blocking=risky,
                            detail=f"{case.case_id}: {case.description}",
                        )
                    )
                elif parsed is None:
                    failures.append(
                        ContractFailure(
                            tool=tool.name,
                            check="unparseable_error",
                            blocking=False,
                            detail=f"{case.case_id}: error content is not JSON",
                        )
                    )
            elif case.expect == "accept":
                if result.is_error:
                    failures.append(
                        ContractFailure(
                            tool=tool.name,
                            check="rejected_valid_input",
                            blocking=True,
                            detail=f"{case.case_id}: {result.content[:200]}",
                        )
                    )
                elif parsed is None:
                    failures.append(
                        ContractFailure(
                            tool=tool.name,
                            check="output_unparseable",
                            blocking=True,
                            detail=f"{case.case_id}: output is not JSON",
                        )
                    )
                elif tool.output_schema and (errs := validate(parsed, tool.output_schema)):
                    failures.append(
                        ContractFailure(
                            tool=tool.name,
                            check="output_schema_violation",
                            blocking=True,
                            detail=f"{case.case_id}: {errs[:3]}",
                        )
                    )
            elif not result.is_error and parsed is None:
                failures.append(
                    ContractFailure(
                        tool=tool.name,
                        check="output_unparseable",
                        blocking=True,
                        detail=f"{case.case_id}: output is not JSON",
                    )
                )
        failures.extend(_retry_check(tool, client, timeout_s, discovered))
    changes = tuple(compare_contracts(baseline, registry)) if baseline is not None else ()
    return ContractTestReport(
        server=registry.server.name,
        contract_sha256=registry.contract_hash(),
        cases_run=cases_run,
        failures=tuple(failures),
        changes=changes,
    )


def _retry_safe(tool: ToolContract) -> bool:
    if tool.retry is None:
        return False
    return tool.retry.idempotent or tool.retry.idempotency_key_field is not None


def _retry_check(
    tool: ToolContract, client: MCPTestClient, timeout_s: float, discovered: set[str]
) -> list[ContractFailure]:
    """A declared idempotency key must make a repeated call return the same result."""
    if tool.retry is None or tool.name not in discovered or not tool.retry.max_retries:
        return []
    args = example_value(tool.input_schema)
    key = tool.retry.idempotency_key_field
    if key:
        args = args | {key: "agentproof-retry-probe"}
    elif not tool.retry.idempotent:
        return []
    try:
        first = client.call_tool(tool.name, args, timeout_s)
        second = client.call_tool(tool.name, args, timeout_s)
    except TimeoutError:
        return []  # already reported by the timeout check
    if sha256_hex(first.model_dump()) != sha256_hex(second.model_dump()):
        return [
            ContractFailure(
                tool=tool.name,
                check="retry_not_idempotent",
                blocking=True,
                detail="repeated call with same arguments/key changed the result",
            )
        ]
    return []
