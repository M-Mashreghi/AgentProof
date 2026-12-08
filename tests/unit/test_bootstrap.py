import pytest

from agentproof.reliability.all_k import pass_hat_k
from agentproof.reliability.observations import group_by_task
from agentproof.statistics.bootstrap import bootstrap_metric, bootstrap_tasks, success_rate

RUNS = {f"t{i}": [j < i for j in range(5)] for i in range(6)}  # task i has i/5 successes


def test_estimate_matches_uniform_task_mean_and_ci_brackets_it():
    ci = bootstrap_tasks(RUNS, success_rate, n_boot=500, seed=1)
    assert ci.estimate == pytest.approx(sum(min(i, 5) / 5 for i in range(6)) / 6)
    assert ci.low <= ci.estimate <= ci.high
    assert ci.method == "two_stage_percentile" and ci.n_tasks == 6


def test_deterministic_and_seed_sensitive():
    a = bootstrap_tasks(RUNS, success_rate, n_boot=300, seed=7)
    assert a == bootstrap_tasks(RUNS, success_rate, n_boot=300, seed=7)
    assert a != bootstrap_tasks(RUNS, success_rate, n_boot=300, seed=8)


def test_two_stage_is_wider_than_task_only_for_noisy_tasks():
    noisy = {f"t{i}": [True, False] * 5 for i in range(8)}
    two = bootstrap_tasks(noisy, success_rate, n_boot=400, seed=2)
    one = bootstrap_tasks(noisy, success_rate, n_boot=400, seed=2, resample_runs=False)
    assert one.low == one.high == 0.5  # task-only resampling sees identical tasks
    assert two.high - two.low > 0


def test_undefined_tasks_excluded_and_single_stage():
    ci = bootstrap_metric({"a": 0.2, "b": 0.8, "c": None}, n_boot=200)
    assert ci.excluded_tasks == ("c",) and ci.n_tasks == 2 and ci.estimate == 0.5
    empty = bootstrap_metric({"a": None})
    assert empty.estimate is None and empty.low is None
    with pytest.raises(ValueError):
        bootstrap_metric({"a": 1.0}, confidence=1.5)


def test_works_with_run_observations(synthetic_runs):
    groups = group_by_task(synthetic_runs)

    def hat2(obs):
        n = len(obs)
        return pass_hat_k(n, sum(o.success for o in obs), 2)

    ci = bootstrap_tasks(groups, hat2, n_boot=100, seed=0)
    assert ci.n_tasks == len(groups) and ci.low <= ci.high
