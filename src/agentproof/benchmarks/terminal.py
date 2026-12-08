"""TUA-Bench terminal-use adapter contract (Task 7.7).

Optional terminal-use integration on pinned containers. AgentProof ships no
TUA-Bench data or images; a user-supplied ``ExternalBackend`` runs commands in
an isolated, digest-pinned container per run. The contract:

* **Tool** — ``shell_exec(command)`` returns ``{stdout, stderr, exit_code}``
  (output truncated to ``MAX_OUTPUT`` characters); no other tools.
* **Pinned containers** — ``requirements.pin_image`` is mandatory and every
  task's public ``container`` must equal the backend image id; tasks declare a
  ``timeout_s`` budget.
* **Repeated runs / all-k** — terminal tasks are flaky by nature (network,
  timing), so ``terminal_reliability`` reports pass@1, pass^k (all-k) and the
  all-runs indicator per task from independent repeated runs, with
  infrastructure failures excluded from attempts.

``SimulatedShellBackend`` is a deterministic in-memory shell (a handful of
commands) with an optional seeded transient-failure rate, used only to test
the contract.
"""

from __future__ import annotations

import random
import shlex
from collections.abc import Iterable, Mapping
from pathlib import Path
from typing import Any

from agentproof.benchmarks.base import (
    AdapterError,
    Capability,
    Environment,
    EnvironmentFailure,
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
from agentproof.domain.base import DomainModel, sha256_hex
from agentproof.reliability.all_k import TaskAllK, task_all_k
from agentproof.reliability.capability import pass_at_k
from agentproof.reliability.observations import RunObservation, group_by_task

MAX_OUTPUT = 4000
SHELL_TOOL = ToolSpec(
    name="shell_exec",
    description="Run one shell command in the task container.",
    input_schema={"command": "string"},
    side_effect="write",
)


@register_adapter("terminal")
class TerminalBenchAdapter(ExternalBenchmarkAdapter):
    adapter_id = "terminal"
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
        if not config.requirements.get("pin_image"):
            raise AdapterError("terminal benchmarks require requirements.pin_image")
        if not config.reliability.get("repeated_runs"):
            raise AdapterError("terminal benchmarks require reliability.repeated_runs")
        self._image_id = backend.image.image_id
        super().__init__(config, backend, root)

    def validate_task(self, task_id: str, metadata: Mapping[str, Any]) -> None:
        if metadata.get("container") != self._image_id:
            raise AdapterError(
                f"task {task_id!r} expects container {metadata.get('container')!r}, "
                f"backend pins {self._image_id!r}"
            )
        timeout = metadata.get("timeout_s")
        if not isinstance(timeout, int | float) or timeout <= 0:
            raise AdapterError(f"task {task_id!r} needs a positive timeout_s")

    def reset_environment(self, task_id: str, seed: int) -> Environment:
        env = super().reset_environment(task_id, seed)
        if {t.name for t in env.tool_specs()} - {SHELL_TOOL.name}:
            raise AdapterError("terminal backends expose only shell_exec")
        return env


class TerminalTaskReliability(DomainModel):
    task_id: str
    all_k: TaskAllK
    pass_at_1: float | None
    infrastructure_failures: int


def terminal_reliability(
    observations: Iterable[RunObservation], ks: tuple[int, ...] = (1, 3, 5)
) -> list[TerminalTaskReliability]:
    """Per-task pass@1, pass^k and all-runs indicator over independent repeats."""
    out = []
    for task_id, runs in sorted(group_by_task(observations).items()):
        allk = task_all_k(task_id, runs, ks)
        out.append(
            TerminalTaskReliability(
                task_id=task_id,
                all_k=allk,
                pass_at_1=pass_at_k(allk.n_attempts, allk.n_successes, 1),
                infrastructure_failures=sum(1 for r in runs if not r.is_attempt),
            )
        )
    return out


# -- deterministic offline stand-in ------------------------------------------------


class _ShellSession(ExternalSession):
    COMMANDS = ("ls", "cat", "echo", "mkdir", "rm", "wc")

    def __init__(self, files: Mapping[str, str], flaky: random.Random | None, rate: float):
        self.files = dict(files)
        self.flaky, self.rate = flaky, rate
        self.history: list[str] = []

    def tools(self) -> tuple[ToolSpec, ...]:
        return (SHELL_TOOL,)

    def _run(self, argv: list[str]) -> tuple[str, str, int]:
        cmd, args = argv[0], argv[1:]
        if cmd == "ls":
            return "\n".join(sorted(self.files)) + "\n", "", 0
        if cmd == "cat":
            missing = [a for a in args if a not in self.files]
            if missing:
                return "", f"cat: {missing[0]}: No such file\n", 1
            return "".join(self.files[a] for a in args), "", 0
        if cmd == "wc" and args[:1] == ["-l"] and len(args) == 2 and args[1] in self.files:
            return f"{self.files[args[1]].count(chr(10))} {args[1]}\n", "", 0
        if cmd == "rm" and len(args) == 1 and args[0] in self.files:
            del self.files[args[0]]
            return "", "", 0
        if cmd == "echo":
            if len(args) >= 2 and args[-2] in (">", ">>"):
                text, op, target = " ".join(args[:-2]) + "\n", args[-2], args[-1]
                self.files[target] = (self.files.get(target, "") if op == ">>" else "") + text
                return "", "", 0
            return " ".join(args) + "\n", "", 0
        return "", f"{cmd}: command not available in sandbox\n", 127

    def call(self, name: str, args: Mapping[str, Any]) -> Any:
        if name != SHELL_TOOL.name:
            raise ValueError(f"unknown tool {name!r}")
        command = str(args.get("command", "")).strip()
        if not command:
            raise ValueError("empty command")
        self.history.append(command)
        if self.flaky is not None and self.flaky.random() < self.rate:
            return {"stdout": "", "stderr": "transient: resource busy\n", "exit_code": 75}
        try:
            argv = shlex.split(command)
        except ValueError as exc:
            return {"stdout": "", "stderr": f"parse error: {exc}\n", "exit_code": 2}
        stdout, stderr, code = self._run(argv)
        return {"stdout": stdout[:MAX_OUTPUT], "stderr": stderr[:MAX_OUTPUT], "exit_code": code}

    def snapshot(self) -> dict[str, Any]:
        return {
            "files": {k: sha256_hex(v) for k, v in sorted(self.files.items())},
            "commands": len(self.history),
        }


class SimulatedShellBackend(ExternalBackend):
    backend_id = "simulated_shell"
    backend_version = 1

    def __init__(
        self, image: ImagePin, *, transient_rate: float = 0.0, fail_setup: bool = False
    ) -> None:
        self.image = image
        self.transient_rate = transient_rate
        self.fail_setup = fail_setup

    def open(self, task_id: str, setup: Mapping[str, Any], seed: int) -> ExternalSession:
        if self.fail_setup:
            raise EnvironmentFailure("container failed to start")
        rng = random.Random(f"{task_id}:{seed}") if self.transient_rate else None
        return _ShellSession(setup.get("files", {}), rng, self.transient_rate)

    def evaluate(self, session: ExternalSession, expected: Mapping[str, Any]) -> BackendResult:
        assert isinstance(session, _ShellSession)
        checks: dict[str, bool] = {}
        for check in expected.get("checks", []):
            content = session.files.get(str(check["path"]))
            if check["type"] == "file_equals":
                checks[str(check["id"])] = content == check["value"]
            elif check["type"] == "file_absent":
                checks[str(check["id"])] = content is None
            else:
                raise ValueError(f"unknown check {check['type']!r}")
        return BackendResult(setup_ok=True, evaluated=True, checks=checks)
