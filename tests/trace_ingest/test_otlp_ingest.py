import json
from pathlib import Path

import pytest

from agentproof.domain.trajectory import EventType
from agentproof.trace_ingest.otlp import (
    RedactionPolicy,
    SpanOperation,
    SpanStatus,
    TraceIngestConfig,
    TraceIngestError,
    ingest_otlp,
    to_trajectory,
    write_ingested,
)

ROOT = Path(__file__).resolve().parents[2]
GENAI = ROOT / "examples/otlp_genai_fixture.json"
BASIC = ROOT / "examples/otlp_trace_fixture.json"


def load(path=GENAI):
    return json.loads(path.read_text())


def test_basic_fixture_preserves_ids_parents_and_times():
    [trace] = ingest_otlp(load(BASIC))
    assert trace.trace_id == "abc"
    root, tool = trace.spans
    assert (root.span_id, root.parent_span_id) == ("root", None)
    assert (tool.parent_span_id, tool.tool_name, tool.operation) == (
        "root",
        "get_order",
        SpanOperation.TOOL,
    )
    assert (tool.start_ns, tool.end_ns) == (2000, 3000)
    assert trace.source.resource["service.name"] == "support-agent"
    assert trace.orphan_span_ids == ()


def test_genai_fixture_status_usage_error_and_unknowns():
    [trace] = ingest_otlp(load(), TraceIngestConfig.load(ROOT / "configs/traces/otlp.yaml"))
    agent, chat, get_order, refund = trace.spans
    assert agent.operation is SpanOperation.AGENT and agent.status is SpanStatus.OK
    assert agent.unknown_attributes == {"otlp.unknown.deployment.ring": "canary"}
    assert chat.operation is SpanOperation.MODEL and chat.model == "mock-model"
    assert (chat.usage.input_tokens, chat.usage.output_tokens) == (120, 30)
    assert chat.kind == "client" and chat.provider == "mock"
    assert get_order.unknown_attributes["otlp.unknown.app.retry_policy"] == '{"max":2}'
    assert refund.status is SpanStatus.ERROR and refund.error_type == "http_500"
    assert refund.status_message == "upstream returned 500"
    assert trace.source.adapter == "otlp_json" and len(trace.source.source_sha256) == 64


def test_payloads_hashed_before_persistence(tmp_path):
    [trace] = ingest_otlp(load())
    chat = trace.spans[1]
    assert chat.attributes["gen_ai.input.messages"].startswith("sha256:")
    assert set(trace.redaction.hashed_keys) == {
        "gen_ai.input.messages",
        "gen_ai.tool.call.arguments",
    }
    text = write_ingested(trace, tmp_path).read_text()
    assert "jane@mail.test" not in text and "order_id" not in text


def test_omit_and_deny_and_no_unknowns():
    policy = RedactionPolicy(
        mode="omit_payloads", deny_keys=("host.name",), retain_unknown_attributes=False
    )
    [trace] = ingest_otlp(load(), TraceIngestConfig(redaction=policy))
    assert "gen_ai.input.messages" not in trace.spans[1].attributes
    assert trace.redaction.omitted_payload_hashes["gen_ai.input.messages"].startswith("sha256:")
    assert "host.name" in trace.redaction.dropped_keys
    assert "host.name" not in trace.source.resource
    assert all(not s.unknown_attributes for s in trace.spans)


def test_hash_all_unknown():
    [trace] = ingest_otlp(
        load(), TraceIngestConfig(redaction=RedactionPolicy(mode="hash_all_unknown"))
    )
    assert trace.spans[0].unknown_attributes["otlp.unknown.deployment.ring"].startswith("sha256:")


def test_trajectory_mapping_is_ordered_and_not_fabricated():
    [trace] = ingest_otlp(load())
    traj = to_trajectory(trace, task_id="support-42", agent_version="v1")
    kinds = [e.event_type for e in traj.events]
    assert kinds == [
        EventType.MODEL_CALL,
        EventType.TOOL_CALL,
        EventType.TOOL_RESULT,
        EventType.TOOL_CALL,
        EventType.ERROR,
    ]
    model = traj.events[0]
    assert model.token_usage.input_tokens == 120 and model.latency_ms == pytest.approx(200.0)
    assert traj.events[1].tool_call_id == "call_1"
    assert traj.events[4].error_type == "http_500"
    assert traj.events[4].attributes["otlp.parent_span_id"] == "a000000000000001"
    assert traj.wall_time_s == pytest.approx(0.9)


def test_ingestion_is_deterministic():
    a = ingest_otlp(load())
    b = ingest_otlp(json.dumps(load()))
    assert [t.model_dump() for t in a] == [t.model_dump() for t in b]


def test_orphans_reported_not_invented():
    doc = load(BASIC)
    doc["resourceSpans"][0]["scopeSpans"][0]["spans"][1]["parentSpanId"] = "missing"
    [trace] = ingest_otlp(doc)
    assert trace.orphan_span_ids == ("tool1",)
    assert {s.span_id for s in trace.spans} == {"root", "tool1"}


@pytest.mark.parametrize(
    "mutate",
    [
        lambda d: d.pop("resourceSpans"),
        lambda d: d["resourceSpans"][0]["scopeSpans"][0]["spans"][0].pop("spanId"),
        lambda d: d["resourceSpans"][0]["scopeSpans"][0]["spans"][0].update(endTimeUnixNano="1"),
        lambda d: d["resourceSpans"][0]["scopeSpans"][0]["spans"][1].update(spanId="root"),
    ],
)
def test_malformed_payloads_rejected(mutate):
    doc = load(BASIC)
    mutate(doc)
    with pytest.raises(TraceIngestError):
        ingest_otlp(doc)
