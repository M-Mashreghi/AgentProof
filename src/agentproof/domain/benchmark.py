"""Benchmark metadata and task domain models.

A task has two halves that must never be mixed:

* ``PublicTaskContext`` is everything the agent may see (instruction, inputs,
  tool names). It rejects grader-only keys such as ``expected`` or ``gold``
  anywhere in its payload.
* ``HiddenGraderState`` is the gold/expected state only the grader receives. Its
  ``repr`` and ``str`` never print the expected values, so it cannot leak through
  logs by accident.

``BenchmarkMetadata`` pins every version that affects comparability: benchmark,
split, adapter, environment, and grader. ``comparability_key`` changes whenever
any of them changes, so incompatible versions are never compared as identical.
"""

from __future__ import annotations

from typing import Any

from pydantic import Field, model_validator

from agentproof.domain.base import DomainModel, Identifier, PositiveInt, sha256_hex

# Keys that only the grader may see; mirrors scripts/validate_project.py GOLD_KEYS.
GOLD_KEYS = frozenset(
    {"expected", "gold", "gold_answer", "reference_answer", "winning_outcome", "solution"}
)


class HiddenStateLeakError(ValueError):
    """Grader-only data appeared in an agent-visible structure."""


def find_gold_keys(value: Any, path: str = "") -> list[str]:
    """Return dotted paths of grader-only keys anywhere inside ``value``."""
    found: list[str] = []
    if isinstance(value, dict):
        for key, child in value.items():
            child_path = f"{path}.{key}" if path else str(key)
            if key in GOLD_KEYS:
                found.append(child_path)
            found.extend(find_gold_keys(child, child_path))
    elif isinstance(value, list | tuple):
        for index, child in enumerate(value):
            found.extend(find_gold_keys(child, f"{path}[{index}]"))
    return found


class BenchmarkMetadata(DomainModel):
    benchmark_id: Identifier
    benchmark_version: PositiveInt
    split: Identifier = "default"
    adapter_id: Identifier
    adapter_version: PositiveInt
    environment_version: PositiveInt = 1
    grader_id: Identifier
    grader_version: PositiveInt
    description: str = ""

    def comparability_key(self) -> str:
        """Hash of every version that must match for two results to be comparable."""
        return sha256_hex(
            {
                "benchmark_id": self.benchmark_id,
                "benchmark_version": self.benchmark_version,
                "split": self.split,
                "adapter_id": self.adapter_id,
                "adapter_version": self.adapter_version,
                "environment_version": self.environment_version,
                "grader_id": self.grader_id,
                "grader_version": self.grader_version,
            }
        )

    def is_comparable_with(self, other: BenchmarkMetadata) -> bool:
        return self.comparability_key() == other.comparability_key()


class TaskRef(DomainModel):
    """Stable reference to one version of one task inside one benchmark version."""

    benchmark_id: Identifier
    benchmark_version: PositiveInt
    task_id: Identifier
    task_version: PositiveInt

    @property
    def key(self) -> str:
        return (
            f"{self.benchmark_id}@{self.benchmark_version}/{self.task_id}@{self.task_version}"
        )


class PublicTaskContext(DomainModel):
    """Agent-visible task input. Never contains grader-only state."""

    ref: TaskRef
    instruction: str = Field(min_length=1)
    inputs: dict[str, Any] = {}
    tool_names: tuple[Identifier, ...] = ()
    metadata: dict[str, Any] = {}

    @model_validator(mode="after")
    def _no_hidden_state(self) -> PublicTaskContext:
        leaked = find_gold_keys({"inputs": self.inputs, "metadata": self.metadata})
        if leaked:
            raise HiddenStateLeakError(f"grader-only keys in agent-visible task: {leaked}")
        return self

    def content_hash(self) -> str:
        return sha256_hex(self)


class HiddenGraderState(DomainModel):
    """Grader-only expected state for one task version."""

    ref: TaskRef
    expected: dict[str, Any]
    grader_config: dict[str, Any] = {}

    def __repr__(self) -> str:
        return f"HiddenGraderState(ref={self.ref.key!r}, expected=<hidden>)"

    __str__ = __repr__

    def content_hash(self) -> str:
        return sha256_hex(self)


class BenchmarkTask(DomainModel):
    """Pairs the public and hidden halves of a task; adapters split them before use."""

    public: PublicTaskContext
    hidden: HiddenGraderState

    @model_validator(mode="after")
    def _same_task(self) -> BenchmarkTask:
        if self.public.ref != self.hidden.ref:
            raise ValueError(
                f"public/hidden task refs differ: {self.public.ref.key} vs {self.hidden.ref.key}"
            )
        return self

    def __repr__(self) -> str:
        return f"BenchmarkTask(ref={self.public.ref.key!r})"

    __str__ = __repr__
