from decimal import Decimal

import pytest

from agentproof.domain import OutcomeClass
from agentproof.reliability.observations import RunObservation
from agentproof.reliability.outcome_consistency import task_outcome_consistency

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


def test_outcome_consistency():
    runs = [obs(0, S, {"v": 5}), obs(1, S, {"v": 5}), obs(2, F, {"v": 4}), obs(3, F, None)]
    res = task_outcome_consistency("t", runs)
    assert res.success_frequency == 0.5
    assert res.outcome_agreement == pytest.approx((2 * 1 + 2 * 1) / 12)
    assert res.n_completed == 3 and res.distinct_outputs == 2
    assert res.output_agreement == pytest.approx(2 / 3)
    single = task_outcome_consistency("t", [obs(0, S, {"v": 1})])
    assert single.outcome_agreement is None


def test_output_agreement_is_key_order_independent():
    res = task_outcome_consistency("t", [obs(0, S, {"a": 1, "b": 2}), obs(1, S, {"b": 2, "a": 1})])
    assert res.distinct_outputs == 1 and res.output_agreement == 1.0
