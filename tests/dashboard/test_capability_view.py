from decimal import Decimal

import pytest

from agentproof.dashboard.store import EvaluationStore
from agentproof.dashboard.views.capability import capability_view, conditions, run_drilldown
from agentproof.domain import OutcomeClass
from agentproof.reliability.observations import RunObservation

S, F, E = OutcomeClass.AGENT_SUCCESS, OutcomeClass.AGENT_FAILURE, OutcomeClass.ENVIRONMENT_ERROR


def obs(task, i, outcome, tokens=100, cost=Decimal("0.01"), output=None):
    return RunObservation(
        run_id=f"{task}_{i}",
        task_id=task,
        condition_key="base",
        repeat_index=i,
        seed=i,
        outcome=outcome,
        tokens=tokens,
        cost_usd=cost,
        final_output=output,
    )


SAMPLE = [obs("t1", i, o, tokens=100 + 10 * i) for i, o in enumerate([S, S, F, S, E])] + [
    obs("t2", i, S, output={"v": i % 2}) for i in range(5)
]


def test_metrics_keep_dimensions_and_counts():
    view = capability_view(SAMPLE, "base", ks=(1, 3))
    metrics = {r["metric"]: r for r in view.metric_rows}
    assert metrics["pass_at_1"]["dimension"] == "capability"
    assert metrics["pass_hat_3"]["dimension"] == "consistency"
    assert metrics["success_rate"]["value"] == pytest.approx((3 / 4 + 1) / 2, abs=1e-4)
    assert "aggregate_score" not in metrics


def test_task_rows_show_all_k_consistency_and_variance():
    rows = {r["task_id"]: r for r in capability_view(SAMPLE, "base", ks=(1, 3)).task_rows}
    t1, t2 = rows["t1"], rows["t2"]
    assert (t1["runs"], t1["attempts"]) == (5, 4)  # environment error is not an attempt
    assert t1["pass^3"] == pytest.approx(0.25) and t1["all_runs_succeeded"] is False
    assert t1["pass@3"] == 1.0 and t1["tokens_cv"] > 0
    assert t2["pass^3"] == 1.0 and t2["distinct_outputs"] == 2 and t2["output_agreement"] == 0.6


def test_histogram_and_drilldown():
    view = capability_view(SAMPLE, "base", ks=(1,))
    assert sum(r["tasks"] for r in view.success_histogram) == 2
    rows = run_drilldown(SAMPLE, "t1", "base")
    assert [r["repeat"] for r in rows] == [0, 1, 2, 3, 4]
    assert rows[4]["outcome"] == "environment_error" and rows[0]["cost_usd"] == "0.01"
    assert run_drilldown(SAMPLE, "t2", "base")[1]["output_sha256"] is not None


def test_view_over_stored_artifacts(artifact_root):
    store = EvaluationStore(artifact_root)
    (ev,) = store.evaluations()
    observations = store.observations(ev.key)
    conds = conditions(observations)
    assert len(conds) == 2
    for c in conds:
        view = capability_view(observations, c)
        assert {r["task_id"] for r in view.task_rows} == {o.task_id for o in observations}
    with pytest.raises(ValueError):
        capability_view(observations, "nope")
