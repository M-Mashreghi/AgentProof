import pytest

from agentproof.domain import OutcomeClass
from agentproof.reliability.capability import mean_defined, pass_at_k, task_capability
from agentproof.reliability.observations import RunObservation, group_by_task


def obs(i, outcome, task="t1", wall=1.0, output=True):
    return RunObservation(
        run_id=f"r{i}",
        task_id=task,
        condition_key="base",
        repeat_index=i,
        seed=i,
        outcome=outcome,
        final_output={"v": 1} if output else None,
        wall_time_s=wall,
    )


S, F = OutcomeClass.AGENT_SUCCESS, OutcomeClass.AGENT_FAILURE


@pytest.mark.parametrize(
    "n,c,k,expected",
    [
        (5, 0, 1, 0.0),
        (5, 5, 3, 1.0),
        (5, 2, 1, 0.4),
        (5, 2, 2, 1 - 3 / 10),  # 1 - C(3,2)/C(5,2)
        (5, 2, 4, 1.0),  # n - c < k
        (4, 1, 3, 0.75),  # 1 - C(3,3)/C(4,3)
    ],
)
def test_pass_at_k_hand_computed(n, c, k, expected):
    assert pass_at_k(n, c, k) == pytest.approx(expected)


def test_pass_at_k_undefined_cases():
    assert pass_at_k(0, 0, 1) is None
    assert pass_at_k(3, 1, 5) is None
    with pytest.raises(ValueError):
        pass_at_k(3, 4, 1)


def test_task_capability_excludes_non_agent_outcomes():
    runs = [
        obs(0, S, wall=2.0),
        obs(1, F),
        obs(2, S, wall=4.0),
        obs(3, OutcomeClass.ENVIRONMENT_ERROR, output=False),
        obs(4, OutcomeClass.GRADER_ERROR),
    ]
    cap = task_capability("t1", runs, ks=(1, 2, 5))
    assert (cap.n_runs, cap.n_attempts, cap.n_successes) == (5, 3, 2)
    assert cap.coverage == pytest.approx(0.6)
    assert cap.success_rate == pytest.approx(2 / 3) == cap.pass_at_1
    assert cap.pass_at_k[2] == pytest.approx(1.0)  # 1 - C(1,2)/C(3,2) = 1
    assert cap.pass_at_k[5] is None
    assert cap.completion_rate == pytest.approx(0.8)
    assert cap.mean_completion_time_s == pytest.approx(3.0)


def test_no_attempts_gives_none_not_zero():
    cap = task_capability("t1", [obs(0, OutcomeClass.GRADER_ERROR)])
    assert cap.success_rate is None and cap.pass_at_1 is None
    assert cap.mean_completion_time_s is None


def test_grouping_and_mean_defined():
    groups = group_by_task([obs(1, S, task="b"), obs(0, F, task="a"), obs(0, S, task="b")])
    assert list(groups) == ["a", "b"]
    assert [o.repeat_index for o in groups["b"]] == [0, 1]
    assert mean_defined([None, 1.0, 3.0]) == 2.0
    assert mean_defined([None]) is None
