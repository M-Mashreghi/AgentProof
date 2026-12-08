import random

import pytest

from agentproof.domain.grading import OutcomeClass
from agentproof.domain.trajectory import EventType
from agentproof.prediction.features import Checkpoint, CheckpointKind, feature_row
from agentproof.prediction.model import fit_failure_predictor
from agentproof.prediction.risk import risk_track, select_warning_threshold, warning_report
from agentproof.trajectories import ManualClock, TrajectoryRecorder

CKS = [Checkpoint(kind=CheckpointKind.TOOL_RESULTS, value=v) for v in (1, 2)]


def run(task, i, errors, n_calls=4, extra=0):
    clock = ManualClock()
    rec = TrajectoryRecorder(f"run_{task}_{i}", task, "v1", clock)
    for c in range(n_calls + extra):
        rec.record(EventType.TOOL_CALL, tool_name="calc", tool_call_id=f"c{c}", args_hash="1" * 64)
        clock.sleep(1.0)
        rec.record(
            EventType.TOOL_RESULT,
            tool_name="calc",
            tool_call_id=f"c{c}",
            error_type="timeout" if c in errors else None,
        )
    return rec.finish(None)


def corpus(seed, n_tasks=10, k=6):
    rng = random.Random(seed)
    out = []
    for t in range(n_tasks):
        for i in range(k):
            failing = rng.random() < 0.4
            errors = {1, 2} if failing else ({3} if rng.random() < 0.3 else set())
            outcome = OutcomeClass.AGENT_FAILURE if failing else OutcomeClass.AGENT_SUCCESS
            out.append((run(f"t{seed}_{t}", i, errors), outcome))
    return out


def models(train):
    out = []
    for ck in CKS:
        rows = [feature_row(tr, ck, condition_key="k", outcome=o) for tr, o in train]
        out.append((ck, fit_failure_predictor([r for r in rows if r])))
    return out


def test_risk_points_do_not_use_future_events():
    predictors = models(corpus(1))
    short = run("x", 0, {1}, n_calls=2)
    long = run("x", 0, {1, 2, 3, 4, 5}, n_calls=2, extra=4)
    assert risk_track(short, predictors).points == risk_track(long, predictors).points


def test_warning_report_and_threshold_selection():
    predictors = models(corpus(1))
    val = [risk_track(t, predictors, outcome=o) for t, o in corpus(2)]
    test = [risk_track(t, predictors, outcome=o) for t, o in corpus(3)]
    threshold = select_warning_threshold(val, max_false_alarm=0.1)
    assert threshold is not None
    assert warning_report(val, threshold).false_alarm_rate <= 0.1
    report = warning_report(test, threshold)
    assert report.detection_rate is not None and report.detection_rate > 0.5
    assert report.mean_lead_time_s > 0 and report.mean_lead_events > 0
    assert report == warning_report(test, threshold)


def test_track_rules_and_undefined_rates():
    predictors = models(corpus(1))
    with pytest.raises(ValueError, match="trained for"):
        risk_track(run("x", 0, set()), list(reversed([(CKS[0], predictors[1][1])])))
    short = risk_track(run("x", 0, set(), n_calls=1), predictors, outcome=OutcomeClass.GRADER_ERROR)
    assert [p.checkpoint for p in short.points] == ["tool_results_1"]
    assert short.eventual_failure is None
    empty = warning_report([short], 0.5)
    assert empty.detection_rate is None and empty.false_alarm_rate is None
