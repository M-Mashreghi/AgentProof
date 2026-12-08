import pytest

from agentproof.reliability.profile import profiles_by_task
from agentproof.reliability.summary import summarize


def _profiles(runs):
    return profiles_by_task(runs, runs[0].condition_key)


def test_uniform_summary_with_per_task_values(synthetic_runs):
    profiles = _profiles(synthetic_runs)
    s = summarize(profiles)
    assert s.n_tasks == 2 and s.n_runs == 10 and s.weighting == "uniform"
    sr = s.metrics["success_rate"]
    expected = sum(p.capability.success_rate for p in profiles) / 2
    assert sr.value == pytest.approx(expected) and sr.coverage == 1.0
    assert set(sr.per_task) == {"t1", "t2"}
    assert s.metrics["pass_hat_5"].dimension == "consistency"
    assert s.metrics["pass_at_5"].dimension == "capability"
    assert {"capability", "consistency", "economics"} == set(s.by_dimension())


def test_undefined_values_reduce_coverage_not_value(synthetic_runs):
    s = summarize(_profiles(synthetic_runs))
    cost = s.metrics["mean_cost_usd"]  # mock runs have unknown model cost
    assert cost.value is None and cost.n_defined == 0 and cost.coverage == 0.0


def test_custom_weights_are_explicit(synthetic_runs):
    profiles = _profiles(synthetic_runs)
    s = summarize(profiles, task_weights={"t1": 3.0, "t2": 1.0}, weighting_name="criticality")
    t1, t2 = (p.capability.success_rate for p in profiles)
    assert s.metrics["success_rate"].value == pytest.approx((3 * t1 + t2) / 4)
    assert s.weighting == "criticality"
    with pytest.raises(ValueError, match="weighting_name"):
        summarize(profiles, task_weights={"t1": 1.0, "t2": 1.0})
    with pytest.raises(ValueError, match="cover all tasks"):
        summarize(profiles, task_weights={"t1": 1.0}, weighting_name="x")


def test_mixed_conditions_rejected(synthetic_runs):
    profiles = _profiles(synthetic_runs)
    other = profiles[1].model_copy(update={"condition_key": "x"})
    with pytest.raises(ValueError, match="one condition"):
        summarize([profiles[0], other])
    with pytest.raises(ValueError):
        summarize([])
