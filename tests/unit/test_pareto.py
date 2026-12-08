from decimal import Decimal

import pytest

from agentproof.costs.pareto import Objective, SystemPoint, cost_per_success, pareto_frontier

OBJ = (
    Objective(metric="success", direction="max"),
    Objective(metric="pass_hat_3", direction="max"),
    Objective(metric="cost_per_success", direction="min"),
)


def sp(name, success, hat, cost, key="b@1"):
    return SystemPoint(
        system_id=name,
        comparability_key=key,
        metrics={"success": success, "pass_hat_3": hat, "cost_per_success": cost},
    )


def test_frontier_and_domination():
    systems = [
        sp("cheap", 0.6, 0.3, 0.01),
        sp("strong", 0.9, 0.7, 0.10),
        sp("worse", 0.55, 0.25, 0.02),  # dominated by cheap
        sp("tie", 0.9, 0.7, 0.10),  # identical to strong: neither dominates
        sp("unknown_cost", 0.95, 0.8, None),
    ]
    r = pareto_frontier(systems, OBJ)
    assert r.frontier == ("cheap", "strong", "tie")
    assert r.dominated_by == {"worse": ("cheap",)}
    assert r.incomplete == {"unknown_cost": ("cost_per_success",)}
    assert pareto_frontier(list(reversed(systems)), OBJ) == r


def test_rejects_incomparable_and_bad_specs():
    with pytest.raises(ValueError, match="not comparable"):
        pareto_frontier([sp("a", 1, 1, 1), sp("b", 1, 1, 1, key="b@2")], OBJ)
    with pytest.raises(ValueError, match="duplicate objectives"):
        pareto_frontier([sp("a", 1, 1, 1)], OBJ + OBJ[:1])
    with pytest.raises(ValueError, match="at least one"):
        pareto_frontier([sp("a", 1, 1, 1)], ())


def test_cost_per_success():
    assert cost_per_success([Decimal("0.2"), Decimal("0.4")], 3) == Decimal("0.2")
    assert cost_per_success([Decimal("0.2"), None], 3) is None
    assert cost_per_success([Decimal("0.2")], 0) is None
