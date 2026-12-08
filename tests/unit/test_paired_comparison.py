import pytest

from agentproof.domain.grading import OutcomeClass
from agentproof.reliability.observations import RunObservation
from agentproof.statistics.paired import IncompatibleComparisonError, compare_paired

S, F, G = OutcomeClass.AGENT_SUCCESS, OutcomeClass.AGENT_FAILURE, OutcomeClass.GRADER_ERROR


def obs(system, task, i, outcome, cond="p=baseline;f=baseline;r=none"):
    return RunObservation(
        run_id=f"r_{system}_{task}_{cond[-4:]}_{i}",
        task_id=task,
        condition_key=cond,
        repeat_index=i,
        seed=i,
        outcome=outcome,
    )


def runs(system, rates, extra=()):
    out = []
    for task, succ in rates.items():
        out += [obs(system, task, i, S if i < succ else F) for i in range(4)]
    return out + list(extra)


A = runs("a", {"t1": 1, "t2": 2, "t3": 2, "t4": 0})
B = runs("b", {"t1": 3, "t2": 4, "t3": 2, "t4": 1, "t5": 4})


def test_paired_difference_coverage_and_signs():
    c = compare_paired("a", A, "k1", "b", B, "k1", n_boot=300, seed=3)
    assert c.matched_units == 4
    assert c.only_b == ("t5|p=baseline;f=baseline;r=none",) and c.only_a == ()
    assert c.mean_difference == pytest.approx((0.5 + 0.5 + 0 + 0.25) / 4)
    assert (c.wins_b, c.losses_b, c.ties) == (3, 0, 1)
    assert c.sign_test_p == pytest.approx(0.25)
    assert c.ci_low <= c.mean_difference <= c.ci_high
    assert c == compare_paired("a", A, "k1", "b", B, "k1", n_boot=300, seed=3)


def test_incompatible_versions_are_refused():
    with pytest.raises(IncompatibleComparisonError):
        compare_paired("a", A, "bench@v1", "b", B, "bench@v2")


def test_conditions_pair_separately_and_errors_excluded():
    fault = "p=baseline;f=fault_x;r=none"
    a = [obs("a", "t1", 0, S, fault), obs("a", "t1", 1, G, fault)]
    b = [obs("b", "t1", 0, F, fault), obs("b", "t9", 0, S, fault)]
    c = compare_paired("a", a + A, "k", "b", b, "k", n_boot=50)
    assert c.matched_units == 1 and c.mean_difference == -1.0
    gb = [obs("b", "t1", 0, G, fault)]
    c2 = compare_paired("a", a, "k", "b", gb, "k", n_boot=50)
    assert c2.undefined_units == (f"t1|{fault}",) and c2.mean_difference is None
    assert c2.sign_test_p is None
