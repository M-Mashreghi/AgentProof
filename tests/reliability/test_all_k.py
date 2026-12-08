from decimal import Decimal

import pytest

from agentproof.domain import OutcomeClass
from agentproof.reliability.all_k import pass_hat_k, task_all_k
from agentproof.reliability.capability import pass_at_k
from agentproof.reliability.observations import RunObservation

S, F = OutcomeClass.AGENT_SUCCESS, OutcomeClass.AGENT_FAILURE


def obs(i, outcome, output=None, tokens=0, tools=0, retries=0, wall=0.0, cost=Decimal("0")):
    return RunObservation(
        run_id=f"r{i}",
        task_id="t",
        condition_key="b",
        repeat_index=i,
        seed=i,
        outcome=outcome,
        final_output=output,
        tokens=tokens,
        tool_calls=tools,
        retries=retries,
        wall_time_s=wall,
        cost_usd=cost,
    )


@pytest.mark.parametrize(
    "n,c,k,expected",
    [(5, 5, 5, 1.0), (5, 4, 5, 0.0), (5, 4, 2, 6 / 10), (5, 3, 3, 1 / 10), (4, 2, 1, 0.5)],
)
def test_pass_hat_k_hand_computed(n, c, k, expected):
    assert pass_hat_k(n, c, k) == pytest.approx(expected)


def test_pass_at_k_and_all_k_diverge():
    # 4/5 successes: almost surely at least one success, but all-5 never holds.
    assert pass_at_k(5, 4, 5) == 1.0
    assert pass_hat_k(5, 4, 5) == 0.0


def test_task_all_k_excludes_errors():
    runs = [obs(0, S), obs(1, S), obs(2, OutcomeClass.ENVIRONMENT_ERROR)]
    res = task_all_k("t", runs, ks=(1, 2, 3))
    assert res.n_attempts == 2 and res.all_runs_succeeded is True
    assert res.pass_hat_k == {1: 1.0, 2: 1.0, 3: None}
    assert task_all_k("t", [obs(0, OutcomeClass.GRADER_ERROR)]).all_runs_succeeded is None
