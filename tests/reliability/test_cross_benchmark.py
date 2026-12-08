from decimal import Decimal

import pytest

from agentproof.domain import OutcomeClass
from agentproof.reliability.cross_benchmark import (
    IncompatibleBenchmarksError,
    TaskStructure,
    benchmark_profile,
    compare_agents,
    compare_benchmarks,
)
from agentproof.reliability.observations import RunObservation

S, F = OutcomeClass.AGENT_SUCCESS, OutcomeClass.AGENT_FAILURE
E = OutcomeClass.ENVIRONMENT_ERROR
QA = TaskStructure(scoring="binary", horizon="short", interaction="qa")
CODE = TaskStructure(scoring="binary", horizon="long", interaction="code")


def runs(pattern, prefix="t", cost=Decimal("0.01")):
    """pattern: {task: [outcomes]}"""
    out = []
    for task, outcomes in pattern.items():
        for i, o in enumerate(outcomes):
            out.append(
                RunObservation(
                    run_id=f"{prefix}{task}{i}",
                    task_id=task,
                    condition_key="b",
                    repeat_index=i,
                    seed=i,
                    outcome=o,
                    cost_usd=cost,
                )
            )
    return out


def profile(bench, pattern, structure=QA, version=1, agent="a", cost=Decimal("0.01")):
    return benchmark_profile(
        bench, version, agent, structure, runs(pattern, cost=cost), k=2, n_boot=200
    )


def test_profile_dimensions_and_cost():
    p = profile("gaia", {"t1": [S, S, F], "t2": [F, F, E]})
    assert p.dimensions["capability"].estimate == pytest.approx((2 / 3 + 0) / 2)
    assert p.dimensions["infra_error_rate"].estimate == pytest.approx((0 + 1 / 3) / 2)
    assert p.dimensions["all_k"].estimate == pytest.approx((1 / 3 + 0) / 2)
    assert p.cost_per_success_usd == Decimal("0.03")
    unknown = profile("gaia", {"t1": [S]}, cost=None)
    assert unknown.cost_per_success_usd is None and not unknown.cost_known


def test_incompatible_structures_are_never_averaged():
    report = compare_benchmarks(
        [profile("gaia", {"t1": [S, S]}), profile("swe", {"t1": [F, F]}, structure=CODE)]
    )
    cap = next(r for r in report.rows if r.dimension == "capability")
    assert cap.pooled == {} and "no two benchmarks" in cap.withheld_reason
    assert set(cap.per_benchmark) == {"gaia@1", "swe@1"}
    assert any("incompatible task structures" in n for n in report.notes)


def test_compatible_structures_pool_task_weighted():
    report = compare_benchmarks(
        [
            profile("qa_a", {"t1": [S, S], "t2": [S, S]}),
            profile("qa_b", {"t1": [F, F]}),
            profile("swe", {"t1": [S, F]}, structure=CODE),
        ]
    )
    cap = next(r for r in report.rows if r.dimension == "capability")
    assert cap.pooled == {"binary/short/qa/k2/m1": pytest.approx(2 / 3)}
    assert cap.withheld_reason is None


def test_version_and_agent_mixing_is_refused():
    with pytest.raises(IncompatibleBenchmarksError, match="several versions"):
        compare_benchmarks([profile("gaia", {"t1": [S]}), profile("gaia", {"t1": [S]}, version=2)])
    with pytest.raises(IncompatibleBenchmarksError, match="mix agents"):
        compare_benchmarks([profile("x", {"t1": [S]}), profile("y", {"t1": [S]}, agent="b")])


def test_agent_comparison_reports_directions_not_an_average():
    tasks = [f"t{i}" for i in range(8)]
    cand = {
        "qa": runs({t: [S, S] for t in tasks}, "c"),
        "code": runs({t: [F, F] for t in tasks}, "c"),
    }
    base = {
        "qa": runs({t: [F, F] for t in tasks}, "b"),
        "code": runs({t: [S, S] for t in tasks}, "b"),
    }
    cmp = compare_agents(cand, base, candidate_id="new", baseline_id="old", k=2, n_boot=200)
    assert cmp.direction_counts["capability"] == {
        "better": 1,
        "worse": 1,
        "inconclusive": 0,
        "undefined": 0,
    }
    qa = next(d for d in cmp.deltas if d.benchmark == "qa" and d.dimension == "capability")
    assert qa.delta == 1.0 and qa.direction == "better"
    assert not hasattr(cmp, "average_delta")


def test_agent_comparison_requires_matched_tasks():
    with pytest.raises(IncompatibleBenchmarksError):
        compare_agents(
            {"qa": runs({"t1": [S]})},
            {"qa": runs({"t2": [S]})},
            candidate_id="a",
            baseline_id="b",
        )
    with pytest.raises(IncompatibleBenchmarksError):
        compare_agents({"qa": runs({"t1": [S]})}, {}, candidate_id="a", baseline_id="b")
