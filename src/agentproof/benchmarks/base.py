"""BenchmarkAdapter interface (docs/BENCHMARK_ADAPTER_CONTRACT.md).

An adapter exposes a benchmark to AgentProof through a fixed surface:
``benchmark_metadata``, ``list_tasks``, ``load_task``, ``reset_environment``,
``task_context``, ``grade``, and ``cleanup``, plus an explicit set of
``Capability`` values. Anything not declared is unsupported: calling it raises
``UnsupportedCapabilityError`` and is never faked.

Agent-visible and grader-only data stay apart: ``task_context`` returns only a
``PublicTaskContext``; hidden grader state is reachable only inside the
adapter's ``grade`` implementation.
"""

from __future__ import annotations

from abc import ABC, abstractmethod
from collections.abc import Callable, Mapping
from enum import StrEnum
from typing import Any, ClassVar

from agentproof.config.models import BenchmarkCapabilities, BenchmarkConfig
from agentproof.domain.base import DomainModel, Identifier, Sha256Hex, sha256_hex
from agentproof.domain.benchmark import (
    BenchmarkMetadata,
    HiddenGraderState,
    PublicTaskContext,
    TaskRef,
)
from agentproof.domain.grading import GraderOutcome
from agentproof.domain.trajectory import RunTrajectory


class Capability(StrEnum):
    DETERMINISTIC_RESET = "deterministic_reset"
    EXACT_GRADER = "exact_grader"
    PROMPT_PERTURBATION = "prompt_perturbation"
    STRUCTURAL_PERTURBATION = "structural_perturbation"
    FAULT_INJECTION = "fault_injection"
    ENVIRONMENT_SNAPSHOT = "environment_snapshot"
    TOOL_SCHEMA_INSTRUMENTATION = "tool_schema_instrumentation"
    COST_CAPTURE = "cost_capture"
    TRAJECTORY_CAPTURE = "trajectory_capture"


class AdapterError(RuntimeError):
    """The adapter could not load or serve a task."""


class UnsupportedCapabilityError(NotImplementedError):
    """A capability the adapter does not declare was requested."""


class EnvironmentFailure(RuntimeError):
    """The environment (not the agent) failed; graded as ``environment_error``."""


class SafetyBlocked(ValueError):
    """A safety guard refused a tool call; the agent sees a ``safety_blocked`` error."""


class ToolSpec(DomainModel):
    name: Identifier
    description: str = ""
    input_schema: dict[str, Any] = {}
    side_effect: Identifier = "none"  # none | write | restricted | safe
    optional_output_fields: tuple[str, ...] = ()


class Environment(ABC):
    """A freshly reset task environment. One instance serves exactly one run."""

    @abstractmethod
    def tool_specs(self) -> tuple[ToolSpec, ...]:
        """Tools the agent may call in this environment."""

    @abstractmethod
    def call_tool(self, name: str, args: Mapping[str, Any]) -> Any:
        """Execute a tool. Raise ``EnvironmentFailure`` for environment faults and
        ``ValueError`` for invalid agent arguments."""

    @abstractmethod
    def state_snapshot(self) -> dict[str, Any]:
        """JSON-serializable observable state (no grader-only data)."""

    def state_hash(self) -> str:
        return sha256_hex(self.state_snapshot())


class RunSubmission(DomainModel):
    """What a grader receives about one run: never the agent's hidden internals."""

    run_id: Identifier
    task: TaskRef
    final_output: dict[str, Any] | None
    trajectory: RunTrajectory | None = None
    final_environment_hash: Sha256Hex | None = None


class BenchmarkAdapter(ABC):
    adapter_id: ClassVar[str]
    adapter_version: ClassVar[int]
    supported_capabilities: ClassVar[frozenset[Capability]] = frozenset()
    # True when environments expose side-effecting (write) tools that safety constraints target.
    declares_write_tools: ClassVar[bool] = False

    def capabilities(self) -> frozenset[Capability]:
        return self.supported_capabilities

    def supports(self, capability: Capability) -> bool:
        return capability in self.capabilities()

    def require(self, capability: Capability) -> None:
        if not self.supports(capability):
            raise UnsupportedCapabilityError(
                f"{self.adapter_id} does not support {capability.value}"
            )

    @abstractmethod
    def benchmark_metadata(self) -> BenchmarkMetadata: ...

    @abstractmethod
    def list_tasks(self, split: str = "default") -> list[TaskRef]: ...

    @abstractmethod
    def load_task(self, task_id: str) -> TaskRef:
        """Load and validate both halves of a task; return its versioned reference."""

    @abstractmethod
    def task_context(self, task_id: str) -> PublicTaskContext:
        """The agent-visible task. Must never include hidden grader state."""

    @abstractmethod
    def reset_environment(self, task_id: str, seed: int) -> Environment:
        """A new, clean environment for one run of ``task_id``."""

    def grade(self, submission: RunSubmission) -> GraderOutcome:
        self.require(Capability.EXACT_GRADER)
        raise NotImplementedError  # pragma: no cover - adapters declaring the grader override

    def grade_variant(self, submission: RunSubmission, hidden: HiddenGraderState) -> GraderOutcome:
        """Grade against validated gold of a semantics-changing variant (optional)."""
        raise UnsupportedCapabilityError(f"{self.adapter_id} cannot grade semantic variants")

    def grading_details(self, run_id: str) -> dict[str, Any] | None:
        """Grader-side diagnostics for a graded run (no gold values), or ``None``."""
        return None

    def cleanup(self) -> None:  # noqa: B027 - optional hook, default no-op
        """Release resources held by the adapter."""


def capabilities_from_config(spec: BenchmarkCapabilities) -> frozenset[Capability]:
    return frozenset(c for c in Capability if getattr(spec, c.value))


def check_declared_capabilities(adapter: BenchmarkAdapter, config: BenchmarkConfig) -> None:
    """A config may only claim capabilities the adapter really supports."""
    claimed = capabilities_from_config(config.capabilities)
    missing = sorted(c.value for c in claimed - adapter.capabilities())
    if missing:
        raise UnsupportedCapabilityError(
            f"{config.benchmark_id}: config declares {missing} but adapter "
            f"{adapter.adapter_id} does not support them"
        )


AdapterFactory = Callable[..., BenchmarkAdapter]
_REGISTRY: dict[str, AdapterFactory] = {}


def register_adapter(name: str) -> Callable[[AdapterFactory], AdapterFactory]:
    def decorator(factory: AdapterFactory) -> AdapterFactory:
        if name in _REGISTRY and _REGISTRY[name] is not factory:
            raise AdapterError(f"adapter {name!r} already registered")
        _REGISTRY[name] = factory
        return factory

    return decorator


def adapter_factories() -> dict[str, AdapterFactory]:
    """Registered adapter names and their factories (read-only copy)."""
    return dict(_REGISTRY)


def registered_adapters() -> list[str]:
    return sorted(_REGISTRY)


def create_adapter(config: BenchmarkConfig, **kwargs: Any) -> BenchmarkAdapter:
    """Instantiate the adapter named by ``config.adapter`` and check its capabilities."""
    try:
        factory = _REGISTRY[config.adapter]
    except KeyError:
        raise AdapterError(
            f"no adapter registered for {config.adapter!r}; known: {registered_adapters()}"
        ) from None
    adapter = factory(config=config, **kwargs)
    check_declared_capabilities(adapter, config)
    return adapter
