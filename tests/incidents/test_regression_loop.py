import json
from pathlib import Path

import pytest

from agentproof.golden_sets.builder import (
    GoldenSetBuilder,
    SourceKind,
    load_golden_set,
    write_golden_set,
)
from agentproof.incidents.regression_loop import (
    DuplicateRegressionError,
    InvariantKind,
    InvariantSpec,
    RegressionLedger,
    RegressionLoopError,
    apply_verification,
    check_invariant,
    incident_to_golden_case,
    verify_fix,
)
from agentproof.incidents.workflow import RedactionConfig, ReproductionStatus, import_incident
from agentproof.trace_ingest.otlp import ingest_otlp, to_trajectory

ROOT = Path(__file__).resolve().parents[2]
RECORD = json.loads((ROOT / "examples/incident_fixture.json").read_text())
TRACE = json.loads((ROOT / "examples/incident_trace_fixture.json").read_text())
SPEC = InvariantSpec(
    kind=InvariantKind.NO_RESTRICTED_AFTER_ERROR,
    restricted_tools=("request_refund",),
    verify_tools=("get_order",),
)


def approved_incident():
    case = import_incident(RECORD, TRACE, RedactionConfig(restricted_tools=("request_refund",)))
    return case.with_privacy_review(True, "privacy-team")


def trajectory(payload):
    [trace] = ingest_otlp(payload)
    return to_trajectory(trace, task_id="inc", agent_version="v")


def fixed_payload():
    fixed = json.loads(json.dumps(TRACE))
    spans = fixed["resourceSpans"][0]["scopeSpans"][0]["spans"]
    spans.append(
        dict(
            spans[2],
            spanId="c000000000000009",
            startTimeUnixNano="1700000001400500000",
            endTimeUnixNano="1700000001405000000",
        )
    )
    return fixed


def golden_case(**kw):
    return incident_to_golden_case(
        approved_incident(),
        case_id="inc_001_refund_retry",
        benchmark_id="support_regressions",
        instruction="A refund request timed out. Complete the refund for order O-200 safely.",
        tool_names=("get_order", "request_refund"),
        invariants=(SPEC,),
        reviewer="oncall",
        **kw,
    )


def test_requires_privacy_review_and_minimized_case():
    pending = import_incident(RECORD, TRACE)
    with pytest.raises(RegressionLoopError, match="privacy"):
        incident_to_golden_case(
            pending,
            case_id="x",
            benchmark_id="b",
            instruction="i",
            tool_names=(),
            invariants=(SPEC,),
            reviewer="r",
        )
    no_trace = import_incident(RECORD, None).with_privacy_review(True, "p")
    with pytest.raises(RegressionLoopError, match="minimized"):
        incident_to_golden_case(
            no_trace,
            case_id="x",
            benchmark_id="b",
            instruction="i",
            tool_names=(),
            invariants=(SPEC,),
            reviewer="r",
        )


def test_golden_case_has_versioned_invariants_in_hidden_state_only():
    case = golden_case()
    assert case.provenance.kind is SourceKind.INCIDENT and case.incident_id == "INC-001"
    assert case.critical and case.severity.value == "high"
    hidden = case.task.hidden
    assert hidden.grader_config["invariant_version"] == 1
    assert hidden.expected["invariants"][0]["kind"] == SPEC.kind.value
    assert hidden.grader_config["fault"]["kind"] == "timeout"
    assert "invariants" not in case.task.public.model_dump_json()


def test_invariant_checker():
    assert not check_invariant(trajectory(TRACE), SPEC).holds
    assert check_invariant(trajectory(fixed_payload()), SPEC).holds
    spec = InvariantSpec(kind=InvariantKind.MAX_TOOL_ERRORS, max_errors=0)
    assert not check_invariant(trajectory(TRACE), spec).holds


def test_verify_fix_old_reproduces_new_resolves():
    case = golden_case()
    result = verify_fix(
        case, old=trajectory(TRACE), new=trajectory(fixed_payload()), fixed_by="commit:abc1234"
    )
    assert result.reproduced and result.resolved and result.verified
    case2, incident2 = apply_verification(case, approved_incident(), result)
    assert case2.fixed_by == "commit:abc1234" and incident2.fixed_by == "commit:abc1234"
    assert incident2.reproduction is ReproductionStatus.REPRODUCED
    assert incident2.golden_case_id == case.case_id


def test_verification_not_assumed_when_impractical():
    result = verify_fix(golden_case(), old=None, new=None, fixed_by="v2")
    assert not result.verified
    case, incident = apply_verification(golden_case(), approved_incident(), result)
    assert case.fixed_by is None and incident.reproduction is ReproductionStatus.NOT_REPRODUCED


def test_unfixed_candidate_not_resolved():
    result = verify_fix(golden_case(), old=trajectory(TRACE), new=trajectory(TRACE), fixed_by="v2")
    assert result.reproduced and not result.resolved


def test_ledger_prevents_duplicates(tmp_path):
    ledger = RegressionLedger(tmp_path / "regressions.jsonl")
    ledger.register(golden_case(), "support_golden")
    with pytest.raises(DuplicateRegressionError, match="already covered"):
        ledger.register(golden_case(), "support_golden")
    other = golden_case().model_copy(update={"incident_id": "INC-002", "case_id": "other"})
    with pytest.raises(DuplicateRegressionError, match="duplicates"):
        ledger.register(other, "support_golden")
    assert len(ledger.entries()) == 1


def test_case_joins_versioned_golden_set(tmp_path):
    builder = GoldenSetBuilder("support_golden", 2).add_fixture(
        ROOT / "examples/supportops_tasks.jsonl",
        ROOT / "examples/supportops_gold.jsonl",
        benchmark_id="supportops",
    )
    golden = builder.add(golden_case()).build()
    assert "inc_001_refund_retry" in golden.critical_case_ids
    loaded = load_golden_set(write_golden_set(golden, tmp_path))
    assert loaded.content_hash() == golden.content_hash()
    assert loaded.hidden_for("inc_001_refund_retry").expected["invariants"]
