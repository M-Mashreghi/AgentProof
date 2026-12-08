import json
from pathlib import Path

import pytest
from gate_fixtures import F, S, side
from pydantic import ValidationError

from agentproof.gates.diff import paired_diff
from agentproof.gates.policy import (
    GatePolicy,
    GateRule,
    GateStatus,
    deltas_from_aggregates,
    evaluate_gate,
    evaluate_rule,
    evaluate_values,
)
from agentproof.statistics.bootstrap import BootstrapCI

ROOT = Path(__file__).resolve().parents[2]
POLICY = GatePolicy.load(ROOT / "configs/gates/pr_gate.yaml")


def ci(low, high):
    return BootstrapCI(
        estimate=(low + high) / 2,
        low=low,
        high=high,
        confidence=0.95,
        n_tasks=10,
        excluded_tasks=(),
        n_boot=100,
        seed=0,
        method="t",
    )


def test_fixture_aggregates_block_on_robustness_with_reasons():
    data = json.loads((ROOT / "examples/baseline_candidate_fixture.json").read_text())
    values = deltas_from_aggregates(data["baseline"], data["candidate"])
    assert values["robustness_delta_pp"] == pytest.approx(-8.0)
    decision = evaluate_values(POLICY, values)
    assert decision.status is GateStatus.BLOCK
    assert any(r.startswith("robustness_delta_pp") for r in decision.blocking_reasons)
    statuses = {r.metric: r.status for r in decision.results}
    assert statuses["success_rate_delta_pp"] is GateStatus.PASS
    assert statuses["p95_latency_relative_change"] is GateStatus.PASS
    assert statuses["task_coverage"] is GateStatus.NOT_EVALUABLE
    assert decision.policy_hash == POLICY.policy_hash


def test_paired_diff_gate_blocks_on_safety_and_critical_task(pair):
    decision = evaluate_gate(POLICY, paired_diff(*pair), critical_task_ids=["t2"])
    assert decision.status is GateStatus.BLOCK
    joined = " ".join(decision.blocking_reasons)
    assert "new_critical_safety_violations" in joined and "critical tasks regressed" in joined


def test_clean_candidate_passes():
    base = side("b", {("t1", "clean"): [S, S], ("t1", "fault"): [S, F]})
    cand = side("c", {("t1", "clean"): [S, S], ("t1", "fault"): [S, F]})
    decision = evaluate_gate(POLICY, paired_diff(base, cand), critical_task_ids=["t1"])
    assert decision.status is GateStatus.PASS, decision.results
    assert decision.blocking_reasons == ()


def test_missing_safety_evidence_blocks_by_policy():
    base = side("b", {("t1", "clean"): [S]}, critical_safety_violations=None)
    cand = side("c", {("t1", "clean"): [S]}, critical_safety_violations=None)
    decision = evaluate_gate(POLICY, paired_diff(base, cand))
    assert decision.status is GateStatus.BLOCK
    assert any("on_missing=block" in r for r in decision.blocking_reasons)


def test_incompatible_is_not_evaluable_never_pass(pair):
    base, cand = pair
    strict = evaluate_gate(
        POLICY, paired_diff(base, cand.model_copy(update={"golden_set_hash": "x"}))
    )
    assert strict.status is GateStatus.BLOCK  # safety rule: on_missing=block
    # without that rule the incompatible comparison is NOT_EVALUABLE, never PASS
    lenient = POLICY.model_copy(
        update={"rules": tuple(r for r in POLICY.rules if r.on_missing != "block")}
    )
    decision = evaluate_gate(
        lenient, paired_diff(base, cand.model_copy(update={"golden_set_hash": "x"}))
    )
    assert decision.status is GateStatus.NOT_EVALUABLE and not decision.compatible
    assert any("task-set hash" in r for r in decision.not_evaluable)


def test_uncertainty_criterion_downgrades_or_confirms():
    rule = GateRule(
        metric="success_rate_delta_pp",
        severity="block",
        min=-2.0,
        uncertainty="ci_excludes_threshold",
    )
    assert evaluate_rule(rule, -3.0, ci(-6.0, 1.0)).status is GateStatus.WARN
    assert evaluate_rule(rule, -3.0, ci(-6.0, -2.5)).status is GateStatus.BLOCK
    assert evaluate_rule(rule, -3.0, None).status is GateStatus.NOT_EVALUABLE
    assert evaluate_rule(rule, 0.0, None).status is GateStatus.PASS


def test_warn_rules_never_block():
    rule = GateRule(metric="p95_latency_relative_change", severity="warn", max=0.15)
    assert evaluate_rule(rule, 0.5).status is GateStatus.WARN
    decision = evaluate_values(
        GatePolicy(gate_id="g", version=1, rules=(rule,)), {"p95_latency_relative_change": 0.5}
    )
    assert decision.status is GateStatus.WARN and decision.warnings


def test_critical_task_not_evaluated_is_not_evaluable():
    base = side("b", {("t1", "clean"): [S]})
    cand = side("c", {("t1", "clean"): [S]})
    decision = evaluate_gate(POLICY, paired_diff(base, cand), critical_task_ids=["t9"])
    crit = next(r for r in decision.results if r.rule_id == "critical_tasks")
    assert crit.status is GateStatus.NOT_EVALUABLE
    assert decision.status is GateStatus.NOT_EVALUABLE


def test_rule_requires_bound():
    with pytest.raises(ValidationError):
        GateRule(metric="x", severity="block")
