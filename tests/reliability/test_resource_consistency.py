from decimal import Decimal

import pytest

from agentproof.domain import OutcomeClass
from agentproof.reliability.observations import RunObservation
from agentproof.reliability.resource_consistency import dispersion, task_resource_consistency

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


def test_resource_consistency_hand_computed():
    runs = [
        obs(0, S, tokens=100, tools=1, wall=1.0, cost=Decimal("0.1")),
        obs(1, S, tokens=300, tools=3, wall=3.0, cost=Decimal("0.3")),
    ]
    res = task_resource_consistency("t", runs).resources
    assert res["tokens"].mean == 200 and res["tokens"].std == 100 and res["tokens"].cv == 0.5
    assert res["cost_usd"].mean == pytest.approx(0.2)
    assert res["retries"].cv is None  # mean 0


def test_unknown_cost_makes_cost_stats_unknown():
    runs = [obs(0, S, cost=Decimal("0.1")), obs(1, S, cost=None)]
    res = task_resource_consistency("t", runs)
    assert res.unknown_cost_runs == 1 and res.resources["cost_usd"].mean is None
    assert dispersion([]).n == 0
