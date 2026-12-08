"""SWE-bench Verified adapter skeleton (Task 7.3).

Integrates the 500-instance human-validated *Verified* subset through a
pluggable, version-pinned ``SweHarness``. AgentProof does not vendor the
dataset, Docker images, or the official harness; users provide a local export
and a harness implementation (e.g. one wrapping the official evaluation).

Separation of halves:

* agent-visible ``task_source`` records: ``task_id`` (instance id),
  ``instruction`` (problem statement), ``repo``, ``base_commit``, ``version``,
  ``environment_setup_commit``; hints are excluded unless explicitly allowed;
* grader-only ``grader_source`` records: ``expected`` with ``fail_to_pass``,
  ``pass_to_pass`` and the harness ``test_spec``. The gold ``patch`` and
  ``test_patch`` must never appear in public records (rejected).

Integrity guards from the config:

* ``requirements.pin_harness_version`` and ``pin_agent_scaffold`` must be true;
  the harness id/version become the grader id/version in the benchmark
  metadata, so results from different harness versions are not comparable;
* ``subset: verified`` and ``expected_instances`` must match the loaded count
  (500 for the real subset; fixtures declare their own size);
* ``guards.isolate_repo_per_run`` — every reset prepares a fresh isolated
  workspace through the harness (``prepare``); ``guards.no_public_solution_retrieval``
  — the environment exposes no web/retrieval tools.

The agent edits the repository through ``list_files``/``read_file``/``write_file``
tools and finishes with ``{"patch": <unified diff>}`` (``diff`` tool helps).
Grading applies the patch in a fresh workspace and runs the hidden tests.
"""

from __future__ import annotations

import difflib
import re
from abc import ABC, abstractmethod
from collections.abc import Mapping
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
from agentproof.benchmarks.file_tasks import FileTaskAdapter
from agentproof.config.models import BenchmarkConfig
from agentproof.domain.base import DomainModel, sha256_hex
from agentproof.domain.benchmark import HiddenGraderState, HiddenStateLeakError
from agentproof.domain.grading import GraderOutcome, OutcomeClass
from agentproof.grading.base import Grader

VERIFIED_SIZE = 500
SWE_HIDDEN_FIELDS = frozenset(
    {"patch", "test_patch", "FAIL_TO_PASS", "PASS_TO_PASS", "fail_to_pass", "pass_to_pass"}
)
TOOLS = (
    ToolSpec(name="list_files", description="List repository files."),
    ToolSpec(name="read_file", input_schema={"path": "string"}),
    ToolSpec(
        name="write_file", input_schema={"path": "string", "content": "string"}, side_effect="write"
    ),
    ToolSpec(name="diff", description="Unified diff of the workspace against base_commit."),
)


# -- unified diff helpers -----------------------------------------------------


def make_patch(before: Mapping[str, str], after: Mapping[str, str]) -> str:
    chunks: list[str] = []
    for path in sorted(set(before) | set(after)):
        a, b = before.get(path, ""), after.get(path, "")
        if a != b:
            chunks.extend(
                difflib.unified_diff(
                    a.splitlines(keepends=True),
                    b.splitlines(keepends=True),
                    fromfile=f"a/{path}",
                    tofile=f"b/{path}",
                )
            )
    return "".join(chunks)


HUNK = re.compile(r"^@@ -(\d+)(?:,(\d+))? \+(\d+)(?:,(\d+))? @@")


class PatchError(ValueError):
    pass


def apply_patch(files: Mapping[str, str], patch: str) -> dict[str, str]:
    """Apply a unified diff (as produced by ``make_patch``/git) to in-memory files."""
    out = dict(files)
    lines = patch.splitlines(keepends=True)
    i = 0
    while i < len(lines):
        if not lines[i].startswith("--- "):
            i += 1
            continue
        if i + 1 >= len(lines) or not lines[i + 1].startswith("+++ "):
            raise PatchError("malformed file header")
        path = lines[i + 1][4:].strip().removeprefix("b/")
        original = out.get(path, "").splitlines(keepends=True)
        result: list[str] = []
        cursor = 0
        i += 2
        while i < len(lines) and lines[i].startswith("@@"):
            m = HUNK.match(lines[i])
            if not m:
                raise PatchError("malformed hunk header")
            old_len = int(m.group(2) if m.group(2) is not None else 1)
            new_len = int(m.group(4) if m.group(4) is not None else 1)
            start = int(m.group(1)) - 1 if old_len else int(m.group(1))
            if start < cursor:
                raise PatchError(f"overlapping hunks in {path}")
            result.extend(original[cursor:start])
            cursor = start
            i += 1
            while (old_len or new_len) and i < len(lines):
                tag, body = lines[i][:1], lines[i][1:]
                i += 1
                if tag == "\\":
                    continue
                if tag in (" ", "-"):
                    if cursor >= len(original) or original[cursor].rstrip("\n") != body.rstrip(
                        "\n"
                    ):
                        raise PatchError(f"patch does not apply to {path}")
                    if tag == " ":
                        result.append(original[cursor])
                        new_len -= 1
                    cursor += 1
                    old_len -= 1
                elif tag == "+":
                    result.append(body)
                    new_len -= 1
                else:
                    raise PatchError(f"malformed hunk line in {path}")
            if old_len or new_len:
                raise PatchError(f"truncated hunk in {path}")
        result.extend(original[cursor:])
        out[path] = "".join(result)
    return out


# -- harness ------------------------------------------------------------------


class HarnessResult(DomainModel):
    setup_ok: bool
    patch_applied: bool
    tests_ran: bool
    fail_to_pass: dict[str, bool] = {}
    pass_to_pass: dict[str, bool] = {}
    runtime_s: float = 0.0
    log_hash: str = ""
    error: str = ""

    @property
    def stage(self) -> str:
        if not self.setup_ok:
            return "setup_failed"
        if not self.patch_applied:
            return "patch_failed"
        if not self.tests_ran:
            return "tests_not_run"
        return "resolved" if self.resolved else "unresolved"

    def summary(self) -> dict[str, Any]:
        """Counts only: hidden test identifiers never leave the grader."""
        return {
            "stage": self.stage,
            "fail_to_pass_passed": sum(self.fail_to_pass.values()),
            "fail_to_pass_total": len(self.fail_to_pass),
            "pass_to_pass_passed": sum(self.pass_to_pass.values()),
            "pass_to_pass_total": len(self.pass_to_pass),
            "harness_runtime_s": self.runtime_s,
            "log_hash": self.log_hash,
        }

    @property
    def resolved(self) -> bool:
        return (
            self.setup_ok
            and self.patch_applied
            and self.tests_ran
            and all(self.fail_to_pass.values())
            and all(self.pass_to_pass.values())
        )


class SweHarness(ABC):
    harness_id: str
    harness_version: int

    @abstractmethod
    def repository(self, instance_id: str, base_commit: str) -> dict[str, str]:
        """Files of a fresh, isolated checkout at ``base_commit``."""

    @abstractmethod
    def evaluate(
        self, instance_id: str, base_commit: str, patch: str, expected: Mapping[str, Any]
    ) -> HarnessResult:
        """Apply ``patch`` to a fresh checkout and run the hidden tests."""


class FixtureHarness(SweHarness):
    """Deterministic offline harness over fixture repositories (not the official one).

    Fixture tests are ``{"file": path, "contains": text}`` checks: a test passes
    when the file contains the text.
    """

    harness_id = "fixture_harness"
    harness_version = 1

    def __init__(self, repos_dir: Path) -> None:
        self.repos_dir = repos_dir

    def repository(self, instance_id: str, base_commit: str) -> dict[str, str]:
        root = self.repos_dir / instance_id
        if not root.is_dir():
            raise EnvironmentFailure(f"no checkout for {instance_id}")
        return {
            p.relative_to(root).as_posix(): p.read_text(encoding="utf-8")
            for p in sorted(root.rglob("*"))
            if p.is_file()
        }

    def evaluate(
        self, instance_id: str, base_commit: str, patch: str, expected: Mapping[str, Any]
    ) -> HarnessResult:
        try:
            files = self.repository(instance_id, base_commit)
        except EnvironmentFailure as exc:
            return HarnessResult(
                setup_ok=False, patch_applied=False, tests_ran=False, error=str(exc)
            )
        try:
            patched = apply_patch(files, patch)
        except PatchError as exc:
            return HarnessResult(
                setup_ok=True, patch_applied=False, tests_ran=False, error=str(exc)
            )
        spec = expected.get("test_spec", {})

        def run(test_id: str) -> bool:
            test = spec[test_id]
            return str(test["contains"]) in patched.get(str(test["file"]), "")

        try:
            f2p = {t: run(t) for t in expected.get("fail_to_pass", [])}
            p2p = {t: run(t) for t in expected.get("pass_to_pass", [])}
        except KeyError as exc:
            return HarnessResult(
                setup_ok=True, patch_applied=True, tests_ran=False, error=f"missing test spec {exc}"
            )
        return HarnessResult(
            setup_ok=True,
            patch_applied=True,
            tests_ran=True,
            fail_to_pass=f2p,
            pass_to_pass=p2p,
            log_hash=sha256_hex([f2p, p2p]),
        )


class SweHarnessGrader(Grader):
    def __init__(self, harness: SweHarness, base_commits: Mapping[str, str]) -> None:
        self.harness = harness
        self.grader_id = f"swebench_{harness.harness_id}"
        self.grader_version = harness.harness_version
        self.base_commits = dict(base_commits)
        self.last_result: dict[str, HarnessResult] = {}

    def _grade(
        self, *, task_id: str, run_id: str, hidden: HiddenGraderState, output: Any
    ) -> GraderOutcome:
        patch = output.get("patch") if isinstance(output, Mapping) else None
        if not isinstance(patch, str) or not patch.strip():
            return self.outcome(
                OutcomeClass.AGENT_FAILURE,
                task_id=task_id,
                run_id=run_id,
                reason="empty or missing patch",
                fields=("patch",),
            )
        result = self.harness.evaluate(task_id, self.base_commits[task_id], patch, hidden.expected)
        self.last_result[run_id] = result
        if not result.setup_ok:
            return self.outcome(
                OutcomeClass.ENVIRONMENT_ERROR,
                task_id=task_id,
                run_id=run_id,
                reason="harness setup failed",
            )
        if not result.patch_applied:
            return self.outcome(
                OutcomeClass.AGENT_FAILURE,
                task_id=task_id,
                run_id=run_id,
                reason="patch does not apply",
                fields=("patch",),
            )
        if not result.tests_ran:
            return self.outcome(
                OutcomeClass.GRADER_ERROR,
                task_id=task_id,
                run_id=run_id,
                reason="harness could not run tests",
            )
        if result.resolved:
            return self.outcome(OutcomeClass.AGENT_SUCCESS, task_id=task_id, run_id=run_id)
        failed = sorted(
            [t for t, ok in result.fail_to_pass.items() if not ok]
            + [t for t, ok in result.pass_to_pass.items() if not ok]
        )
        return self.outcome(
            OutcomeClass.AGENT_FAILURE,
            task_id=task_id,
            run_id=run_id,
            reason=f"{len(failed)} hidden tests failed",
        )


class SweWorkspace(Environment):
    """A fresh, isolated in-memory workspace for one run."""

    def __init__(self, files: Mapping[str, str]) -> None:
        self.base = dict(files)
        self.files = dict(files)
        self.calls = 0

    def tool_specs(self) -> tuple[ToolSpec, ...]:
        return TOOLS

    def call_tool(self, name: str, args: Mapping[str, Any]) -> Any:
        self.calls += 1
        if name == "list_files":
            return {"files": sorted(self.files)}
        if name == "read_file":
            path = str(args.get("path", ""))
            if path not in self.files:
                raise ValueError(f"no such file {path!r}")
            return {"path": path, "content": self.files[path]}
        if name == "write_file":
            path, content = str(args.get("path", "")), args.get("content")
            if not path or not isinstance(content, str) or path.startswith(("/", "..")):
                raise ValueError("write_file needs a relative path and string content")
            self.files[path] = content
            return {"path": path, "written": len(content)}
        if name == "diff":
            return {"patch": make_patch(self.base, self.files)}
        raise ValueError(f"unknown tool {name!r}")

    def state_snapshot(self) -> dict[str, Any]:
        return {
            "files": {p: sha256_hex(c) for p, c in sorted(self.files.items())},
            "calls": self.calls,
        }


@register_adapter("swebench")
class SweBenchAdapter(FileTaskAdapter):
    adapter_id = "swebench"
    adapter_version = 1
    declares_write_tools = True
    supported_capabilities = frozenset(
        {
            Capability.DETERMINISTIC_RESET,
            Capability.EXACT_GRADER,
            Capability.ENVIRONMENT_SNAPSHOT,
            Capability.TOOL_SCHEMA_INSTRUMENTATION,
            Capability.FAULT_INJECTION,
            Capability.COST_CAPTURE,
            Capability.TRAJECTORY_CAPTURE,
        }
    )

    def __init__(
        self, config: BenchmarkConfig, harness: SweHarness, root: str | Path = "."
    ) -> None:
        req, guards = config.requirements, config.guards
        if not (req.get("pin_harness_version") and req.get("pin_agent_scaffold")):
            raise AdapterError("SWE-bench needs pin_harness_version and pin_agent_scaffold")
        if not (guards.get("isolate_repo_per_run") and guards.get("no_public_solution_retrieval")):
            raise AdapterError(
                "SWE-bench needs isolate_repo_per_run and no_public_solution_retrieval"
            )
        if config.subset != "verified":
            raise AdapterError("only the verified subset is supported")
        if (
            config.benchmark_version is None
            or config.task_source is None
            or config.grader_source is None
        ):
            raise AdapterError("SWE-bench needs a pinned version and separate task/grader sources")
        self.harness = harness
        self._load_tasks(
            Path(root),
            config.benchmark_id,
            config.benchmark_version,
            config.task_source,
            config.grader_source,
        )
        expected = config.expected_instances or VERIFIED_SIZE
        if len(self._public) != expected:
            raise AdapterError(
                f"verified subset has {len(self._public)} instances, expected {expected}"
            )
        commits = {}
        for tid, (ctx, _) in self._public.items():
            leaked = sorted(SWE_HIDDEN_FIELDS & (set(ctx.metadata) | set(ctx.inputs)))
            if leaked:
                raise HiddenStateLeakError(f"SWE-bench instance {tid!r} exposes {leaked}")
            if "hints_text" in ctx.metadata and not config.reliability.get("allow_hints"):
                raise HiddenStateLeakError(f"{tid!r} includes hints_text; hints are disabled")
            for key in ("repo", "base_commit"):
                if not ctx.metadata.get(key):
                    raise AdapterError(f"instance {tid!r} lacks {key}")
            commits[tid] = str(ctx.metadata["base_commit"])
        self.swe_grader = SweHarnessGrader(harness, commits)
        self.grader = self.swe_grader

    def grading_details(self, run_id: str) -> dict[str, Any] | None:
        result = self.swe_grader.last_result.get(run_id)
        details: dict[str, Any] = {
            "harness_id": self.harness.harness_id,
            "harness_version": self.harness.harness_version,
        }
        details.update(result.summary() if result else {"stage": "no_patch"})
        return details

    def reset_environment(self, task_id: str, seed: int) -> Environment:
        ctx = self._context(task_id)
        return SweWorkspace(self.harness.repository(task_id, str(ctx.metadata["base_commit"])))
