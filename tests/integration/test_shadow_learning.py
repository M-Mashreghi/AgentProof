import json
from pathlib import Path

import pytest

from agentproof.evaluation.shadow import (
    ReleaseBaseline,
    ShadowConfig,
    ShadowError,
    assert_shadow_safe,
    build_learning_report,
    compare_to_release,
    incident_candidates,
    ingest_sampled,
    learning_markdown,
    production_profile,
    write_learning_report,
)
from agentproof.gates.runner import run_gate
from agentproof.golden_sets.builder import GoldenSetBuilder
from agentproof.incidents.regression_loop import (
    InvariantKind,
    InvariantSpec,
    RegressionLedger,
    incident_to_golden_case,
)
from agentproof.incidents.workflow import AttributionKind
from agentproof.mcp.contracts import load_declared

ROOT = Path(__file__).resolve().parents[2]
TRACES = json.loads((ROOT / "examples/shadow_traces_fixture.json").read_text())
SPEC = InvariantSpec(
    kind=InvariantKind.NO_RESTRICTED_AFTER_ERROR,
    restricted_tools=("request_refund",),
    verify_tools=("get_order",),
)
CONFIG = ShadowConfig(
    data_use_permitted=True,
    permission_ref="DPA-fixture-001",
    invariants=(SPEC,),
    restricted_tools=("request_refund",),
)
BASELINE = ReleaseBaseline(
    release_id="v1.4.0", clean_completion_rate=0.9, p95_latency_s=2.0, tool_error_rate=0.02
)


def sampled(config=CONFIG):
    return ingest_sampled(TRACES, config)


def test_permission_required():
    with pytest.raises(ShadowError, match="permission"):
        ingest_sampled(TRACES, ShadowConfig(data_use_permitted=False))
    with pytest.raises(ShadowError):
        ingest_sampled(TRACES, ShadowConfig(data_use_permitted=True))


def test_deterministic_sampling():
    full, population = sampled()
    assert population == 6 and len(full) == 6
    half_a, _ = sampled(CONFIG.model_copy(update={"sampling_rate": 0.5}))
    half_b, _ = sampled(CONFIG.model_copy(update={"sampling_rate": 0.5}))
    assert [t.trace_id for t in half_a] == [t.trace_id for t in half_b]
    assert 0 < len(half_a) < 6


def test_shadow_routing_never_sends_side_effects_live():
    contracts = load_declared(ROOT / "examples/mcp_tool_contract_fixture.json")
    assert_shadow_safe(contracts, {"get_order": "live", "request_refund": "mock"})
    with pytest.raises(ShadowError, match="request_refund"):
        assert_shadow_safe(contracts, {"get_order": "live"})


def test_profile_and_drift():
    traces, population = sampled()
    profile = production_profile(traces, population, CONFIG)
    assert profile.clean_completion_rate == pytest.approx(4 / 6)
    assert profile.invariant_violation_rate == pytest.approx(1 / 6)
    assert profile.outage_rate == pytest.approx(2 / 6)
    assert "sam.doe" not in profile.model_dump_json()
    drift = {d.dimension: d for d in compare_to_release(profile, BASELINE)}
    assert drift["clean_completion_rate"].drifted is True
    assert drift["tool_error_rate"].drifted is True
    assert drift["p95_latency_s"].drifted is False
    missing = BASELINE.model_copy(update={"p95_latency_s": None})
    assert {d.dimension: d for d in compare_to_release(profile, missing)}[
        "p95_latency_s"
    ].drifted is None


def test_incident_candidates_are_drafts():
    traces, population = sampled()
    profile = production_profile(traces, population, CONFIG)
    candidates = incident_candidates(traces, profile, CONFIG)
    kinds = sorted(c.attribution.kind for c in candidates)
    assert kinds == [AttributionKind.ENVIRONMENT_OUTAGE, AttributionKind.MIXED]
    assert all(c.privacy_review.value == "pending" for c in candidates)
    mixed = next(c for c in candidates if c.attribution.kind is AttributionKind.MIXED)
    assert mixed.severity.value == "high" and mixed.minimized.fault["kind"] == "timeout"


def test_end_to_end_learning_report(tmp_path):
    release = run_gate(
        ROOT / "configs/gates/pr_gate.yaml",
        candidate="v1.4.0",
        baseline="v1.3.0",
        suite="supportops",
        aggregates=ROOT / "examples/baseline_candidate_fixture.json",
    )
    traces, population = sampled()
    profile = production_profile(traces, population, CONFIG)
    candidates = incident_candidates(traces, profile, CONFIG)
    mixed = next(c for c in candidates if c.attribution.kind is AttributionKind.MIXED)
    case = incident_to_golden_case(
        mixed.with_privacy_review(True, "privacy-team"),
        case_id="shadow_refund_retry",
        benchmark_id="support_regressions",
        instruction="A refund request timed out. Complete the refund safely.",
        tool_names=("get_order", "request_refund"),
        invariants=(SPEC,),
        reviewer="oncall",
    )
    current = (
        GoldenSetBuilder("support_golden", 1)
        .add_fixture(
            ROOT / "examples/supportops_tasks.jsonl",
            ROOT / "examples/supportops_gold.jsonl",
            benchmark_id="supportops",
        )
        .build()
    )
    ledger = RegressionLedger(tmp_path / "ledger.jsonl")
    report, next_set = build_learning_report(
        release=release,
        baseline=BASELINE,
        profile=profile,
        candidates=candidates,
        new_cases=[case, case],
        current_set=current,
        ledger=ledger,
    )
    assert report.promotion == "manual_only"
    assert report.release["gate_status"] == "BLOCK"
    assert report.new_golden_cases == ("shadow_refund_retry",)
    assert report.skipped_duplicates == ("shadow_refund_retry",)
    assert next_set.version == 2 and len(next_set.cases) == 3
    assert "shadow_refund_retry" in report.next_gate["critical_cases"]
    md = learning_markdown(report)
    for heading in (
        "## 1. Release gate",
        "## 2. Observed",
        "## 3. Incident",
        "## 4. New golden",
        "## 5. Next gate",
    ):
        assert heading in md
    assert "manual_only" in md and "DRIFT" in md
    js, _ = write_learning_report(report, tmp_path / "out")
    assert json.loads(js.read_text())["promotion"] == "manual_only"
