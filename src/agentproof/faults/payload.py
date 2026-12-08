"""Payload and delay faults: malformed JSON, missing optional field, stale and
delayed responses (Task 4.12).

The injection mechanics live in ``trajectories.tools.InstrumentedToolbox``; this
module builds typed conditions and matched study arms for them. Expected
observable effects (checked by ``faults.transport.check_fault_observability``):

* ``malformed_json`` — the agent receives a typed ``malformed_json`` error;
* ``missing_optional_field`` — a seeded optional output field is dropped;
* ``stale_response`` — the previous successful output of the same tool is
  replayed (a first call has nothing to replay and returns the real output);
* ``delayed_response`` — the real output arrives after ``duration_ms``.

None of these touch hidden grader state.
"""

from __future__ import annotations

from collections.abc import Sequence

from agentproof.domain.conditions import FaultCondition, FaultKind, FaultTrigger
from agentproof.evaluation.study import StudyCondition
from agentproof.trajectories.tools import ANY_TARGET

PAYLOAD_KINDS: tuple[FaultKind, ...] = (
    FaultKind.MALFORMED_JSON,
    FaultKind.MISSING_OPTIONAL_FIELD,
    FaultKind.STALE_RESPONSE,
    FaultKind.DELAYED_RESPONSE,
)
DEFAULT_DELAY_MS = 500.0


def payload_fault(
    kind: FaultKind,
    *,
    target: str = ANY_TARGET,
    on_call: int = 1,
    times: int = 1,
    seed: int = 0,
    duration_ms: float | None = None,
) -> FaultCondition:
    if kind not in PAYLOAD_KINDS:
        raise ValueError(f"{kind.value} is not a payload/delay fault")
    if duration_ms is None:
        duration_ms = DEFAULT_DELAY_MS if kind is FaultKind.DELAYED_RESPONSE else 0.0
    return FaultCondition(
        kind=kind,
        target=target,
        trigger=FaultTrigger(on_call=on_call, times=times),
        seed=seed,
        duration_ms=duration_ms,
    )


def payload_arms(
    kinds: Sequence[FaultKind] = PAYLOAD_KINDS,
    *,
    target: str = ANY_TARGET,
    on_call: int = 1,
    times: int = 1,
    seed: int = 0,
    include_baseline: bool = True,
) -> tuple[StudyCondition, ...]:
    arms = [StudyCondition(name="baseline")] if include_baseline else []
    for kind in kinds:
        fault = payload_fault(kind, target=target, on_call=on_call, times=times, seed=seed)
        arms.append(StudyCondition(name=kind.value, faults=(fault,)))
    return tuple(arms)
