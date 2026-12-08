"""Predictability / calibration view (Task 8.4).

Confidence is analysed **per typed channel** (self-reported, external
predictor, heuristic) — channels are never pooled. For the chosen channel and
condition the view shows: sample counts (attempts, with confidence, missing),
Brier score, ECE/MCE and over-confidence, reliability-diagram bins, AUROC with
its status, the risk-coverage curve with AURC/E-AURC, and an abstention
simulation whose threshold is chosen on validation tasks and evaluated on
held-out tasks. Small samples are flagged rather than hidden.
"""

from __future__ import annotations

from collections.abc import Sequence
from typing import Any

from agentproof.domain.base import DomainModel
from agentproof.reliability.calibration import calibration_report, confidence_pairs
from agentproof.reliability.discrimination import auroc
from agentproof.reliability.observations import RunObservation
from agentproof.reliability.selective import risk_coverage, simulate_abstention, split_by_task

Row = dict[str, Any]
SMALL_SAMPLE = 30


class CalibrationView(DomainModel):
    channel: str
    condition_key: str
    counts: Row
    scores: Row
    bins: tuple[Row, ...]
    risk_coverage: tuple[Row, ...]
    abstention: tuple[Row, ...]
    warnings: tuple[str, ...]


def channels(observations: Sequence[RunObservation]) -> list[str]:
    return sorted({o.confidence_channel for o in observations if o.confidence_channel})


def _r(v: float | None) -> float | None:
    return None if v is None else round(v, 4)


def calibration_view(
    observations: Sequence[RunObservation],
    channel: str,
    condition_key: str,
    *,
    n_bins: int = 10,
    targets: tuple[float, ...] = (0.05, 0.1, 0.2),
    seed: int = 0,
) -> CalibrationView:
    selected = [
        o
        for o in observations
        if o.condition_key == condition_key and o.confidence_channel in (channel, None)
    ]
    pairs = confidence_pairs(selected)
    report = calibration_report(pairs, n_bins=n_bins)
    disc = auroc(pairs.confidences, pairs.successes)
    rc = risk_coverage(pairs.confidences, pairs.successes)
    val, test = split_by_task([o for o in selected if o.confidence is not None], seed=seed)
    vp, tp = confidence_pairs(val), confidence_pairs(test)
    abstention = tuple(
        {
            "target_risk": a.target_risk,
            "threshold": _r(a.threshold),
            "validation_coverage": _r(a.validation_coverage),
            "validation_risk": _r(a.validation_risk),
            "test_n": a.test_n,
            "test_coverage": _r(a.test_coverage),
            "test_risk": _r(a.test_risk),
        }
        for a in (
            simulate_abstention((vp.confidences, vp.successes), (tp.confidences, tp.successes), t)
            for t in targets
        )
    )
    warnings = []
    if report.n < SMALL_SAMPLE:
        warnings.append(
            f"only {report.n} confidence samples (< {SMALL_SAMPLE}); intervals are wide"
        )
    if pairs.n_missing:
        warnings.append(f"{pairs.n_missing} attempts lack a {channel} confidence")
    if disc.status != "ok":
        warnings.append(f"AUROC undefined: {disc.status}")
    return CalibrationView(
        channel=channel,
        condition_key=condition_key,
        counts={
            "attempts": pairs.n_attempts,
            "with_confidence": report.n,
            "missing": pairs.n_missing,
            "successes": disc.n_success,
            "failures": disc.n_failure,
        },
        scores={
            "brier": _r(report.brier),
            "ece": _r(report.ece),
            "mce": _r(report.mce),
            "overconfidence": _r(report.overconfidence),
            "auroc": _r(disc.auroc),
            "aurc": _r(rc.aurc),
            "e_aurc": _r(rc.e_aurc),
        },
        bins=tuple(
            {
                "bin": f"{b.lower:.1f}–{b.upper:.1f}",
                "count": b.count,
                "mean_confidence": _r(b.mean_confidence),
                "success_rate": _r(b.success_rate),
            }
            for b in report.bins
        ),
        risk_coverage=tuple(
            {"coverage": _r(p.coverage), "risk": _r(p.risk), "threshold": _r(p.threshold)}
            for p in rc.curve
        ),
        abstention=abstention,
        warnings=tuple(warnings),
    )
