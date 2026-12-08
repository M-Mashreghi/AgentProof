import json
from pathlib import Path

from agentproof.domain.trajectory import EventType
from agentproof.trace_ingest.openai_profile import (
    OpenAIProfileConfig,
    ingest_openai_otlp,
    normalize_payload,
)
from agentproof.trace_ingest.otlp import SpanOperation, SpanStatus, TraceIngestConfig, to_trajectory

ROOT = Path(__file__).resolve().parents[2]
FIXTURE = ROOT / "examples/openai_otlp_fixture.json"


def ingest():
    cfg = OpenAIProfileConfig.load(ROOT / "configs/traces/openai_otlp.yaml")
    base = TraceIngestConfig.load(ROOT / cfg.base_adapter)
    [trace] = ingest_openai_otlp(json.loads(FIXTURE.read_text()), cfg, base)
    return {s.name: s for s in trace.spans}, trace


def test_profile_recorded_and_single_store():
    _, trace = ingest()
    assert trace.source.profile == "openai_otlp"
    assert trace.source.adapter == "otlp_json"  # generic adapter, not a duplicate store


def test_agent_model_tool_handoff_normalization():
    spans, _ = ingest()
    assert spans["triage"].operation is SpanOperation.AGENT
    assert spans["triage"].agent_name == "triage"
    resp = spans["Response"]
    assert resp.operation is SpanOperation.MODEL and resp.model == "mock-model"
    assert (resp.usage.input_tokens, resp.usage.output_tokens) == (80, 12)
    tool = spans["lookup_account"]
    assert tool.operation is SpanOperation.TOOL and tool.tool_name == "lookup_account"
    assert tool.attributes["gen_ai.tool.call.arguments"].startswith("sha256:")
    assert tool.attributes["openai.span_type"] == "function"
    hand = spans["Handoff"]
    assert hand.operation is SpanOperation.HANDOFF
    assert hand.attributes["openai.handoff.to_agent"] == "billing"
    assert hand.unavailable == ()
    err = spans["issue_credit"]
    assert err.status is SpanStatus.ERROR and err.error_type == "tool_timeout"
    assert spans["Guardrail"].attributes["openai.guardrail.triggered"] is False


def test_unavailable_fields_marked_explicitly():
    spans, _ = ingest()
    assert spans["billing"].unavailable == ("gen_ai.agent.name", "status")
    assert set(spans["Generation"].unavailable) == {"gen_ai.usage.input_tokens", "usage"}
    assert spans["Generation"].usage is None  # not fabricated as zero


def test_raw_tool_payloads_never_kept():
    _, trace = ingest()
    text = trace.model_dump_json()
    assert "A-7" not in text and "gold" not in text


def test_trajectory_includes_handoff_action():
    _, trace = ingest()
    traj = to_trajectory(trace, task_id="t", agent_version="v")
    types = [e.event_type for e in traj.events]
    assert types.count(EventType.MODEL_CALL) == 2
    assert EventType.ACTION in types and EventType.ERROR in types
    action = next(e for e in traj.events if e.event_type is EventType.ACTION)
    assert action.attributes["otlp.operation"] == "handoff"


def test_normalize_does_not_mutate_input_and_is_deterministic():
    raw = json.loads(FIXTURE.read_text())
    before = json.dumps(raw, sort_keys=True)
    a, _ = normalize_payload(raw, OpenAIProfileConfig())
    b, _ = normalize_payload(raw, OpenAIProfileConfig())
    assert json.dumps(raw, sort_keys=True) == before and a == b


def test_unknown_type_falls_back_to_generic():
    raw = json.loads((ROOT / "examples/otlp_trace_fixture.json").read_text())
    [trace] = ingest_openai_otlp(raw)
    assert [s.operation for s in trace.spans] == [SpanOperation.AGENT, SpanOperation.TOOL]
