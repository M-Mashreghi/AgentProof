"""Brier score and calibration diagnostics (Task 4.2).

Inputs are ``(confidence, success)`` pairs from agent attempts that reported a
confidence on **one** typed channel (channels are never mixed). Runs without a
confidence are counted as missing, not imputed.

* ``brier`` = mean((confidence − success)²); lower is better;
* reliability bins: equal-width bins over [0, 1] with count, mean confidence,
  and observed success rate per bin (empty bins are reported with count 0);
* ``ece`` = Σ (n_b / n)·|accuracy_b − confidence_b| (an ECE-style diagnostic,
  sensitive to binning — the bin count is reported with it);
* ``mce`` = maximum per-bin gap; ``overconfidence`` = mean confidence − success
  rate.
"""

from __future__ import annotations

from collections.abc import Iterable, Sequence
from statistics import fmean

from agentproof.domain.base import DomainModel
from agentproof.reliability.observations import RunObservation


class ConfidencePairs(DomainModel):
    channel: str | None
    confidences: tuple[float, ...]
    successes: tuple[bool, ...]
    n_attempts: int
    n_missing: int


def confidence_pairs(observations: Iterable[RunObservation]) -> ConfidencePairs:
    attempts = [o for o in observations if o.is_attempt]
    with_conf = [o for o in attempts if o.confidence is not None]
    channels = {o.confidence_channel for o in with_conf}
    if len(channels) > 1:
        raise ValueError(
            f"mixed confidence channels {sorted(map(str, channels))}; analyse separately"
        )
    return ConfidencePairs(
        channel=channels.pop() if channels else None,
        confidences=tuple(o.confidence for o in with_conf if o.confidence is not None),
        successes=tuple(o.success for o in with_conf),
        n_attempts=len(attempts),
        n_missing=len(attempts) - len(with_conf),
    )


def brier_score(confidences: Sequence[float], successes: Sequence[bool]) -> float | None:
    if len(confidences) != len(successes):
        raise ValueError("length mismatch")
    if not confidences:
        return None
    return fmean((c - float(s)) ** 2 for c, s in zip(confidences, successes, strict=True))


class CalibrationBin(DomainModel):
    lower: float
    upper: float
    count: int
    mean_confidence: float | None
    success_rate: float | None


class CalibrationReport(DomainModel):
    channel: str | None
    n: int
    n_missing: int
    n_bins: int
    brier: float | None
    ece: float | None
    mce: float | None
    overconfidence: float | None
    bins: tuple[CalibrationBin, ...]


def reliability_bins(
    confidences: Sequence[float], successes: Sequence[bool], n_bins: int = 10
) -> list[CalibrationBin]:
    if n_bins < 1:
        raise ValueError("n_bins must be >= 1")
    bins = []
    for b in range(n_bins):
        lo, hi = b / n_bins, (b + 1) / n_bins
        idx = [
            i for i, c in enumerate(confidences) if (lo <= c < hi) or (b == n_bins - 1 and c == 1.0)
        ]
        bins.append(
            CalibrationBin(
                lower=lo,
                upper=hi,
                count=len(idx),
                mean_confidence=fmean(confidences[i] for i in idx) if idx else None,
                success_rate=fmean(float(successes[i]) for i in idx) if idx else None,
            )
        )
    return bins


def calibration_report(pairs: ConfidencePairs, n_bins: int = 10) -> CalibrationReport:
    conf, succ = pairs.confidences, pairs.successes
    bins = reliability_bins(conf, succ, n_bins)
    n = len(conf)
    gaps = [
        (b.count, abs((b.success_rate or 0.0) - (b.mean_confidence or 0.0)))
        for b in bins
        if b.count
    ]
    return CalibrationReport(
        channel=pairs.channel,
        n=n,
        n_missing=pairs.n_missing,
        n_bins=n_bins,
        brier=brier_score(conf, succ),
        ece=sum(c * g for c, g in gaps) / n if n else None,
        mce=max((g for _, g in gaps), default=None),
        overconfidence=(fmean(conf) - fmean(float(s) for s in succ)) if n else None,
        bins=tuple(bins),
    )
