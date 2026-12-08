"""Transport fault injection: timeout, HTTP 500, rate limit (Task 4.11).

Builds on the ``FaultInjector`` in ``trajectories.tools`` (Task 2.6):

* ``transport_fault`` / ``transport_arms`` build typed ``FaultCondition`` s and
  matched study arms (one fault kind per arm, same target/trigger/seed), to be
  combined with ``RepeatedRunStudy`` so every arm shares tasks and run seeds;
* ``fault_trace`` extracts what the agent observably experienced from the
  trajectory: each ``fault_injected`` event paired with the tool result the
  agent received (error type, latency);
* ``check_fault_observability`` verifies that only requested faults fired and
  that each transport fault surfaced as its typed error;
* ``check_fault_reproducibility`` re-runs must reproduce identical fault traces
  and outcomes for identical requests;
* ``GraderSnapshot`` fingerprints gold states and the grader before and after a
  fault study so a fault can never silently corrupt grading.
"""

from __future__ import annotations

from collections.abc import Callable, Iterable, Sequence

from agentproof.domain.base import DomainModel, sha256_hex
from agentproof.domain.benchmark import HiddenGraderState, TaskRef
from agentproof.domain.conditions import FaultCondition, FaultKind, FaultTrigger
from agentproof.domain.trajectory import EventType, RunTrajectory
from agentproof.evaluation.study import StudyCondition
from agentproof.grading.base import Grader
from agentproof.runs.orchestrator import RunRecord
from agentproof.trajectories.tools import ANY_TARGET, ERROR_FAULTS

TRANSPORT_KINDS: tuple[FaultKind, ...] = (
    FaultKind.TIMEOUT,
    FaultKind.HTTP_500,
    FaultKind.RATE_LIMIT,
)
DEFAULT_TIMEOUT_MS = 1000.0


class FaultIntegrityError(RuntimeError):
    """A fault study violated observability, reproducibility, or grader integrity."""


def transport_fault(
    kind: FaultKind,
    *,
    target: str = ANY_TARGET,
    on_call: int = 1,
    times: int = 1,
    seed: int = 0,
    duration_ms: float | None = None,
) -> FaultCondition:
    if kind not in TRANSPORT_KINDS:
        raise ValueError(f"{kind.value} is not a transport fault")
    if duration_ms is None:
        duration_ms = DEFAULT_TIMEOUT_MS if kind is FaultKind.TIMEOUT else 0.0
    return FaultCondition(
        kind=kind,
        target=target,
        trigger=FaultTrigger(on_call=on_call, times=times),
        seed=seed,
        duration_ms=duration_ms,
    )


def transport_arms(
    kinds: Sequence[FaultKind] = TRANSPORT_KINDS,
    *,
    target: str = ANY_TARGET,
    on_call: int = 1,
    times: int = 1,
    seed: int = 0,
) -> tuple[StudyCondition, ...]:
    """Matched baseline + one arm per transport fault kind (same target/trigger/seed)."""
    arms = [StudyCondition(name="baseline")]
    for kind in kinds:
        fault = transport_fault(kind, target=target, on_call=on_call, times=times, seed=seed)
        arms.append(StudyCondition(name=kind.value, faults=(fault,)))
    return tuple(arms)


class FaultFiring(DomainModel):
    tool_name: str
    tool_call_id: str
    fault_id: str
    kind: FaultKind
    observed_error: str | None
    latency_ms: float | None


def fault_trace(trajectory: RunTrajectory) -> tuple[FaultFiring, ...]:
    results = {
        e.tool_call_id: e
        for e in trajectory.events
        if e.event_type is EventType.TOOL_RESULT and e.tool_call_id
    }
    out = []
    for event in trajectory.events:
        if event.event_type is not EventType.FAULT_INJECTED:
            continue
        result = results.get(event.tool_call_id or "")
        out.append(
            FaultFiring(
                tool_name=event.tool_name or "",
                tool_call_id=event.tool_call_id or "",
                fault_id=str(event.attributes["fault_id"]),
                kind=FaultKind(str(event.attributes["kind"])),
                observed_error=result.error_type if result else None,
                latency_ms=result.latency_ms if result else None,
            )
        )
    return tuple(out)


def check_fault_observability(record: RunRecord, faults: Sequence[FaultCondition]) -> list[str]:
    """Problems with how the requested faults surfaced in one run (empty = ok)."""
    by_id = {f.condition_id: f for f in faults}
    problems = []
    for firing in fault_trace(record.trajectory):
        cond = by_id.get(firing.fault_id)
        if cond is None:
            problems.append(f"{record.run_id}: unrequested fault {firing.fault_id} fired")
            continue
        if firing.kind is not cond.kind:
            problems.append(f"{record.run_id}: fault {firing.fault_id} logged with wrong kind")
        expected = ERROR_FAULTS.get(cond.kind)
        if expected is not None and firing.observed_error != expected:
            problems.append(
                f"{record.run_id}: {cond.kind.value} surfaced as {firing.observed_error!r}"
            )
        if cond.kind is FaultKind.MALFORMED_JSON and firing.observed_error != "malformed_json":
            problems.append(
                f"{record.run_id}: malformed_json surfaced as {firing.observed_error!r}"
            )
        delayed = cond.kind in (FaultKind.TIMEOUT, FaultKind.DELAYED_RESPONSE)
        if delayed and (firing.latency_ms or 0.0) < cond.duration_ms:
            problems.append(f"{record.run_id}: {cond.kind.value} latency below its duration")
    if not faults and fault_trace(record.trajectory):
        problems.append(f"{record.run_id}: baseline run contains injected faults")
    return problems


def _signature(record: RunRecord) -> tuple[object, ...]:
    return (
        fault_trace(record.trajectory),
        record.outcome.outcome,
        record.trajectory.final_output,
    )


def check_fault_reproducibility(
    first: Iterable[RunRecord], second: Iterable[RunRecord]
) -> list[str]:
    """Identical requests must reproduce identical fault traces and outcomes."""
    a = {r.run_id: r for r in first}
    b = {r.run_id: r for r in second}
    problems = [f"run {rid} missing from one execution" for rid in sorted(set(a) ^ set(b))]
    for rid in sorted(set(a) & set(b)):
        if _signature(a[rid]) != _signature(b[rid]):
            problems.append(f"run {rid}: fault trace or outcome differs between executions")
    return problems


class GraderSnapshot(DomainModel):
    grader_fingerprint: str
    gold_hashes: dict[str, str]

    @classmethod
    def take(
        cls,
        grader: Grader,
        refs: Iterable[TaskRef],
        gold_for: Callable[[TaskRef], HiddenGraderState],
    ) -> GraderSnapshot:
        return cls(
            grader_fingerprint=grader.fingerprint(),
            gold_hashes={ref.key: gold_for(ref).content_hash() for ref in refs},
        )

    def digest(self) -> str:
        return sha256_hex(self)


def verify_grader_integrity(
    before: GraderSnapshot, after: GraderSnapshot, records: Iterable[RunRecord] = ()
) -> None:
    """Raise if gold or the grader changed, or a fault run was graded by another grader."""
    problems = []
    if before.grader_fingerprint != after.grader_fingerprint:
        problems.append("grader configuration changed during the fault study")
    changed = sorted(
        k for k in before.gold_hashes if before.gold_hashes[k] != after.gold_hashes.get(k)
    )
    if changed:
        problems.append(f"gold state changed for {changed}")
    graders = {(r.outcome.grader_id, r.outcome.grader_version) for r in records}
    if len(graders) > 1:
        problems.append(f"runs were graded by different graders: {sorted(graders)}")
    if problems:
        raise FaultIntegrityError("; ".join(problems))
