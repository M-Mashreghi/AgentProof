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
    Capability,
    Environment,
    ToolSpec,
    register_adapter,
)
from agentproof.benchmarks.file_tasks import FileTaskAdapter
from agentproof.config.models import BenchmarkConfig
from agentproof.domain.base import sha256_hex
from agentproof.domain.benchmark import (
    PublicTaskContext,
)
from agentproof.grading.structured import StructuredGrader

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
class SyntheticBenchmarkAdapter(FileTaskAdapter):
    adapter_id = "synthetic"
    adapter_version = 1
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
        root_path = Path(root)
        self.grader = StructuredGrader("structured", grader_id="synthetic_structured")
        self._load_tasks(
            root_path,
            config.benchmark_id if config else "synthetic_reliability",
            (config.benchmark_version if config else None) or 1,
            (config.task_source if config else None) or DEFAULT_TASKS,
            (config.grader_source if config else None) or DEFAULT_GOLD,
        )
        schema = json.loads((root_path / tool_schema).read_text(encoding="utf-8"))
        self._tools = tuple(ToolSpec.model_validate(t) for t in schema["tools"])
        env = json.loads((root_path / environment_data).read_text(encoding="utf-8"))
        self.environment_version = int(env["environment_version"])
        self._customers: dict[str, Any] = env["customers"]

    def task_context(self, task_id: str) -> PublicTaskContext:
        ctx = self._context(task_id)
        if ctx.tool_names:
            return ctx
        return ctx.model_copy(update={"tool_names": tuple(t.name for t in self._tools)})

    def reset_environment(self, task_id: str, seed: int) -> Environment:
        self._context(task_id)
        return SyntheticEnvironment(self._tools, self._customers, seed)
