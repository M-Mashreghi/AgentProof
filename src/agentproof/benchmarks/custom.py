"""Custom task adapter for user-authored JSONL or YAML task files.

The agent-visible ``task_source`` and the grader-only ``grader_source`` are
separate files (JSONL, or YAML lists / ``{tasks: [...]}``). Task ids must be
unique and stable, each task carries a ``task_version``, and gold records must
match it. The grader type and version come from the benchmark config's
``grader`` block; unknown grader types are rejected rather than guessed.

Custom tasks have no executable tools: the environment is empty but still
fresh per run, so reset/isolation contracts hold uniformly.
"""

from __future__ import annotations

from collections.abc import Mapping
from pathlib import Path
from typing import Any

from agentproof.benchmarks.base import (
    AdapterError,
    Capability,
    Environment,
    ToolSpec,
    register_adapter,
)
from agentproof.benchmarks.file_tasks import FileTaskAdapter
from agentproof.config.models import BenchmarkConfig
from agentproof.grading.structured import MODES, StructuredGrader

SUPPORTED_GRADER_TYPES = frozenset(MODES)


class StaticEnvironment(Environment):
    """A tool-less environment; every call is an invalid agent action."""

    def tool_specs(self) -> tuple[ToolSpec, ...]:
        return ()

    def call_tool(self, name: str, args: Mapping[str, Any]) -> Any:
        raise ValueError(f"tool {name!r} is not available for custom tasks")

    def state_snapshot(self) -> dict[str, Any]:
        return {}


class CustomTaskAdapter(FileTaskAdapter):
    adapter_id = "custom"
    adapter_version = 1
    supported_capabilities = frozenset(
        {
            Capability.DETERMINISTIC_RESET,
            Capability.EXACT_GRADER,
            Capability.PROMPT_PERTURBATION,
            Capability.TRAJECTORY_CAPTURE,
        }
    )

    def __init__(self, config: BenchmarkConfig, root: str | Path = ".") -> None:
        if config.task_source is None or config.grader_source is None:
            raise AdapterError("custom tasks need both task_source and grader_source")
        if config.benchmark_version is None:
            raise AdapterError("custom tasks must pin benchmark_version")
        grader_type = config.grader.type if config.grader else "exact_or_structured"
        if grader_type not in SUPPORTED_GRADER_TYPES:
            raise AdapterError(
                f"unsupported grader type {grader_type!r}; "
                f"expected {sorted(SUPPORTED_GRADER_TYPES)}"
            )
        self.grader_type = grader_type
        self.grader = StructuredGrader(
            grader_type,
            grader_id=f"custom_{grader_type}",
            grader_version=(config.grader.version if config.grader else None) or 1,
        )
        self._load_tasks(
            Path(root),
            config.benchmark_id,
            config.benchmark_version,
            config.task_source,
            config.grader_source,
        )

    def reset_environment(self, task_id: str, seed: int) -> Environment:
        self._context(task_id)
        return StaticEnvironment()


register_adapter("custom")(CustomTaskAdapter)
register_adapter("jsonl")(CustomTaskAdapter)
register_adapter("yaml")(CustomTaskAdapter)
