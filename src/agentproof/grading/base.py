"""Grader interface.

A grader turns (hidden expected state, agent output) into a ``GraderOutcome``.
Graders are versioned: ``grader_id``/``grader_version`` are recorded in every
outcome, and ``fingerprint()`` hashes the grading logic settings so a changed
grader is a new evaluation version. Failures of the grader itself (missing or
malformed gold, internal errors) are ``grader_error`` outcomes, never agent
failures.
"""

from __future__ import annotations

from abc import ABC, abstractmethod
from typing import Any

from agentproof.domain.base import sha256_hex
from agentproof.domain.benchmark import HiddenGraderState
from agentproof.domain.grading import FailureSource, GraderOutcome, OutcomeClass


class GraderConfigError(ValueError):
    """Grader-only configuration is malformed (a grader error, not an agent error)."""


class Grader(ABC):
    grader_id: str
    grader_version: int

    def settings(self) -> dict[str, Any]:
        return {}

    def fingerprint(self) -> str:
        return sha256_hex(
            {"id": self.grader_id, "version": self.grader_version, "settings": self.settings()}
        )

    def outcome(
        self,
        cls: OutcomeClass,
        *,
        task_id: str,
        run_id: str,
        reason: str = "",
        fields: tuple[str, ...] = (),
        source: FailureSource | None = None,
    ) -> GraderOutcome:
        return GraderOutcome.build(
            cls,
            task_id=task_id,
            run_id=run_id,
            grader_id=self.grader_id,
            grader_version=self.grader_version,
            reason=reason,
            mismatched_fields=fields,
            failure_source=source,
        )

    def grade(
        self,
        *,
        task_id: str,
        run_id: str,
        hidden: HiddenGraderState | None,
        output: Any,
    ) -> GraderOutcome:
        """Grade one run; any unexpected grader exception becomes ``grader_error``."""
        if hidden is None:
            return self.outcome(
                OutcomeClass.GRADER_ERROR, task_id=task_id, run_id=run_id, reason="no gold state"
            )
        try:
            return self._grade(task_id=task_id, run_id=run_id, hidden=hidden, output=output)
        except GraderConfigError as exc:
            reason = f"grader configuration error: {exc}"
        except Exception as exc:  # noqa: BLE001 - a crashing grader must not blame the agent
            reason = f"grader crashed: {type(exc).__name__}"
        return self.outcome(
            OutcomeClass.GRADER_ERROR, task_id=task_id, run_id=run_id, reason=reason
        )

    @abstractmethod
    def _grade(
        self, *, task_id: str, run_id: str, hidden: HiddenGraderState, output: Any
    ) -> GraderOutcome: ...
