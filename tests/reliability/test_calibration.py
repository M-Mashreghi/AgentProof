import pytest

from agentproof.domain import OutcomeClass
from agentproof.reliability.calibration import (
    brier_score,
    calibration_report,
    confidence_pairs,
    reliability_bins,
)
from agentproof.reliability.observations import RunObservation

S, F = OutcomeClass.AGENT_SUCCESS, OutcomeClass.AGENT_FAILURE


def obs(i, outcome, conf, channel="self_reported"):
    return RunObservation(
        run_id=f"r{i}",
        task_id="t",
        condition_key="b",
        repeat_index=i,
        seed=i,
        outcome=outcome,
        confidence=conf,
        confidence_channel=channel if conf is not None else None,
    )


def test_brier_hand_computed():
    assert brier_score([1.0, 0.0], [True, False]) == 0.0
    assert brier_score([0.8, 0.6], [True, False]) == pytest.approx((0.04 + 0.36) / 2)
    assert brier_score([], []) is None
    with pytest.raises(ValueError):
        brier_score([0.1], [])


def test_pairs_exclude_errors_and_count_missing():
    pairs = confidence_pairs(
        [
            obs(0, S, 0.9),
            obs(1, F, None),
            obs(2, OutcomeClass.GRADER_ERROR, 0.5),
            obs(3, F, 0.2),
        ]
    )
    assert pairs.confidences == (0.9, 0.2) and pairs.successes == (True, False)
    assert (pairs.n_attempts, pairs.n_missing) == (3, 1)
    assert pairs.channel == "self_reported"


def test_mixed_channels_rejected():
    with pytest.raises(ValueError, match="mixed"):
        confidence_pairs([obs(0, S, 0.9), obs(1, F, 0.2, channel="heuristic")])


def test_bins_and_ece_hand_computed():
    conf = [0.1, 0.15, 0.9, 0.95, 1.0]
    succ = [False, True, True, True, False]
    bins = reliability_bins(conf, succ, n_bins=2)
    assert [b.count for b in bins] == [2, 3]
    report = calibration_report(
        confidence_pairs(
            [obs(i, S if s else F, c) for i, (c, s) in enumerate(zip(conf, succ, strict=True))]
        ),
        n_bins=2,
    )
    gap_lo = abs(0.5 - 0.125)
    gap_hi = abs(2 / 3 - 0.95)
    assert report.ece == pytest.approx((2 * gap_lo + 3 * gap_hi) / 5)
    assert report.mce == pytest.approx(max(gap_lo, gap_hi))
    assert report.overconfidence == pytest.approx(sum(conf) / 5 - 3 / 5)
    assert report.n == 5 and report.n_bins == 2


def test_empty_report():
    report = calibration_report(confidence_pairs([obs(0, S, None)]))
    assert report.brier is None and report.ece is None and report.n_missing == 1
    assert all(b.count == 0 for b in report.bins)


def test_mock_agent_calibration(synthetic_runs):
    report = calibration_report(confidence_pairs(synthetic_runs))
    assert report.n == 10 and 0 <= report.brier <= 1
