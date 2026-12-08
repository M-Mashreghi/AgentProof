"""Success discrimination AUROC (Task 4.3).

AUROC = P(confidence of a random success > confidence of a random failure),
counting ties as 1/2 (Mann–Whitney formulation, exact for any sample size).
Degenerate samples are explicit: with no successes or no failures the AUROC is
undefined and ``status`` says why, instead of returning 0.5 or 1.0.
"""

from __future__ import annotations

from collections.abc import Sequence

from agentproof.domain.base import DomainModel


class DiscriminationReport(DomainModel):
    n: int
    n_success: int
    n_failure: int
    auroc: float | None
    status: str  # ok | no_samples | no_successes | no_failures


def auroc(confidences: Sequence[float], successes: Sequence[bool]) -> DiscriminationReport:
    if len(confidences) != len(successes):
        raise ValueError("length mismatch")
    pos = [c for c, s in zip(confidences, successes, strict=True) if s]
    neg = [c for c, s in zip(confidences, successes, strict=True) if not s]
    status = "ok"
    if not confidences:
        status = "no_samples"
    elif not pos:
        status = "no_successes"
    elif not neg:
        status = "no_failures"
    value = None
    if status == "ok":
        wins = sum(1.0 if p > q else 0.5 if p == q else 0.0 for p in pos for q in neg)
        value = wins / (len(pos) * len(neg))
    return DiscriminationReport(
        n=len(confidences), n_success=len(pos), n_failure=len(neg), auroc=value, status=status
    )
