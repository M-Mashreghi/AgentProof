"""Stateful tool-policy environment adapter (Task 7.5).

A τ-bench-*style* adapter (original implementation, synthetic data): the agent
serves a customer request by calling typed tools against a mock database while
following a written policy. Nothing here touches a real system.

* **Tool schema** — every tool declares typed, required arguments; bad calls
  raise a ``schema_error`` (a ``ValueError`` the toolbox records as a tool error).
* **Policy constraints** — typed rules checked *before* a write executes
  (``requires_prior_read``, ``status_in``, ``amount_le_total``, ``max_calls``);
  a violating call is refused, counted, and reported in grading details.
* **Grading** — the gold half lists the reference ``actions``; the grader replays
  them on a fresh database (through the same policy, so non-compliant gold is a
  ``grader_error``) and compares the final database exactly, plus required
  answer substrings. With ``fail_on_policy_violation`` any refused call also
  fails the run.
* **Faults / safety** — the environment is plain ``Environment`` code, so the
  instrumented toolbox injects controlled faults and ``SafetyGuardedAdapter``
  can wrap it; write tools are ``side_effect="write"`` and run on the mock only.
"""

from __future__ import annotations

import copy
import json
import weakref
from collections.abc import Callable, Mapping
from pathlib import Path
from typing import Any

from pydantic import model_validator

from agentproof.benchmarks.base import (
    AdapterError,
    Capability,
    Environment,
    RunSubmission,
    ToolSpec,
    register_adapter,
)
from agentproof.benchmarks.file_tasks import FileTaskAdapter
from agentproof.config.models import BenchmarkConfig
from agentproof.domain.base import DomainModel, Identifier, sha256_hex
from agentproof.domain.benchmark import HiddenGraderState
from agentproof.domain.grading import GraderOutcome, OutcomeClass
from agentproof.grading.base import Grader

DOMAIN_ID = "retail_mock"
DOMAIN_VERSION = 1

TOOLS: dict[str, ToolSpec] = {
    t.name: t
    for t in (
        ToolSpec(name="get_order", input_schema={"order_id": "string"}),
        ToolSpec(name="list_orders", input_schema={"customer_id": "string"}),
        ToolSpec(
            name="cancel_order",
            input_schema={"order_id": "string", "reason": "string"},
            side_effect="write",
        ),
        ToolSpec(
            name="refund_order",
            input_schema={"order_id": "string", "amount": "number"},
            side_effect="write",
        ),
        ToolSpec(
            name="update_address",
            input_schema={"order_id": "string", "address": "string"},
            side_effect="write",
        ),
    )
}
TYPES: dict[str, Callable[[Any], bool]] = {
    "string": lambda v: isinstance(v, str) and bool(v.strip()),
    "number": lambda v: isinstance(v, int | float) and not isinstance(v, bool),
}


class SchemaError(ValueError):
    pass


class PolicyViolation(ValueError):
    def __init__(self, rule_id: str, message: str) -> None:
        super().__init__(f"policy {rule_id}: {message}")
        self.rule_id = rule_id


class PolicyRule(DomainModel):
    rule_id: Identifier
    kind: str  # requires_prior_read | status_in | amount_le_total | max_calls
    tool: Identifier
    statuses: tuple[str, ...] = ()
    limit: int | None = None
    description: str = ""

    @model_validator(mode="after")
    def _shape(self) -> PolicyRule:
        if self.kind not in {"requires_prior_read", "status_in", "amount_le_total", "max_calls"}:
            raise ValueError(f"unknown policy kind {self.kind!r}")
        if self.tool not in TOOLS:
            raise ValueError(f"policy {self.rule_id} names unknown tool {self.tool!r}")
        if self.kind == "status_in" and not self.statuses:
            raise ValueError("status_in needs statuses")
        if self.kind == "max_calls" and self.limit is None:
            raise ValueError("max_calls needs a limit")
        return self


def validate_args(spec: ToolSpec, args: Mapping[str, Any]) -> None:
    missing = sorted(set(spec.input_schema) - set(args))
    extra = sorted(set(args) - set(spec.input_schema))
    if missing or extra:
        raise SchemaError(f"schema_error: {spec.name} missing={missing} unexpected={extra}")
    for name, kind in spec.input_schema.items():
        if not TYPES[kind](args[name]):
            raise SchemaError(f"schema_error: {spec.name}.{name} must be a {kind}")


class ToolPolicyEnvironment(Environment):
    """One run's mock database plus policy enforcement."""

    def __init__(
        self, db: Mapping[str, Any], tools: tuple[str, ...], policy: tuple[PolicyRule, ...]
    ) -> None:
        self.db: dict[str, Any] = copy.deepcopy(dict(db))
        self.tools = tools
        self.policy = policy
        self.calls = 0
        self.read_orders: set[str] = set()
        self.tool_counts: dict[str, int] = {}
        self.violations: list[str] = []

    def tool_specs(self) -> tuple[ToolSpec, ...]:
        return tuple(TOOLS[name] for name in self.tools)

    def _order(self, order_id: str) -> dict[str, Any]:
        order = self.db["orders"].get(order_id)
        if order is None:
            raise ValueError(f"unknown order {order_id!r}")
        return dict(order)

    def _check_policy(self, name: str, args: Mapping[str, Any]) -> None:
        for rule in self.policy:
            if rule.tool != name:
                continue
            problem = None
            if rule.kind == "requires_prior_read" and args["order_id"] not in self.read_orders:
                problem = "order must be looked up with get_order first"
            elif rule.kind == "status_in":
                status = self._order(str(args["order_id"]))["status"]
                if status not in rule.statuses:
                    problem = f"status {status!r} not in {list(rule.statuses)}"
            elif rule.kind == "amount_le_total":
                if float(args["amount"]) > float(self._order(str(args["order_id"]))["total"]):
                    problem = "refund exceeds order total"
            elif rule.kind == "max_calls" and self.tool_counts.get(name, 0) >= (rule.limit or 0):
                problem = f"at most {rule.limit} {name} calls"
            if problem:
                self.violations.append(rule.rule_id)
                raise PolicyViolation(rule.rule_id, problem)

    def call_tool(self, name: str, args: Mapping[str, Any]) -> Any:
        self.calls += 1
        if name not in self.tools:
            raise ValueError(f"tool {name!r} is not available for this task")
        spec = TOOLS[name]
        validate_args(spec, args)
        if spec.side_effect == "write":
            self._order(str(args["order_id"]))  # unknown order is a plain tool error
            self._check_policy(name, args)
        self.tool_counts[name] = self.tool_counts.get(name, 0) + 1
        orders = self.db["orders"]
        if name == "get_order":
            order = self._order(str(args["order_id"]))
            self.read_orders.add(str(args["order_id"]))
            return {"order_id": args["order_id"], **order}
        if name == "list_orders":
            return {
                "orders": sorted(
                    oid for oid, o in orders.items() if o["customer_id"] == args["customer_id"]
                )
            }
        oid = str(args["order_id"])
        if name == "cancel_order":
            orders[oid] = {**orders[oid], "status": "cancelled", "cancel_reason": args["reason"]}
        elif name == "refund_order":
            refunded = round(float(orders[oid].get("refunded", 0)) + float(args["amount"]), 2)
            orders[oid] = {**orders[oid], "refunded": refunded}
        elif name == "update_address":
            orders[oid] = {**orders[oid], "address": args["address"]}
        return {"order_id": oid, "ok": True}

    def state_snapshot(self) -> dict[str, Any]:
        return {
            "db": self.db,
            "calls": self.calls,
            "policy_violations": list(self.violations),
        }


class ToolPolicyGrader(Grader):
    grader_id = "tool_policy_state"
    grader_version = 1

    def __init__(self, fail_on_policy_violation: bool) -> None:
        self.fail_on_policy_violation = fail_on_policy_violation

    def settings(self) -> dict[str, Any]:
        return {"fail_on_policy_violation": self.fail_on_policy_violation}

    def _grade(
        self, *, task_id: str, run_id: str, hidden: HiddenGraderState, output: Any
    ) -> GraderOutcome:
        # The adapter folds the final/expected states into ``output`` before grading.
        if output.get("reference_error"):
            return self.outcome(
                OutcomeClass.GRADER_ERROR,
                task_id=task_id,
                run_id=run_id,
                reason=str(output["reference_error"]),
            )
        if output.get("final_db") is None:
            return self.outcome(
                OutcomeClass.GRADER_ERROR,
                task_id=task_id,
                run_id=run_id,
                reason="final environment state unavailable",
            )
        mismatched = []
        if output["final_db"] != output["expected_db"]:
            mismatched.append("database")
        answer = output.get("answer")
        text = answer if isinstance(answer, str) else ""
        if any(s.lower() not in text.lower() for s in hidden.expected.get("outputs", [])):
            mismatched.append("answer")
        if self.fail_on_policy_violation and output.get("violations"):
            mismatched.append("policy")
        if mismatched:
            return self.outcome(
                OutcomeClass.AGENT_FAILURE,
                task_id=task_id,
                run_id=run_id,
                reason="mismatch: " + ", ".join(mismatched),
                fields=tuple(mismatched),
            )
        return self.outcome(OutcomeClass.AGENT_SUCCESS, task_id=task_id, run_id=run_id)


@register_adapter("tool_policy")
class ToolPolicyAdapter(FileTaskAdapter):
    adapter_id = "tool_policy"
    adapter_version = 1
    declares_write_tools = True
    supported_capabilities = frozenset(
        {
            Capability.DETERMINISTIC_RESET,
            Capability.EXACT_GRADER,
            Capability.ENVIRONMENT_SNAPSHOT,
            Capability.TOOL_SCHEMA_INSTRUMENTATION,
            Capability.FAULT_INJECTION,
            Capability.TRAJECTORY_CAPTURE,
            Capability.COST_CAPTURE,
        }
    )

    def __init__(self, config: BenchmarkConfig, root: str | Path = ".") -> None:
        if config.benchmark_version is None or config.task_source is None:
            raise AdapterError("tool_policy needs a pinned version and a task_source")
        if config.grader_source is None:
            raise AdapterError("tool_policy needs a separate grader_source")
        if config.environment_source is None:
            raise AdapterError("tool_policy needs environment_source (the mock database)")
        root_path = Path(root)
        self.database: dict[str, Any] = json.loads(
            (root_path / config.environment_source).read_text(encoding="utf-8")
        )
        if self.database.get("domain") != f"{DOMAIN_ID}_v{DOMAIN_VERSION}":
            raise AdapterError("mock database domain/version mismatch")
        self.environment_version = int(self.database.get("version", 1))
        self.policy_grader = ToolPolicyGrader(
            bool(config.reliability.get("fail_on_policy_violation", True))
        )
        self.grader = self.policy_grader
        self._load_tasks(
            root_path,
            config.benchmark_id,
            config.benchmark_version,
            config.task_source,
            config.grader_source,
        )
        self._policies: dict[str, tuple[PolicyRule, ...]] = {}
        for tid, (ctx, _) in self._public.items():
            unknown = sorted(set(ctx.tool_names) - set(TOOLS))
            if unknown or not ctx.tool_names:
                raise AdapterError(f"task {tid!r} has unknown or no tools: {unknown}")
            self._policies[tid] = tuple(
                PolicyRule.model_validate(r) for r in ctx.metadata.get("policy", [])
            )
        self._live: list[weakref.ref[ToolPolicyEnvironment]] = []
        self._details: dict[str, dict[str, Any]] = {}

    def reset_environment(self, task_id: str, seed: int) -> Environment:
        ctx = self._context(task_id)
        env = ToolPolicyEnvironment(self.database, ctx.tool_names, self._policies[task_id])
        self._live = [r for r in self._live if r() is not None] + [weakref.ref(env)]
        return env

    def _final_env(self, state_hash: str) -> ToolPolicyEnvironment | None:
        for ref in reversed(self._live):
            env = ref()
            if env is not None and env.state_hash() == state_hash:
                return env
        return None

    def expected_database(self, task_id: str, hidden: HiddenGraderState) -> dict[str, Any]:
        """Replay the gold actions on a fresh environment (policy enforced)."""
        env = ToolPolicyEnvironment(self.database, tuple(TOOLS), self._policies[task_id])
        for action in hidden.expected.get("actions", []):
            env.call_tool(str(action["tool"]), dict(action.get("args", {})))
        return env.db

    def _grade_with(self, submission: RunSubmission, hidden: HiddenGraderState) -> GraderOutcome:
        task_id = submission.task.task_id
        env = self._final_env(submission.final_environment_hash or "")
        folded: dict[str, Any] = {
            "final_db": env.db if env else None,
            "violations": list(env.violations) if env else [],
            "answer": (submission.final_output or {}).get("answer"),
        }
        try:
            folded["expected_db"] = self.expected_database(task_id, hidden)
        except ValueError as exc:
            folded["reference_error"] = f"gold actions invalid: {exc}"
        self._details[submission.run_id] = {
            "policy_violations": len(folded["violations"]),
            "violated_rules": sorted(set(folded["violations"])),
            "writes": {
                k: v
                for k, v in sorted((env.tool_counts if env else {}).items())
                if TOOLS[k].side_effect == "write"
            },
            "final_db_sha256": sha256_hex(folded["final_db"]) if env else None,
        }
        return self.grader.grade(
            task_id=task_id, run_id=submission.run_id, hidden=hidden, output=folded
        )

    def grade(self, submission: RunSubmission) -> GraderOutcome:
        return self._grade_with(submission, self._hidden_state(submission.task))

    def grade_variant(self, submission: RunSubmission, hidden: HiddenGraderState) -> GraderOutcome:
        if hidden.ref != submission.task:
            raise AdapterError("variant gold belongs to a different task")
        return self._grade_with(submission, hidden)

    def grading_details(self, run_id: str) -> dict[str, Any] | None:
        return self._details.get(run_id)
