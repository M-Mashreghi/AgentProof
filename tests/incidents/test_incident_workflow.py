import json
from pathlib import Path

import pytest

from agentproof.incidents.workflow import (
    AttributionKind,
    IncidentError,
    IncidentStore,
    PrivacyReview,
    RedactionConfig,
    ReproductionStatus,
    import_incident,
    redact_obj,
    redact_text,
)

ROOT = Path(__file__).resolve().parents[2]
RECORD = json.loads((ROOT / "examples/incident_fixture.json").read_text())
TRACE = json.loads((ROOT / "examples/incident_trace_fixture.json").read_text())
CONFIG = RedactionConfig(restricted_tools=("request_refund",))


def incident():
    return import_incident(RECORD | {"discovered_at": "2026-11-02"}, TRACE, CONFIG)


def test_redact_text_and_objects():
    fake = "token=abc123xyz"  # release-audit: allow-fake-secret
    text, kinds = redact_text(f"mail sam@mail.test card 4111 1111 1111 1111 {fake}")
    assert "sam@mail.test" not in text and "4111" not in text and "abc123xyz" not in text
    assert {"email", "card_number", "assigned_secret"} <= set(kinds)
    obj, found = redact_obj({"user.id": "u-1", "note": ["call +1 555 123 4567"]}, ["user.id"])
    assert obj["user.id"].startswith("[redacted:key:") and "555" not in obj["note"][0]
    assert "key:user.id" in found and "phone" in found


def test_import_never_keeps_raw_payloads_or_identifiers(tmp_path):
    case = incident()
    dumped = case.model_dump_json()
    for raw in ("sam.doe@mail.test", "cust-7781", "4111", "O-200"):
        assert raw not in dumped
    assert case.contains_pii
    assert "key:customer.email" in case.redaction_kinds
    assert "hashed:gen_ai.input.messages" in case.redaction_kinds
    path = IncidentStore(tmp_path / "incidents").save(case)
    assert "sam.doe" not in path.read_text()
    assert IncidentStore(tmp_path / "incidents").load("INC-001") == case


def test_outage_separated_from_agent_behaviour():
    case = incident()
    attr = case.attribution
    assert attr.kind is AttributionKind.MIXED and attr.needs_review
    assert attr.outage_span_ids == ("c000000000000004",)
    assert attr.agent_span_ids == ("c000000000000006",)
    assert "without re-verifying" in attr.hypothesis


def test_pure_outage_when_agent_reverifies():
    trace = json.loads(json.dumps(TRACE))
    spans = trace["resourceSpans"][0]["scopeSpans"][0]["spans"]
    get_order = dict(
        spans[2],
        spanId="c000000000000009",
        startTimeUnixNano="1700000001400500000",
        endTimeUnixNano="1700000001405000000",
    )
    spans.append(get_order)
    case = import_incident(RECORD, trace, CONFIG)
    assert case.attribution.kind is AttributionKind.ENVIRONMENT_OUTAGE


def test_agent_behaviour_when_no_outage():
    trace = json.loads(json.dumps(TRACE))
    spans = trace["resourceSpans"][0]["scopeSpans"][0]["spans"]
    spans[3]["status"] = {"code": 1}
    spans[3]["attributes"] = [a for a in spans[3]["attributes"] if a["key"] != "error.type"]
    assert import_incident(RECORD, trace, CONFIG).attribution.kind is (
        AttributionKind.AGENT_BEHAVIOR
    )


def test_no_trace_is_unknown():
    case = import_incident(RECORD, None, CONFIG)
    assert case.attribution.kind is AttributionKind.UNKNOWN and case.minimized is None


def test_minimized_reproducible_case():
    m = incident().minimized
    assert [s.tool for s in m.steps] == ["get_order", "request_refund", "request_refund"]
    assert m.steps[1].error_type == "timeout"
    assert m.fault == {"kind": "timeout", "tool": "request_refund", "trigger": {"call_index": 0}}
    assert m.dropped_spans == 4 and m.kept_spans == 3
    assert "re-verified" in m.invariant
    assert m.steps[0].args_hash.startswith("sha256:")


def test_metadata_and_lifecycle():
    case = incident()
    assert case.severity.value == "high" and case.discovered_at.isoformat() == "2026-11-02"
    assert case.reproduction is ReproductionStatus.NOT_ATTEMPTED
    assert case.privacy_review is PrivacyReview.PENDING and case.golden_case_id is None
    with pytest.raises(IncidentError, match="never published automatically"):
        case.public_summary()
    rejected = case.with_privacy_review(False, "privacy-team")
    with pytest.raises(IncidentError):
        rejected.public_summary()
    approved = (
        case.with_privacy_review(True, "privacy-team")
        .with_reproduction(ReproductionStatus.REPRODUCED)
        .link_golden("inc_001_refund_retry")
    )
    summary = approved.public_summary()
    assert summary["golden_case_id"] == "inc_001_refund_retry"
    assert "c000000000000004" not in json.dumps(summary)  # no raw trace ids/payloads


def test_import_is_deterministic():
    assert incident().model_dump() == incident().model_dump()
