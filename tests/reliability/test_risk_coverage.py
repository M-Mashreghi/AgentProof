import pytest

from agentproof.domain import OutcomeClass
from agentproof.reliability.observations import RunObservation
from agentproof.reliability.selective import (
    apply_threshold,
    risk_coverage,
    select_threshold,
    simulate_abstention,
    split_by_task,
)


def test_curve_and_aurc_hand_computed():
    conf = [0.9, 0.8, 0.7, 0.6]
    succ = [True, False, True, False]
    r = risk_coverage(conf, succ)
    assert [p.risk for p in r.curve] == [0.0, 0.5, pytest.approx(1 / 3), 0.5]
    assert r.aurc == pytest.approx((0 + 0.5 + 1 / 3 + 0.5) / 4)
    assert r.optimal_aurc == pytest.approx((0 + 0 + 1 / 3 + 0.5) / 4)
    assert r.e_aurc == pytest.approx(0.5 / 4)


def test_perfect_ranking_has_zero_excess():
    r = risk_coverage([0.9, 0.8, 0.1], [True, True, False])
    assert r.e_aurc == pytest.approx(0.0)
    assert risk_coverage([], []).aurc is None


def test_threshold_selection_and_application():
    conf, succ = [0.9, 0.8, 0.7, 0.6], [True, True, False, False]
    assert select_threshold(conf, succ, 0.0) == (0.8, 0.5, 0.0)
    assert select_threshold(conf, succ, 0.5)[0] == 0.6
    assert select_threshold([0.5], [False], 0.1) == (None, 0.0, None)
    assert apply_threshold([0.95, 0.75, 0.5], [True, False, True], 0.8) == (
        pytest.approx(1 / 3),
        0.0,
    )
    assert apply_threshold([0.5], [True], None) == (0.0, None)


def _obs(task, i):
    return RunObservation(
        run_id=f"{task}{i}",
        task_id=task,
        condition_key="b",
        repeat_index=i,
        seed=i,
        outcome=OutcomeClass.AGENT_SUCCESS,
    )


def test_split_by_task_is_leakage_safe_and_deterministic():
    runs = [_obs(t, i) for t in "abcdef" for i in range(3)]
    val, test = split_by_task(runs, 0.5, seed=1)
    assert {o.task_id for o in val}.isdisjoint({o.task_id for o in test})
    assert len(val) == len(test) == 9
    assert split_by_task(runs, 0.5, seed=1) == (val, test)
    with pytest.raises(ValueError):
        split_by_task(runs, 1.0)


def test_simulation_uses_validation_only():
    res = simulate_abstention(
        ([0.9, 0.8, 0.4], [True, True, False]),
        ([0.95, 0.85, 0.3], [True, False, False]),
        target_risk=0.0,
    )
    assert res.threshold == 0.8 and res.validation_risk == 0.0
    assert res.test_coverage == pytest.approx(2 / 3) and res.test_risk == 0.5
