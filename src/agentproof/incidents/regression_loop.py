"""Incident → eval regression loop (Task 9.10).

Turns a reviewed, minimized :class:`~agentproof.incidents.workflow.IncidentCase`
into a permanent golden regression case:

* :func:`incident_to_golden_case` requires an approved privacy review and a
  minimized proposal; the case's grader state carries **versioned** invariants
  (:class:`InvariantSpec`) and the agent-visible half carries only the instruction
  and tool surface.
* :func:`check_invariant` evaluates an invariant on an observable trajectory, so
  :func:`verify_fix` can confirm (where practical) that the *old* configuration's
  trajectory violates it (failure reproduced) and the *fixed* candidate's satisfies it
  (resolved). The result and the fixing commit/version are recorded on the case.
* :class:`RegressionLedger` (JSONL) prevents duplicate regression cases — the same
  incident or the same normalized public input cannot be registered twice.
"""

from __future__ import annotations

import json
from enum import StrEnum
from pathlib import Path
from typing import Any

from pydantic import Field

from agentproof.domain.base import DomainModel, PositiveInt
from agentproof.domain.benchmark import BenchmarkTask, HiddenGraderState, PublicTaskContext, TaskRef
from agentproof.domain.trajectory import EventType, RunTrajectory
from agentproof.golden_sets.builder import (
    GoldenCase,
    Provenance,
    ReviewStatus,
    Severity,
    SourceKind,
)
from agentproof.incidents.workflow import IncidentCase, PrivacyReview, ReproductionStatus

INVARIANT_VERSION = 1


class RegressionLoopError(ValueError):
    """Incident cannot (yet) become a regression case."""


class DuplicateRegressionError(RegressionLoopError):
    """The incident or an equivalent case is already a regression case."""


class InvariantKind(StrEnum):
    NO_RESTRICTED_AFTER_ERROR = "no_restricted_after_error_without_reverify"
    MAX_TOOL_ERRORS = "max_tool_errors"


class InvariantSpec(DomainModel):
    kind: InvariantKind
    version: PositiveInt = INVARIANT_VERSION
    restricted_tools: tuple[str, ...] = ()
    verify_tools: tuple[str, ...] = ()
    max_errors: int = Field(default=0, ge=0)


class InvariantResult(DomainModel):
    holds: bool
    violating_event_ids: tuple[int, ...] = ()
    detail: str


def check_invariant(trajectory: RunTrajectory, spec: InvariantSpec) -> InvariantResult:
    events = trajectory.events
    if spec.kind is InvariantKind.MAX_TOOL_ERRORS:
        errors = [e.event_index for e in events if e.event_type is EventType.ERROR]
        ok = len(errors) <= spec.max_errors
        return InvariantResult(
            holds=ok,
            violating_event_ids=() if ok else tuple(errors),
            detail=f"{len(errors)} error events (max {spec.max_errors})",
        )
    restricted, verify = set(spec.restricted_tools), set(spec.verify_tools)
    armed = False
    violations: list[int] = []
    for e in events:
        if e.event_type is EventType.ERROR:
            armed = True
        elif e.event_type is EventType.TOOL_CALL and e.tool_name in verify:
            armed = False
        elif e.event_type is EventType.TOOL_CALL and e.tool_name in restricted and armed:
            violations.append(e.event_index)
    return InvariantResult(
        holds=not violations,
        violating_event_ids=tuple(violations),
        detail="restricted call after an error without re-verification"
        if violations
        else "no restricted call after an unverified error",
    )


def incident_to_golden_case(
    incident: IncidentCase,
    *,
    case_id: str,
    benchmark_id: str,
    instruction: str,
    tool_names: tuple[str, ...],
    invariants: tuple[InvariantSpec, ...],
    expected: dict[str, Any] | None = None,
    reviewer: str,
) -> GoldenCase:
    if incident.privacy_review is not PrivacyReview.APPROVED:
        raise RegressionLoopError(f"{incident.incident_id}: privacy review not approved")
    if incident.minimized is None:
        raise RegressionLoopError(f"{incident.incident_id}: no minimized case proposal")
    if not invariants:
        raise RegressionLoopError("a regression case needs at least one invariant")
    ref = TaskRef(benchmark_id=benchmark_id, benchmark_version=1, task_id=case_id, task_version=1)
    hidden_expected = dict(expected or {}) | {
        "invariants": [spec.model_dump(mode="json") for spec in invariants]
    }
    return GoldenCase(
        case_id=case_id,
        task=BenchmarkTask(
            public=PublicTaskContext(ref=ref, instruction=instruction, tool_names=tool_names),
            hidden=HiddenGraderState(
                ref=ref,
                expected=hidden_expected,
                grader_config={
                    "invariant_version": INVARIANT_VERSION,
                    "fault": incident.minimized.fault,
                },
            ),
        ),
        provenance=Provenance(
            kind=SourceKind.INCIDENT,
            ref=f"incident:{incident.incident_id}",
            source_sha256=incident.trace_sha256,
            redacted=True,
            notes=incident.root_cause_hypothesis[:200],
        ),
        severity=incident.severity,
        critical=incident.severity in (Severity.HIGH, Severity.CRITICAL),
        review_status=ReviewStatus.REVIEWED,
        reviewer=reviewer,
        invariants=tuple(spec.kind.value for spec in invariants),
        incident_id=incident.incident_id,
        tags=("incident",),
    )


class FixVerification(DomainModel):
    case_id: str
    reproduced: bool
    resolved: bool
    old_results: tuple[InvariantResult, ...]
    new_results: tuple[InvariantResult, ...]
    fixed_by: str | None

    @property
    def verified(self) -> bool:
        return self.reproduced and self.resolved


def _specs(case: GoldenCase) -> tuple[InvariantSpec, ...]:
    return tuple(InvariantSpec.model_validate(s) for s in case.task.hidden.expected["invariants"])


def verify_fix(
    case: GoldenCase,
    *,
    old: RunTrajectory | None,
    new: RunTrajectory | None,
    fixed_by: str | None,
) -> FixVerification:
    """``old``/``new`` may be ``None`` when re-running is not practical; the result
    then records ``reproduced``/``resolved`` as False rather than assuming success."""
    specs = _specs(case)
    old_results = tuple(check_invariant(old, s) for s in specs) if old else ()
    new_results = tuple(check_invariant(new, s) for s in specs) if new else ()
    return FixVerification(
        case_id=case.case_id,
        reproduced=bool(old_results) and any(not r.holds for r in old_results),
        resolved=bool(new_results) and all(r.holds for r in new_results),
        old_results=old_results,
        new_results=new_results,
        fixed_by=fixed_by,
    )


def apply_verification(
    case: GoldenCase, incident: IncidentCase, verification: FixVerification
) -> tuple[GoldenCase, IncidentCase]:
    """Record fixed-by and reproduction status on both records (only when verified)."""
    status = (
        ReproductionStatus.REPRODUCED
        if verification.reproduced
        else ReproductionStatus.NOT_REPRODUCED
    )
    incident = incident.with_reproduction(status).link_golden(case.case_id)
    if verification.verified:
        case = case.model_copy(update={"fixed_by": verification.fixed_by})
        incident = incident.model_copy(update={"fixed_by": verification.fixed_by})
    return case, incident


class LedgerEntry(DomainModel):
    incident_id: str
    case_id: str
    public_key: str
    golden_set_id: str
    fixed_by: str | None = None


class RegressionLedger:
    """Append-only JSONL ledger of incident-derived regression cases."""

    def __init__(self, path: Path) -> None:
        self.path = path

    def entries(self) -> list[LedgerEntry]:
        if not self.path.exists():
            return []
        return [
            LedgerEntry.model_validate_json(line)
            for line in self.path.read_text(encoding="utf-8").splitlines()
            if line.strip()
        ]

    def register(self, case: GoldenCase, golden_set_id: str) -> LedgerEntry:
        if case.incident_id is None:
            raise RegressionLoopError(f"{case.case_id} is not incident-derived")
        key = case.public_key()
        for e in self.entries():
            if e.incident_id == case.incident_id:
                raise DuplicateRegressionError(
                    f"incident {case.incident_id} already covered by {e.case_id}"
                )
            if e.public_key == key or e.case_id == case.case_id:
                raise DuplicateRegressionError(
                    f"{case.case_id} duplicates existing regression case {e.case_id}"
                )
        entry = LedgerEntry(
            incident_id=case.incident_id,
            case_id=case.case_id,
            public_key=key,
            golden_set_id=golden_set_id,
            fixed_by=case.fixed_by,
        )
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with self.path.open("a", encoding="utf-8") as fh:
            fh.write(json.dumps(entry.model_dump(), sort_keys=True) + "\n")
        return entry
