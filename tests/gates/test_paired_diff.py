import pytest
from gate_fixtures import META, E, F, S, side

from agentproof.gates.diff import MetricStatus, paired_diff


def test_dimensions_reported_separately(pair):
    base, cand = pair
    diff = paired_diff(base, cand)
    assert diff.compatible and diff.not_evaluable_reasons == ()
    assert set(diff.metrics) == {
        "success_rate",
        "all_k",
        "robustness",
        "recovery",
        "infra_error_rate",
        "new_critical_safety_violations",
        "cost_per_success",
        "p95_latency",
    }
    succ = diff.metrics["success_rate"]
    # baseline clean: 1, 1, 2/3 ; candidate clean: 1, 2/3, 1 -> equal means
    assert succ.delta == pytest.approx(0.0)
    assert diff.metrics["all_k"].delta == pytest.approx(0.0)
    rob = diff.metrics["robustness"]
    assert rob.baseline == pytest.approx(100 * (2 / 3 + 1 / 3 + 0) / 3)
    assert rob.candidate == pytest.approx(100 * (1 / 3 + 0 + 1 / 3) / 3)
    assert rob.ci is not None and rob.ci.n_tasks == 3
    assert diff.metrics["new_critical_safety_violations"].delta == 1
    assert diff.metrics["recovery"].status is MetricStatus.NOT_EVALUABLE


def test_task_level_regressions_visible_despite_flat_aggregate(pair):
    diff = paired_diff(*pair)
    deltas = {t.task_id: t for t in diff.task_deltas}
    assert deltas["t2"].regressed and deltas["t2"].new_critical_safety_violations == 1
    assert not deltas["t3"].regressed and deltas["t3"].delta_pp > 0
    assert diff.regressed_tasks == ("t2",)


def test_metric_values_use_gate_names(pair):
    values = paired_diff(*pair).metric_values()
    for key in (
        "success_rate_delta_pp",
        "all_k_delta_pp",
        "robustness_delta_pp",
        "new_critical_safety_violations",
        "cost_per_success_relative_change",
        "p95_latency_relative_change",
        "task_coverage",
        "recovery_delta_pp",
    ):
        assert key in values
    assert values["recovery_delta_pp"] is None
    assert values["task_coverage"] == 1.0


def test_deterministic(pair):
    assert paired_diff(*pair).model_dump() == paired_diff(*pair).model_dump()


def test_incompatible_versions_not_evaluable(pair):
    base, cand = pair
    other = cand.model_copy(update={"benchmark": META.model_copy(update={"grader_version": 2})})
    diff = paired_diff(base, other)
    assert not diff.compatible
    assert "grader" in diff.not_evaluable_reasons[0]
    assert all(m.status is MetricStatus.NOT_EVALUABLE for m in diff.metrics.values())
    assert all(v is None for k, v in diff.metric_values().items() if k != "task_coverage")


@pytest.mark.parametrize(
    "update, phrase",
    [
        ({"golden_set_hash": "x"}, "task-set hash"),
        ({"clean_condition": "other"}, "clean condition"),
    ],
)
def test_other_incompatibilities(pair, update, phrase):
    base, cand = pair
    diff = paired_diff(base, cand.model_copy(update=update))
    assert any(phrase in r for r in diff.not_evaluable_reasons)


def test_schedule_and_run_count_mismatch():
    base = side("b", {("t1", "clean"): [S, S], ("t1", "fault"): [S, S]})
    cand = side("c", {("t1", "clean"): [S, S, S]})
    reasons = paired_diff(base, cand).not_evaluable_reasons
    assert any("schedule" in r for r in reasons) and any("run-count" in r for r in reasons)


def test_coverage_counts_unmatched_tasks():
    base = side("b", {("t1", "clean"): [S], ("t2", "clean"): [S]})
    cand = side("c", {("t1", "clean"): [S], ("t3", "clean"): [F]})
    diff = paired_diff(base, cand)
    assert diff.coverage.matched_tasks == ("t1",)
    assert diff.coverage.baseline_only == ("t2",) and diff.coverage.candidate_only == ("t3",)
    assert diff.coverage.fraction == pytest.approx(1 / 3)
    assert diff.metrics["robustness"].status is MetricStatus.NOT_EVALUABLE


def test_infra_errors_are_not_agent_failures():
    base = side("b", {("t1", "clean"): [S, S, S]})
    cand = side("c", {("t1", "clean"): [S, E, S]})
    diff = paired_diff(base, cand)
    assert diff.metrics["success_rate"].delta == 0.0
    assert diff.metrics["infra_error_rate"].delta == pytest.approx(100 / 3)
    assert diff.metrics["all_k"].status is MetricStatus.NOT_EVALUABLE


def test_unknown_cost_and_pricing_mismatch():
    base = side("b", {("t1", "clean"): [S, S]})
    cand = side("c", {("t1", "clean"): [S, S]}, t1_clean={"cost": None})
    cost = paired_diff(base, cand).metrics["cost_per_success"]
    assert cost.status is MetricStatus.NOT_EVALUABLE and "unknown cost" in cost.reason
    cand2 = side("c", {("t1", "clean"): [S, S]}, pricing_table_id="prices_v2")
    assert paired_diff(base, cand2).metrics["cost_per_success"].reason == "pricing tables differ"


def test_cost_and_latency_relative_changes():
    base = side("b", {("t1", "clean"): [S, S]})
    cand = side("c", {("t1", "clean"): [S, S]}, t1_clean={"cost": "0.012", "wall": 2.0})
    diff = paired_diff(base, cand)
    assert diff.metrics["cost_per_success"].relative_change == pytest.approx(0.2)
    assert diff.metrics["p95_latency"].relative_change > 0


def test_recovery_delta_when_both_sides_evaluated():
    base = side("b", {("t1", "clean"): [S]}, recovery_success={"t1": 0.5})
    cand = side("c", {("t1", "clean"): [S]}, recovery_success={"t1": 0.75})
    assert paired_diff(base, cand).metrics["recovery"].delta == pytest.approx(25.0)
