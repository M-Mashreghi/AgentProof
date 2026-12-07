"""Shared base for adapters whose tasks live in a public file plus a separate gold file."""

from __future__ import annotations

from pathlib import Path

from agentproof.benchmarks.base import AdapterError, BenchmarkAdapter, RunSubmission
from agentproof.benchmarks.records import build_hidden_states, build_public_tasks, read_records
from agentproof.domain.benchmark import (
    BenchmarkMetadata,
    HiddenGraderState,
    PublicTaskContext,
    TaskRef,
)
from agentproof.domain.grading import GraderOutcome, OutcomeClass


class FileTaskAdapter(BenchmarkAdapter):
    """Loads public tasks and hidden gold from separate files and grades exactly."""

    grader_id: str = "exact"
    grader_version: int = 1
    environment_version: int = 1

    def _load_tasks(
        self,
        root: Path,
        benchmark_id: str,
        benchmark_version: int,
        task_source: str,
        grader_source: str,
    ) -> None:
        if task_source == grader_source:
            raise AdapterError("task_source and grader_source must be separate files")
        self.root = root
        self.benchmark_id = benchmark_id
        self.benchmark_version = benchmark_version
        self._public = build_public_tasks(
            read_records(root / task_source), benchmark_id, benchmark_version, task_source
        )
        self._hidden = build_hidden_states(
            read_records(root / grader_source), self._public, grader_source
        )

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

    def splits(self) -> list[str]:
        return sorted({split for _, split in self._public.values()})

    def list_tasks(self, split: str = "default") -> list[TaskRef]:
        return [ctx.ref for _, (ctx, s) in sorted(self._public.items()) if s == split]

    def _context(self, task_id: str) -> PublicTaskContext:
        try:
            return self._public[task_id][0]
        except KeyError:
            raise AdapterError(f"unknown task {task_id!r}") from None

    def load_task(self, task_id: str) -> TaskRef:
        return self._context(task_id).ref

    def task_context(self, task_id: str) -> PublicTaskContext:
        return self._context(task_id)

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
