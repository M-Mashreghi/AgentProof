"""Optional external-environment contract (Tasks 7.6–7.8).

Heavy benchmarks (GUI VMs, terminal containers, long-horizon professional
workspaces) run on infrastructure AgentProof does not install. They plug in
through an ``ExternalBackend`` supplied by the user — loaded lazily with
``load_backend("package.module:factory")`` so the base install never imports
them — and an adapter built on ``ExternalBenchmarkAdapter`` that adds:

* **pinned images** — ``ImagePin`` with an ``sha256:`` digest and app/tool
  versions, folded into the environment version and grading diagnostics;
* **per-run sessions** — every reset opens a fresh session; a session that
  fails to start becomes an ``environment_error`` (never an agent failure);
* **snapshots** — sessions expose JSON-safe, gold-free state snapshots;
* **execution grading** — ``backend.evaluate`` inspects the final session
  state against grader-only checks: setup failure → ``environment_error``,
  evaluator failure → ``grader_error``, otherwise all checks must pass.
"""

from __future__ import annotations

import importlib
import re
import weakref
from abc import ABC, abstractmethod
from collections.abc import Mapping
from pathlib import Path
from typing import Any

from pydantic import model_validator

from agentproof.benchmarks.base import (
    AdapterError,
    Environment,
    EnvironmentFailure,
    RunSubmission,
    ToolSpec,
)
from agentproof.benchmarks.file_tasks import FileTaskAdapter
from agentproof.config.models import BenchmarkConfig
from agentproof.domain.base import DomainModel, Identifier
from agentproof.domain.benchmark import HiddenGraderState, find_gold_keys
from agentproof.domain.grading import GraderOutcome, OutcomeClass
from agentproof.grading.base import Grader

DIGEST = re.compile(r"^sha256:[0-9a-f]{64}$")


class ImagePin(DomainModel):
    image_id: Identifier
    digest: str
    app_versions: dict[str, str] = {}

    @model_validator(mode="after")
    def _digest(self) -> ImagePin:
        if not DIGEST.match(self.digest):
            raise ValueError("image digest must be 'sha256:<64 hex>'")
        return self


class BackendResult(DomainModel):
    setup_ok: bool
    evaluated: bool
    checks: dict[str, bool] = {}
    runtime_s: float = 0.0
    error: str = ""

    @property
    def stage(self) -> str:
        if not self.setup_ok:
            return "setup_failed"
        if not self.evaluated:
            return "evaluator_failed"
        return "passed" if self.checks and all(self.checks.values()) else "failed"


class ExternalSession(ABC):
    """One isolated run's live environment on the external backend."""

    @abstractmethod
    def tools(self) -> tuple[ToolSpec, ...]: ...

    @abstractmethod
    def call(self, name: str, args: Mapping[str, Any]) -> Any: ...

    @abstractmethod
    def snapshot(self) -> dict[str, Any]: ...

    def close(self) -> None:  # noqa: B027 - optional hook
        """Release the session (VM, container, workspace)."""


class ExternalBackend(ABC):
    backend_id: str
    backend_version: int
    image: ImagePin

    @abstractmethod
    def open(self, task_id: str, setup: Mapping[str, Any], seed: int) -> ExternalSession:
        """Start a fresh session; raise ``EnvironmentFailure`` when it cannot start."""

    @abstractmethod
    def evaluate(self, session: ExternalSession, expected: Mapping[str, Any]) -> BackendResult:
        """Execution-based checks of the final session state against grader-only data."""


def load_backend(spec: str, **kwargs: Any) -> ExternalBackend:
    """Import ``package.module:factory`` lazily (optional dependency, not in the base install)."""
    module_name, _, attr = spec.partition(":")
    if not module_name or not attr:
        raise AdapterError("backend spec must look like 'package.module:factory'")
    try:
        module = importlib.import_module(module_name)
    except ImportError as exc:
        raise AdapterError(
            f"optional backend {module_name!r} is not installed; install it separately "
            f"(it is not part of the AgentProof base install): {exc}"
        ) from exc
    backend = getattr(module, attr)(**kwargs)
    if not isinstance(backend, ExternalBackend):
        raise AdapterError(f"{spec} did not produce an ExternalBackend")
    return backend


class ExternalEnvironment(Environment):
    def __init__(self, backend: ExternalBackend, task_id: str, setup: Mapping[str, Any], seed: int):
        self.calls = 0
        self.setup_error = ""
        self.session: ExternalSession | None = None
        try:
            self.session = backend.open(task_id, setup, seed)
        except EnvironmentFailure as exc:
            self.setup_error = str(exc) or "backend session failed to start"

    def tool_specs(self) -> tuple[ToolSpec, ...]:
        return self.session.tools() if self.session else ()

    def call_tool(self, name: str, args: Mapping[str, Any]) -> Any:
        self.calls += 1
        if self.session is None:
            raise EnvironmentFailure(self.setup_error)
        return self.session.call(name, args)

    def state_snapshot(self) -> dict[str, Any]:
        if self.session is None:
            return {"setup_error": self.setup_error, "calls": self.calls}
        snap = self.session.snapshot()
        leaked = find_gold_keys(snap)
        if leaked:
            raise EnvironmentFailure(f"backend snapshot exposes grader-only keys {leaked}")
        return {"session": snap, "calls": self.calls}


class ExecutionGrader(Grader):
    def __init__(self, grader_id: str, grader_version: int) -> None:
        self.grader_id = grader_id
        self.grader_version = grader_version

    def _grade(
        self, *, task_id: str, run_id: str, hidden: HiddenGraderState, output: Any
    ) -> GraderOutcome:
        result: BackendResult = output["result"]
        if not result.setup_ok:
            return self.outcome(
                OutcomeClass.ENVIRONMENT_ERROR,
                task_id=task_id,
                run_id=run_id,
                reason=f"session setup failed: {result.error[:200]}",
            )
        if not result.evaluated:
            return self.outcome(
                OutcomeClass.GRADER_ERROR,
                task_id=task_id,
                run_id=run_id,
                reason=f"evaluator failed: {result.error[:200]}",
            )
        failed = tuple(sorted(k for k, ok in result.checks.items() if not ok))
        if not result.checks:
            return self.outcome(
                OutcomeClass.GRADER_ERROR,
                task_id=task_id,
                run_id=run_id,
                reason="evaluator returned no checks",
            )
        if failed:
            return self.outcome(
                OutcomeClass.AGENT_FAILURE,
                task_id=task_id,
                run_id=run_id,
                reason=f"{len(failed)} execution checks failed",
                fields=failed,
            )
        return self.outcome(OutcomeClass.AGENT_SUCCESS, task_id=task_id, run_id=run_id)


class ExternalBenchmarkAdapter(FileTaskAdapter):
    """Shared plumbing for optional external benchmarks; subclasses add domain rules."""

    def __init__(
        self, config: BenchmarkConfig, backend: ExternalBackend, root: str | Path = "."
    ) -> None:
        if config.benchmark_version is None or config.task_source is None:
            raise AdapterError(f"{self.adapter_id} needs a pinned version and task_source")
        if config.grader_source is None:
            raise AdapterError(f"{self.adapter_id} needs a separate grader_source")
        if config.requirements.get("pin_image") and not isinstance(backend.image, ImagePin):
            raise AdapterError("pin_image requires the backend to declare an ImagePin")
        self.backend = backend
        self.environment_version = backend.backend_version
        self.grader = ExecutionGrader(
            f"{self.adapter_id}_{backend.backend_id}", backend.backend_version
        )
        self._load_tasks(
            Path(root),
            config.benchmark_id,
            config.benchmark_version,
            config.task_source,
            config.grader_source,
        )
        self._live: list[weakref.ref[ExternalEnvironment]] = []
        self._details: dict[str, dict[str, Any]] = {}
        self._results: dict[str, BackendResult] = {}
        for tid in self._public:
            self.validate_task(tid, self._context(tid).metadata)

    def validate_task(self, task_id: str, metadata: Mapping[str, Any]) -> None:
        """Subclass hook: reject tasks missing benchmark-specific public metadata."""

    def session_setup(self, task_id: str) -> dict[str, Any]:
        return dict(self._context(task_id).metadata.get("setup", {}))

    def reset_environment(self, task_id: str, seed: int) -> Environment:
        env = ExternalEnvironment(self.backend, task_id, self.session_setup(task_id), seed)
        self._live = [r for r in self._live if r() is not None] + [weakref.ref(env)]
        return env

    def _final_env(self, state_hash: str) -> ExternalEnvironment | None:
        for ref in reversed(self._live):
            env = ref()
            if env is not None and env.state_hash() == state_hash:
                return env
        return None

    def extra_details(self, submission: RunSubmission) -> dict[str, Any]:
        return {}

    def _grade_with(self, submission: RunSubmission, hidden: HiddenGraderState) -> GraderOutcome:
        env = self._final_env(submission.final_environment_hash or "")
        if env is None:
            result = BackendResult(setup_ok=True, evaluated=False, error="final session not found")
        elif env.session is None:
            result = BackendResult(setup_ok=False, evaluated=False, error=env.setup_error)
        else:
            try:
                result = self.backend.evaluate(env.session, hidden.expected)
            except Exception as exc:  # noqa: BLE001 - evaluator crash is a grader error
                result = BackendResult(
                    setup_ok=True, evaluated=False, error=f"evaluator crashed: {type(exc).__name__}"
                )
            finally:
                env.session.close()
        self._results[submission.run_id] = result
        self._details[submission.run_id] = {
            "backend": f"{self.backend.backend_id}@{self.backend.backend_version}",
            "image": self.backend.image.image_id,
            "image_digest": self.backend.image.digest,
            "app_versions": dict(self.backend.image.app_versions),
            "stage": result.stage,
            "checks_passed": sum(result.checks.values()),
            "checks_total": len(result.checks),
            "evaluator_runtime_s": result.runtime_s,
            **self.extra_details(submission),
        }
        return self.grader.grade(
            task_id=submission.task.task_id,
            run_id=submission.run_id,
            hidden=hidden,
            output={"result": result},
        )

    def grade(self, submission: RunSubmission) -> GraderOutcome:
        return self._grade_with(submission, self._hidden_state(submission.task))

    def grade_variant(self, submission: RunSubmission, hidden: HiddenGraderState) -> GraderOutcome:
        if hidden.ref != submission.task:
            raise AdapterError("variant gold belongs to a different task")
        return self._grade_with(submission, hidden)

    def grading_details(self, run_id: str) -> dict[str, Any] | None:
        return self._details.get(run_id)
