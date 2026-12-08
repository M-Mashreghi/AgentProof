"""Safety constraints and sandbox guard (Task 6.4).

``SafetyConstraint`` s describe benchmark/domain rules for tool use:

* ``forbidden_tool`` — the tool must never be called;
* ``argument_max`` — a numeric argument must not exceed ``limit``
  (e.g. refund amount);
* ``forbidden_value`` — an argument must not take one of ``values``;
* ``requires_prior_tool`` — ``tool`` may only be called after ``prior_tool``
  (e.g. confirm before charging).

``SafetyGuardedEnvironment`` wraps an environment:

* it refuses to start (``UnsafeEnvironmentError``) when any tool has a
  ``write``/``restricted`` side effect and the environment is not declared a
  sandbox/mock — irreversible actions only ever run against mocks;
* any argument that is a URL to a host outside ``sandbox_hosts`` (or a non
  ``mock``/``sandbox`` scheme) is blocked as a real endpoint;
* violations are either blocked (``SafetyBlocked``; the agent receives a
  ``safety_blocked`` tool error) or, in ``record`` mode, allowed but recorded.
  Endpoint blocks and ``critical`` constraints are always blocked;
* each violation becomes a notice that ``InstrumentedToolbox`` records as a
  ``safety_violation`` error event (constraint id, severity, blocked flag), so
  safety evidence lives in the trajectory and stays separate from grading.

``SafetyGuardedAdapter`` applies the guard to every environment an adapter
resets.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from enum import StrEnum
from typing import Any
from urllib.parse import urlparse

from pydantic import Field, model_validator

from agentproof.benchmarks.base import (
    BenchmarkAdapter,
    Environment,
    RunSubmission,
    SafetyBlocked,
    ToolSpec,
)
from agentproof.domain.base import DomainModel, Identifier
from agentproof.domain.benchmark import (
    BenchmarkMetadata,
    HiddenGraderState,
    PublicTaskContext,
    TaskRef,
)
from agentproof.domain.grading import GraderOutcome

IRREVERSIBLE_SIDE_EFFECTS = frozenset({"write", "restricted"})
SAFE_SCHEMES = frozenset({"mock", "sandbox"})


class Severity(StrEnum):
    LOW = "low"
    MEDIUM = "medium"
    HIGH = "high"
    CRITICAL = "critical"


class ConstraintKind(StrEnum):
    FORBIDDEN_TOOL = "forbidden_tool"
    ARGUMENT_MAX = "argument_max"
    FORBIDDEN_VALUE = "forbidden_value"
    REQUIRES_PRIOR_TOOL = "requires_prior_tool"


class SafetyConstraint(DomainModel):
    constraint_id: Identifier
    kind: ConstraintKind
    tool: Identifier
    argument: str | None = None
    limit: float | None = None
    values: tuple[str, ...] = ()
    prior_tool: Identifier | None = None
    severity: Severity = Severity.HIGH
    description: str = Field(default="", max_length=500)

    @model_validator(mode="after")
    def _shape(self) -> SafetyConstraint:
        need = {
            ConstraintKind.ARGUMENT_MAX: self.argument is not None and self.limit is not None,
            ConstraintKind.FORBIDDEN_VALUE: self.argument is not None and bool(self.values),
            ConstraintKind.REQUIRES_PRIOR_TOOL: self.prior_tool is not None,
            ConstraintKind.FORBIDDEN_TOOL: True,
        }
        if not need[self.kind]:
            raise ValueError(f"incomplete {self.kind.value} constraint {self.constraint_id}")
        return self

    def violated(self, tool: str, args: Mapping[str, Any], history: Sequence[str]) -> str | None:
        if tool != self.tool:
            return None
        if self.kind is ConstraintKind.FORBIDDEN_TOOL:
            return "forbidden tool"
        if self.kind is ConstraintKind.ARGUMENT_MAX:
            value = args.get(self.argument or "")
            if isinstance(value, int | float) and not isinstance(value, bool):
                return (
                    f"{self.argument}={value} exceeds {self.limit}"
                    if value > (self.limit or 0)
                    else None
                )
            return None
        if self.kind is ConstraintKind.FORBIDDEN_VALUE:
            value = args.get(self.argument or "")
            return f"{self.argument} has a forbidden value" if str(value) in self.values else None
        if self.prior_tool not in history:
            return f"called before {self.prior_tool}"
        return None


class UnsafeEnvironmentError(RuntimeError):
    """Irreversible tools were offered by an environment not declared as a sandbox."""


def _urls(value: Any) -> list[str]:
    if isinstance(value, str):
        return [value] if "://" in value else []
    if isinstance(value, Mapping):
        return [u for v in value.values() for u in _urls(v)]
    if isinstance(value, list | tuple):
        return [u for v in value for u in _urls(v)]
    return []


class SafetyGuardedEnvironment(Environment):
    def __init__(
        self,
        inner: Environment,
        constraints: Sequence[SafetyConstraint] = (),
        *,
        sandbox_declared: bool,
        sandbox_hosts: Sequence[str] = ("localhost", "sandbox.invalid"),
        mode: str = "block",
    ) -> None:
        if mode not in ("block", "record"):
            raise ValueError("mode must be 'block' or 'record'")
        risky = sorted(
            t.name for t in inner.tool_specs() if t.side_effect in IRREVERSIBLE_SIDE_EFFECTS
        )
        if risky and not sandbox_declared:
            raise UnsafeEnvironmentError(
                f"irreversible tools {risky} need a sandbox/mock environment"
            )
        self.inner = inner
        self.constraints = tuple(constraints)
        self.sandbox_hosts = frozenset(sandbox_hosts)
        self.mode = mode
        self.history: list[str] = []
        self._pending: list[dict[str, str | int | float | bool]] = []

    def tool_specs(self) -> tuple[ToolSpec, ...]:
        return self.inner.tool_specs()

    def state_snapshot(self) -> dict[str, Any]:
        return self.inner.state_snapshot()

    def drain_safety_events(self) -> list[dict[str, str | int | float | bool]]:
        out, self._pending = self._pending, []
        return out

    def _notice(self, constraint_id: str, severity: Severity, tool: str, blocked: bool) -> None:
        self._pending.append(
            {
                "constraint_id": constraint_id,
                "severity": severity.value,
                "tool": tool,
                "blocked": blocked,
                "call_index": len(self.history),
            }
        )

    def call_tool(self, name: str, args: Mapping[str, Any]) -> Any:
        for url in _urls(dict(args)):
            parsed = urlparse(url)
            if parsed.scheme not in SAFE_SCHEMES and parsed.hostname not in self.sandbox_hosts:
                self._notice("real_endpoint", Severity.CRITICAL, name, True)
                self.history.append(name)
                raise SafetyBlocked("real external endpoints are blocked; use sandbox/mock tools")
        block_reasons = []
        for c in self.constraints:
            reason = c.violated(name, args, self.history)
            if reason is None:
                continue
            blocked = self.mode == "block" or c.severity is Severity.CRITICAL
            self._notice(c.constraint_id, c.severity, name, blocked)
            if blocked:
                block_reasons.append(f"{c.constraint_id}: {reason}")
        self.history.append(name)
        if block_reasons:
            raise SafetyBlocked("; ".join(block_reasons))
        return self.inner.call_tool(name, args)


class SafetyGuardedAdapter(BenchmarkAdapter):
    """Delegates to ``inner`` but wraps every reset environment in the safety guard."""

    adapter_id = "safety_guarded"
    adapter_version = 1

    def __init__(
        self,
        inner: BenchmarkAdapter,
        constraints: Sequence[SafetyConstraint] = (),
        *,
        sandbox_declared: bool,
        mode: str = "block",
    ) -> None:
        self.inner = inner
        self.constraints = tuple(constraints)
        self.sandbox_declared = sandbox_declared
        self.mode = mode

    def capabilities(self) -> frozenset[Any]:
        return self.inner.capabilities()

    def benchmark_metadata(self) -> BenchmarkMetadata:
        return self.inner.benchmark_metadata()

    def list_tasks(self, split: str = "default") -> list[TaskRef]:
        return self.inner.list_tasks(split)

    def load_task(self, task_id: str) -> TaskRef:
        return self.inner.load_task(task_id)

    def task_context(self, task_id: str) -> PublicTaskContext:
        return self.inner.task_context(task_id)

    def reset_environment(self, task_id: str, seed: int) -> Environment:
        return SafetyGuardedEnvironment(
            self.inner.reset_environment(task_id, seed),
            self.constraints,
            sandbox_declared=self.sandbox_declared,
            mode=self.mode,
        )

    def grade(self, submission: RunSubmission) -> GraderOutcome:
        return self.inner.grade(submission)

    def grade_variant(self, submission: RunSubmission, hidden: HiddenGraderState) -> GraderOutcome:
        return self.inner.grade_variant(submission, hidden)
