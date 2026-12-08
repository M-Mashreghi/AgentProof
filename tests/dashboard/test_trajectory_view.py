import json

import pytest

from agentproof.dashboard.store import EvaluationStore
from agentproof.dashboard.views.trajectories import align, compare_runs, event_rows


def test_alignment_ops():
    rows = align(["plan", "tool:a", "final"], ["plan", "tool:b", "tool:b", "final"])
    ops = [r["op"] for r in rows]
    assert sorted(ops) == ["insert", "match", "match", "substitute"]  # optimal cost 2
    assert [r["left"] for r in rows if r["left"]] == ["plan", "tool:a", "final"]
    assert [r["right"] for r in rows if r["right"]] == ["plan", "tool:b", "tool:b", "final"]
    assert align([], ["x"]) == [{"left": None, "right": "x", "op": "insert"}]
    assert align(["x"], []) == [{"left": "x", "right": None, "op": "delete"}]


def test_compare_stored_runs_without_payloads(artifact_root):
    store = EvaluationStore(artifact_root)
    (ev,) = store.evaluations()
    obs = store.observations(ev.key)
    base = [o for o in obs if "f=baseline" in o.condition_key]
    fault = [o for o in obs if "f=baseline" not in o.condition_key]
    left = base[0]
    right = next(o for o in fault if o.task_id == left.task_id)
    cmp = compare_runs(left, right)
    assert 0.0 <= cmp.edit_similarity <= 1.0
    assert {r["diagnostic"] for r in cmp.diagnostics} >= {"retries", "flags"}
    assert {r["resource"] for r in cmp.resources} >= {"tokens", "cost_usd"}
    assert compare_runs(left, left).edit_similarity == 1.0
    rows = event_rows(left.trajectory)
    assert rows and set(rows[0]) >= {"event_type", "tool_name", "tokens"}
    dumped = json.dumps(rows + list(cmp.alignment), default=str)
    assert "final_output" not in dumped and "reasoning" not in dumped


def test_missing_trajectory_is_rejected(artifact_root):
    store = EvaluationStore(artifact_root)
    (ev,) = store.evaluations()
    o = store.observations(ev.key)[0]
    with pytest.raises(ValueError):
        compare_runs(o.model_copy(update={"trajectory": None}), o)
