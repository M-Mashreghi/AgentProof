"""Outcome consistency across repeated runs (Task 3.4).

``success_frequency`` = c / n; ``outcome_agreement`` = probability that two distinct
attempts have the same success value; ``output_agreement`` = share of completed runs
whose canonical final output equals the most common one; ``distinct_outputs`` counts
different final outputs (key order does not matter).
"""

from __future__ import annotations

from collections import Counter
from collections.abc import Iterable

from agentproof.domain.base import DomainModel, Identifier, canonical_json
from agentproof.reliability.observations import RunObservation


class TaskOutcomeConsistency(DomainModel):
    task_id: Identifier
    n_attempts: int
    success_frequency: float | None
    outcome_agreement: float | None
    n_completed: int
    output_agreement: float | None
    distinct_outputs: int


def task_outcome_consistency(
    task_id: str, runs: Iterable[RunObservation]
) -> TaskOutcomeConsistency:
    runs = list(runs)
    attempts = [r for r in runs if r.is_attempt]
    n, c = len(attempts), sum(1 for r in attempts if r.success)
    agreement = None
    if n >= 2:
        agreement = (c * (c - 1) + (n - c) * (n - c - 1)) / (n * (n - 1))
    outputs = [canonical_json(r.final_output) for r in runs if r.final_output is not None]
    counts = Counter(outputs)
    return TaskOutcomeConsistency(
        task_id=task_id,
        n_attempts=n,
        success_frequency=c / n if n else None,
        outcome_agreement=agreement,
        n_completed=len(outputs),
        output_agreement=counts.most_common(1)[0][1] / len(outputs) if outputs else None,
        distinct_outputs=len(counts),
    )
