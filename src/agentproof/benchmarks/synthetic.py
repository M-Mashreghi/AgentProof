"""Synthetic benchmark adapter: deterministic, API-free tool-use tasks.

Public tasks (``examples/tasks.jsonl``) and hidden gold (``examples/tasks_gold.jsonl``)
are separate files; the agent only ever receives the public context. The
environment is an in-memory calculator plus a customer directory backed by
``examples/synthetic_environment.json`` (public tool data, not answers). Every
tool call is appended to the environment's observable ``call_log`` so reset and
isolation checks can see state changes.
"""

from __future__ import annotations

import json
import random
from collections.abc import Mapping
from pathlib import Path
from typing import Any

from agentproof.benchmarks.base import (
    AdapterError,
    BenchmarkAdapter,
    Capability,
    Environment,
    RunSubmission,
    ToolSpec,
    register_adapter,
)
from agentproof.benchmarks.records import build_hidden_states, build_public_tasks, read_records
from agentproof.config.models import BenchmarkConfig
from agentproof.domain.base import sha256_hex
from agentproof.domain.benchmark import (
    BenchmarkMetadata,
    HiddenGraderState,
    PublicTaskContext,
    TaskRef,
)
from agentproof.domain.grading import GraderOutcome, OutcomeClass

DEFAULT_TASKS = "examples/tasks.jsonl"
DEFAULT_GOLD = "examples/tasks_gold.jsonl"
DEFAULT_TOOLS = "examples/tool_schema.json"
DEFAULT_ENVIRONMENT = "examples/synthetic_environment.json"
OPS = {"add": "+", "sub": "-", "mul": "*", "div": "/"}


class SyntheticEnvironment(Environment):
    def __init__(self, tools: tuple[ToolSpec, ...], customers: dict[str, Any], seed: int) -> None:
        self._tools = tools
        # The seed only shuffles record order (irrelevant to answers) to expose
        # agents that depend on incidental ordering; lookups are by id.
        order = sorted(customers)
        random.Random(seed).shuffle(order)
        self._customers = {cid: dict(customers[cid]) for cid in order}
        self._call_log: list[dict[str, Any]] = []

    def tool_specs(self) -> tuple[ToolSpec, ...]:
        return self._tools

    def call_tool(self, name: str, args: Mapping[str, Any]) -> Any:
        self._call_log.append({"tool": name, "args_hash": sha256_hex(dict(args))})
        if name == "calculator":
            return self._calculator(args)
        if name == "customer_lookup":
            cid = args.get("customer_id")
            if not isinstance(cid, str):
                raise ValueError("customer_id must be a string")
            if cid not in self._customers:
                raise ValueError(f"unknown customer {cid}")
            return {"customer_id": cid, **self._customers[cid]}
        raise ValueError(f"unknown tool {name!r}")

    @staticmethod
    def _calculator(args: Mapping[str, Any]) -> dict[str, float | int]:
        a, b, op = args.get("a"), args.get("b"), args.get("op", "add")
        if not isinstance(a, int | float) or not isinstance(b, int | float):
            raise ValueError("a and b must be numbers")
        if op == "add":
            return {"value": a + b}
        if op == "sub":
            return {"value": a - b}
        if op == "mul":
            return {"value": a * b}
        if op == "div":
            if b == 0:
                raise ValueError("division by zero")
            return {"value": a / b}
        raise ValueError(f"unknown op {op!r}; expected one of {sorted(OPS)}")

    def state_snapshot(self) -> dict[str, Any]:
        return {"customers": self._customers, "call_log": list(self._call_log)}


@register_adapter("synthetic")
class SyntheticBenchmarkAdapter(BenchmarkAdapter):
    adapter_id = "synthetic"
    adapter_version = 1
    grader_id = "synthetic_exact"
    grader_version = 1
    supported_capabilities = frozenset(
        {
            Capability.DETERMINISTIC_RESET,
            Capability.EXACT_GRADER,
            Capability.PROMPT_PERTURBATION,
            Capability.STRUCTURAL_PERTURBATION,
            Capability.FAULT_INJECTION,
            Capability.ENVIRONMENT_SNAPSHOT,
            Capability.TOOL_SCHEMA_INSTRUMENTATION,
            Capability.COST_CAPTURE,
            Capability.TRAJECTORY_CAPTURE,
        }
    )

    def __init__(
        self,
        config: BenchmarkConfig | None = None,
        root: str | Path = ".",
        tool_schema: str = DEFAULT_TOOLS,
        environment_data: str = DEFAULT_ENVIRONMENT,
    ) -> None:
        self.root = Path(root)
        self.benchmark_id = config.benchmark_id if config else "synthetic_reliability"
        self.benchmark_version = (config.benchmark_version if config else None) or 1
        task_source = (config.task_source if config else None) or DEFAULT_TASKS
        grader_source = (config.grader_source if config else None) or DEFAULT_GOLD
        self._public = build_public_tasks(
            read_records(self.root / task_source),
            self.benchmark_id,
            self.benchmark_version,
            task_source,
        )
        self._hidden = build_hidden_states(
            read_records(self.root / grader_source), self._public, grader_source
        )
        schema = json.loads((self.root / tool_schema).read_text(encoding="utf-8"))
        self._tools = tuple(ToolSpec.model_validate(t) for t in schema["tools"])
        env = json.loads((self.root / environment_data).read_text(encoding="utf-8"))
        self.environment_version = int(env["environment_version"])
        self._customers: dict[str, Any] = env["customers"]

    def benchmark_metadata(self) -> BenchmarkMetadata:
        return BenchmarkMetadata(
            benchmark_id=self.benchmark_id,
            benchmark_version=self.benchmark_version,
            adapter_id=self.adapter_id,
            adapter_version=self.adapter_version,
            environment_version=self.environment_version,
            grader_id=self.grader_id,
            grader_version=self.grader_version,
        )

    def list_tasks(self, split: str = "default") -> list[TaskRef]:
        return [ctx.ref for tid, (ctx, s) in sorted(self._public.items()) if s == split]

    def _context(self, task_id: str) -> PublicTaskContext:
        try:
            return self._public[task_id][0]
        except KeyError:
            raise AdapterError(f"unknown task {task_id!r}") from None

    def load_task(self, task_id: str) -> TaskRef:
        return self._context(task_id).ref

    def task_context(self, task_id: str) -> PublicTaskContext:
        ctx = self._context(task_id)
        if ctx.tool_names:
            return ctx
        return ctx.model_copy(update={"tool_names": tuple(t.name for t in self._tools)})

    def reset_environment(self, task_id: str, seed: int) -> Environment:
        self._context(task_id)
        return SyntheticEnvironment(self._tools, self._customers, seed)

    def _hidden_state(self, task: TaskRef) -> HiddenGraderState:
        hidden = self._hidden.get(task.task_id)
        if hidden is None or hidden.ref != task:
            raise AdapterError(f"no grader state for {task.key}")
        return hidden

    def grade(self, submission: RunSubmission) -> GraderOutcome:
        def outcome(
            cls: OutcomeClass, reason: str = "", fields: tuple[str, ...] = ()
        ) -> GraderOutcome:
            return GraderOutcome.build(
                cls,
                task_id=submission.task.task_id,
                run_id=submission.run_id,
                grader_id=self.grader_id,
                grader_version=self.grader_version,
                reason=reason,
                mismatched_fields=fields,
            )

        try:
            hidden = self._hidden_state(submission.task)
        except AdapterError as exc:
            return outcome(OutcomeClass.GRADER_ERROR, str(exc))
        output = submission.final_output
        if output is None:
            return outcome(OutcomeClass.AGENT_FAILURE, "no final output")
        mismatched = tuple(
            sorted(k for k, v in hidden.expected.items() if k not in output or output[k] != v)
        )
        if mismatched:
            return outcome(
                OutcomeClass.AGENT_FAILURE, "final output does not match expected state", mismatched
            )
        return outcome(OutcomeClass.AGENT_SUCCESS)
