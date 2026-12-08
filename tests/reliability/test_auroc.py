import pytest

from agentproof.reliability.calibration import confidence_pairs
from agentproof.reliability.discrimination import auroc


def test_perfect_inverse_and_tied():
    assert auroc([0.9, 0.8, 0.2, 0.1], [True, True, False, False]).auroc == 1.0
    assert auroc([0.1, 0.2, 0.8, 0.9], [True, True, False, False]).auroc == 0.0
    assert auroc([0.5, 0.5], [True, False]).auroc == 0.5


def test_hand_computed_partial_order():
    # successes 0.9, 0.4 ; failures 0.6, 0.4 -> pairs: (0.9>0.6)=1,(0.9>0.4)=1,(0.4<0.6)=0,(tie)=.5
    r = auroc([0.9, 0.4, 0.6, 0.4], [True, True, False, False])
    assert r.auroc == pytest.approx(2.5 / 4) and r.status == "ok"


@pytest.mark.parametrize(
    "conf,succ,status",
    [
        ([], [], "no_samples"),
        ([0.4, 0.9], [False, False], "no_successes"),
        ([0.4, 0.9], [True, True], "no_failures"),
    ],
)
def test_degenerate_samples_are_explicit(conf, succ, status):
    r = auroc(conf, succ)
    assert r.auroc is None and r.status == status


def test_length_mismatch():
    with pytest.raises(ValueError):
        auroc([0.1], [True, False])


def test_mock_agent_confidence_discriminates(tmp_path):
    from tests.conftest import run_synthetic_study

    pairs = confidence_pairs(run_synthetic_study(tmp_path, base_seed=2026))
    r = auroc(pairs.confidences, pairs.successes)
    assert r.status == "ok" and r.auroc > 0.5  # scripted success branches are more confident
