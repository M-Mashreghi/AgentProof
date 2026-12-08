"""Checkpointed risk estimation and warning lead time (Task 5.7).

``risk_track`` scores one run at each checkpoint it reaches, using a predictor
trained for that checkpoint (Task 5.6). Every point is computed from the
trajectory truncated at that checkpoint, so a risk value never depends on later
events (the causality is tested by appending future events).

Warnings: the first checkpoint whose risk ≥ ``threshold``. For evaluation (after
the run has ended) ``warning_report`` measures:

* detection rate — failed runs that were warned before the end;
* false-alarm rate — successful runs that were warned;
* lead time — for detected failures, seconds and events between the warning
  checkpoint and the end of the run (mean and median).

``select_warning_threshold`` picks the lowest threshold whose false-alarm rate
on a *validation* set is ≤ ``max_false_alarm`` — thresholds are never tuned on
the evaluation tracks. Undefined rates are ``None``.
"""

from __future__ import annotations

from collections.abc import Sequence
from statistics import median

from agentproof.domain.base import DomainModel
from agentproof.domain.grading import OutcomeClass
from agentproof.domain.trajectory import RunTrajectory
from agentproof.prediction.features import Checkpoint, cutoff, feature_row, truncate
from agentproof.prediction.model import FailurePredictor


class RiskPoint(DomainModel):
    checkpoint: str
    n_events: int
    elapsed_s: float
    risk: float


class RiskTrack(DomainModel):
    run_id: str
    task_id: str
    eventual_failure: bool | None
    total_events: int
    total_s: float
    points: tuple[RiskPoint, ...]

    def first_warning(self, threshold: float) -> RiskPoint | None:
        return next((p for p in self.points if p.risk >= threshold), None)


def risk_track(
    trajectory: RunTrajectory,
    checkpoints: Sequence[tuple[Checkpoint, FailurePredictor]],
    *,
    outcome: OutcomeClass | None = None,
    condition_key: str = "",
) -> RiskTrack:
    points = []
    for checkpoint, model in checkpoints:
        if model.checkpoint != checkpoint.name:
            raise ValueError(f"predictor trained for {model.checkpoint}, not {checkpoint.name}")
        n = cutoff(trajectory, checkpoint)
        if n is None:
            continue
        row = feature_row(trajectory, checkpoint, condition_key=condition_key)
        if row is None:  # pragma: no cover - cutoff already checked
            continue
        partial = truncate(trajectory, n)
        points.append(
            RiskPoint(
                checkpoint=checkpoint.name,
                n_events=n,
                elapsed_s=row.features["elapsed_s"] if partial.events else 0.0,
                risk=model.risk(row),
            )
        )
    points.sort(key=lambda p: (p.n_events, p.elapsed_s))
    label = None
    if outcome in (OutcomeClass.AGENT_SUCCESS, OutcomeClass.AGENT_FAILURE):
        label = outcome is OutcomeClass.AGENT_FAILURE
    return RiskTrack(
        run_id=trajectory.run_id,
        task_id=trajectory.task_id,
        eventual_failure=label,
        total_events=len(trajectory.events),
        total_s=trajectory.wall_time_s,
        points=tuple(points),
    )


class WarningReport(DomainModel):
    threshold: float
    n_failed: int
    n_succeeded: int
    detection_rate: float | None
    false_alarm_rate: float | None
    mean_lead_time_s: float | None
    median_lead_time_s: float | None
    mean_lead_events: float | None


def warning_report(tracks: Sequence[RiskTrack], threshold: float) -> WarningReport:
    labelled = [t for t in tracks if t.eventual_failure is not None]
    failed = [t for t in labelled if t.eventual_failure]
    ok = [t for t in labelled if not t.eventual_failure]
    lead_s: list[float] = []
    lead_events: list[float] = []
    for t in failed:
        w = t.first_warning(threshold)
        if w is not None:
            lead_s.append(max(t.total_s - w.elapsed_s, 0.0))
            lead_events.append(float(t.total_events - w.n_events))
    alarms = sum(1 for t in ok if t.first_warning(threshold) is not None)
    return WarningReport(
        threshold=threshold,
        n_failed=len(failed),
        n_succeeded=len(ok),
        detection_rate=len(lead_s) / len(failed) if failed else None,
        false_alarm_rate=alarms / len(ok) if ok else None,
        mean_lead_time_s=sum(lead_s) / len(lead_s) if lead_s else None,
        median_lead_time_s=median(lead_s) if lead_s else None,
        mean_lead_events=sum(lead_events) / len(lead_events) if lead_events else None,
    )


def select_warning_threshold(
    validation: Sequence[RiskTrack], max_false_alarm: float
) -> float | None:
    """Lowest observed risk threshold with validation false-alarm rate ≤ the limit."""
    if not 0 <= max_false_alarm <= 1:
        raise ValueError("max_false_alarm must be in [0, 1]")
    candidates = sorted({p.risk for t in validation for p in t.points})
    for threshold in candidates:
        rate = warning_report(validation, threshold).false_alarm_rate
        if rate is not None and rate <= max_false_alarm:
            return threshold
    return None
