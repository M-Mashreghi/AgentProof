import pytest

from agentproof.dashboard.views.calibration import calibration_view, channels
from agentproof.domain import OutcomeClass
from agentproof.reliability.observations import RunObservation

S, F = OutcomeClass.AGENT_SUCCESS, OutcomeClass.AGENT_FAILURE


def obs(i, ok, conf, channel="self_reported", cond="base"):
    return RunObservation(
        run_id=f"r{channel}{i}",
        task_id=f"t{i % 10}",
        condition_key=cond,
        repeat_index=i,
        seed=i,
        outcome=S if ok else F,
        confidence=conf,
        confidence_channel=channel if conf is not None else None,
    )


DATA = (
    [obs(i, i % 4 != 0, 0.9 if i % 4 else 0.2) for i in range(40)]
    + [obs(i, i % 2 == 0, 0.5, channel="external_predictor") for i in range(40)]
    + [obs(100 + i, True, None) for i in range(3)]
)


def test_channels_are_listed_and_never_pooled():
    assert channels(DATA) == ["external_predictor", "self_reported"]
    sr = calibration_view(DATA, "self_reported", "base")
    ext = calibration_view(DATA, "external_predictor", "base")
    assert sr.counts["with_confidence"] == 40 and ext.counts["with_confidence"] == 40
    assert sr.counts["missing"] == 3
    assert sr.scores["auroc"] == 1.0 and ext.scores["auroc"] == pytest.approx(0.5)
    assert sr.scores["brier"] < ext.scores["brier"]


def test_bins_curve_and_abstention():
    view = calibration_view(DATA, "self_reported", "base", targets=(0.05,))
    assert sum(b["count"] for b in view.bins) == 40
    assert len(view.risk_coverage) == 40 and view.risk_coverage[0]["risk"] == 0.0
    (ab,) = view.abstention
    assert ab["threshold"] == 0.9 and ab["test_risk"] == 0.0
    assert ab["test_n"] > 0 and ab["validation_coverage"] > 0


def test_small_samples_and_undefined_auroc_are_flagged():
    few = [obs(i, True, 0.8) for i in range(5)]
    view = calibration_view(few, "self_reported", "base")
    assert any("only 5" in w for w in view.warnings)
    assert any("AUROC undefined" in w for w in view.warnings)
