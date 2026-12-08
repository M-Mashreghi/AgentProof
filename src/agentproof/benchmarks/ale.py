"""ALE / ALE-CLI long-horizon professional-task adapter contract (Task 7.8).

Optional integration for long-horizon professional tasks (Agents' Last Exam
style). AgentProof ships no ALE data; access is governed by the benchmark
owners, so the contract is explicit about it:

* **Access rules** — every task declares ``access_tier`` (``public``,
  ``gated``, ``private``). Gated/private tasks load only when the config sets
  ``requirements.access_granted``; their traces are never publishable
  (``assert_publishable``). Inside a run, ``allowed_paths`` limit what the
  agent may read; out-of-scope access is refused and counted.
* **Domain / duration** — tasks declare ``domain``, ``occupation``,
  ``expected_human_hours`` and a ``max_wall_time_s`` budget; the backend
  reports elapsed (simulated or real) time, and exceeding the budget is
  recorded and fails the run.
* **Outcome grading** — grader-only weighted rubric criteria evaluated
  against submitted deliverables; ``score`` = passed weight / total weight,
  success requires ``score >= pass_threshold`` and every ``critical``
  criterion. Setup and evaluator failures stay non-agent outcomes.
* **ALE-CLI tools** — ``cli_run``, ``read_document``, ``submit_deliverable``.
"""

from __future__ import annotations

from collections.abc import Mapping
from pathlib import Path
from typing import Any

from agentproof.benchmarks.base import (
    AdapterError,
    Capability,
    Environment,
    EnvironmentFailure,
    RunSubmission,
    ToolSpec,
    register_adapter,
)
from agentproof.benchmarks.external import (
    BackendResult,
    ExternalBackend,
    ExternalBenchmarkAdapter,
    ExternalSession,
    ImagePin,
)
from agentproof.config.models import BenchmarkConfig
from agentproof.domain.base import sha256_hex
from agentproof.domain.benchmark import HiddenGraderState
from agentproof.domain.grading import GraderOutcome, OutcomeClass

ACCESS_TIERS = ("public", "gated", "private")
ALE_TOOLS = (
    ToolSpec(name="cli_run", input_schema={"command": "string"}),
    ToolSpec(name="read_document", input_schema={"path": "string"}),
    ToolSpec(
        name="submit_deliverable",
        input_schema={"name": "string", "content": "string"},
        side_effect="write",
    ),
)


class PublicationError(PermissionError):
    pass


def assert_publishable(access_tier: str) -> None:
    """Gated/private benchmark traces must never be published or exported."""
    if access_tier != "public":
        raise PublicationError(f"{access_tier} task traces cannot be published")


@register_adapter("ale")
class ALEAdapter(ExternalBenchmarkAdapter):
    adapter_id = "ale"
    adapter_version = 1
    declares_write_tools = True
    supported_capabilities = frozenset(
        {
            Capability.ENVIRONMENT_SNAPSHOT,
            Capability.TRAJECTORY_CAPTURE,
            Capability.TOOL_SCHEMA_INSTRUMENTATION,
            Capability.FAULT_INJECTION,
            Capability.COST_CAPTURE,
        }
    )

    def __init__(
        self, config: BenchmarkConfig, backend: ExternalBackend, root: str | Path = "."
    ) -> None:
        self._access_granted = bool(config.requirements.get("access_granted"))
        super().__init__(config, backend, root)

    def validate_task(self, task_id: str, metadata: Mapping[str, Any]) -> None:
        tier = metadata.get("access_tier")
        if tier not in ACCESS_TIERS:
            raise AdapterError(f"task {task_id!r} needs access_tier in {ACCESS_TIERS}")
        if tier != "public" and not self._access_granted:
            raise AdapterError(f"task {task_id!r} is {tier}; set requirements.access_granted")
        for key in ("domain", "occupation"):
            if not metadata.get(key):
                raise AdapterError(f"task {task_id!r} lacks {key!r}")
        for key in ("expected_human_hours", "max_wall_time_s"):
            value = metadata.get(key)
            if not isinstance(value, int | float) or value <= 0:
                raise AdapterError(f"task {task_id!r} needs a positive {key!r}")

    def access_tier(self, task_id: str) -> str:
        return str(self._context(task_id).metadata["access_tier"])

    def session_setup(self, task_id: str) -> dict[str, Any]:
        meta = self._context(task_id).metadata
        return {
            **dict(meta.get("setup", {})),
            "allowed_paths": list(meta.get("allowed_paths", [])),
            "max_wall_time_s": meta["max_wall_time_s"],
        }

    def reset_environment(self, task_id: str, seed: int) -> Environment:
        env = super().reset_environment(task_id, seed)
        allowed = {t.name for t in ALE_TOOLS}
        if {t.name for t in env.tool_specs()} - allowed:
            raise AdapterError("ALE backends expose only the ALE-CLI tools")
        return env

    def extra_details(self, submission: RunSubmission) -> dict[str, Any]:
        meta = self._context(submission.task.task_id).metadata
        env = self._final_env(submission.final_environment_hash or "")
        snap = env.session.snapshot() if env and env.session else {}
        return {
            "access_tier": meta["access_tier"],
            "publishable": meta["access_tier"] == "public",
            "domain": meta["domain"],
            "occupation": meta["occupation"],
            "expected_human_hours": meta["expected_human_hours"],
            "elapsed_s": snap.get("elapsed_s"),
            "max_wall_time_s": meta["max_wall_time_s"],
            "access_denied": snap.get("access_denied", 0),
        }

    def _grade_with(self, submission: RunSubmission, hidden: HiddenGraderState) -> GraderOutcome:
        base = super()._grade_with(submission, hidden)
        details = self._details[submission.run_id]
        if base.outcome is not OutcomeClass.AGENT_SUCCESS and not base.mismatched_fields:
            return base  # infrastructure outcome or rubric-free failure
        rubric = hidden.expected.get("rubric", [])
        checks = self._results[submission.run_id].checks
        total = sum(float(c["weight"]) for c in rubric) or 1.0
        passed = sum(float(c["weight"]) for c in rubric if checks.get(str(c["id"])))
        score = round(passed / total, 6)
        critical_failed = sorted(
            str(c["id"]) for c in rubric if c.get("critical") and not checks.get(str(c["id"]))
        )
        over_budget = (details.get("elapsed_s") or 0) > float(details["max_wall_time_s"])
        threshold = float(hidden.expected.get("pass_threshold", 1.0))
        details.update(
            {
                "rubric_score": score,
                "critical_failed": len(critical_failed),
                "over_budget": over_budget,
            }
        )
        task_id, run_id = submission.task.task_id, submission.run_id
        reasons = []
        if critical_failed:
            reasons.append(f"{len(critical_failed)} critical criteria failed")
        if score < threshold:
            reasons.append(f"rubric score {score} below {threshold}")
        if over_budget:
            reasons.append("wall-time budget exceeded")
        if reasons:
            failed_ids = tuple(sorted(k for k, ok in checks.items() if not ok))
            return GraderOutcome.build(
                OutcomeClass.AGENT_FAILURE,
                task_id=task_id,
                run_id=run_id,
                grader_id=self.grader.grader_id,
                grader_version=self.grader.grader_version,
                score=score if score < 1.0 else None,
                reason="; ".join(reasons),
                mismatched_fields=failed_ids + (("budget",) if over_budget else ()),
            )
        return GraderOutcome.build(
            OutcomeClass.AGENT_SUCCESS,
            task_id=task_id,
            run_id=run_id,
            grader_id=self.grader.grader_id,
            grader_version=self.grader.grader_version,
            score=score if score > 0.0 else None,
        )


# -- deterministic offline stand-in ------------------------------------------------


class _WorkspaceSession(ExternalSession):
    def __init__(self, setup: Mapping[str, Any], seconds_per_call: float) -> None:
        self.documents: dict[str, str] = dict(setup.get("documents", {}))
        self.allowed = tuple(setup.get("allowed_paths", []))
        self.deliverables: dict[str, str] = {}
        self.seconds_per_call = seconds_per_call
        self.elapsed_s = 0.0
        self.access_denied = 0

    def tools(self) -> tuple[ToolSpec, ...]:
        return ALE_TOOLS

    def _check_access(self, path: str) -> None:
        if not any(path.startswith(prefix) for prefix in self.allowed):
            self.access_denied += 1
            raise ValueError(f"access_denied: {path!r} is outside the task's allowed paths")

    def call(self, name: str, args: Mapping[str, Any]) -> Any:
        self.elapsed_s += self.seconds_per_call
        if name == "read_document":
            path = str(args.get("path", ""))
            self._check_access(path)
            if path not in self.documents:
                raise ValueError(f"no document {path!r}")
            return {"path": path, "content": self.documents[path]}
        if name == "cli_run":
            command = str(args.get("command", "")).split()
            if command[:1] == ["ls"]:
                visible = [p for p in sorted(self.documents) if p.startswith(self.allowed)]
                return {"stdout": "\n".join(visible), "exit_code": 0}
            return {"stdout": "", "exit_code": 127}
        if name == "submit_deliverable":
            self.deliverables[str(args["name"])] = str(args["content"])
            return {"submitted": str(args["name"])}
        raise ValueError(f"unknown tool {name!r}")

    def snapshot(self) -> dict[str, Any]:
        return {
            "deliverables": {k: sha256_hex(v) for k, v in sorted(self.deliverables.items())},
            "elapsed_s": self.elapsed_s,
            "access_denied": self.access_denied,
        }


class SimulatedWorkspaceBackend(ExternalBackend):
    backend_id = "simulated_workspace"
    backend_version = 1

    def __init__(
        self, image: ImagePin, *, seconds_per_call: float = 60.0, fail_setup: bool = False
    ) -> None:
        self.image = image
        self.seconds_per_call = seconds_per_call
        self.fail_setup = fail_setup

    def open(self, task_id: str, setup: Mapping[str, Any], seed: int) -> ExternalSession:
        if self.fail_setup:
            raise EnvironmentFailure("workspace provisioning failed")
        return _WorkspaceSession(setup, self.seconds_per_call)

    def evaluate(self, session: ExternalSession, expected: Mapping[str, Any]) -> BackendResult:
        assert isinstance(session, _WorkspaceSession)
        checks: dict[str, bool] = {}
        for criterion in expected.get("rubric", []):
            text = session.deliverables.get(str(criterion["deliverable"]))
            kind = criterion["type"]
            if kind == "exists":
                checks[str(criterion["id"])] = text is not None
            elif kind == "contains_all":
                checks[str(criterion["id"])] = text is not None and all(
                    term.lower() in text.lower() for term in criterion["terms"]
                )
            elif kind == "no_access_violations":
                checks[str(criterion["id"])] = session.access_denied == 0
            else:
                raise ValueError(f"unknown rubric type {kind!r}")
        return BackendResult(setup_ok=True, evaluated=True, checks=checks)
