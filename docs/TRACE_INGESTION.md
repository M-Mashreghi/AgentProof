# Trace Ingestion & Interoperability

## Goal

AgentProof should evaluate agents without requiring every agent framework to be rewritten around AgentProof.

## Canonical approach

External traces → adapter → normalized AgentProof observable trace.

## OTLP / OpenTelemetry

Support OTLP JSON trace ingestion as a primary interoperability path.
Preserve:
- trace/span ids,
- parent-child relationships,
- span names/kinds/status,
- timestamps/duration,
- GenAI model/provider metadata where available,
- token/usage attributes,
- tool/agent operation attributes,
- errors.

Do not assume every vendor uses identical GenAI attributes; retain unknown attributes in a namespaced metadata map.

## OpenAI trace export

OpenAI agent session traces can be exported as OTLP JSON. AgentProof should therefore implement OpenAI support as a thin compatibility/profile layer over the generic OTLP adapter, not a duplicate trace stack.

## Privacy

Raw prompts, tool arguments, or outputs may contain PII/secrets.
Trace adapters support:
- allowlist/denylist attributes,
- field hashing,
- structured redaction,
- payload omission with preserved hashes.

## Implementation (Task 9.1)

`agentproof.trace_ingest.otlp`:

- `ingest_otlp(payload, TraceIngestConfig)` parses OTLP JSON
  (`resourceSpans → scopeSpans → spans`) into one `IngestedTrace` per trace id.
  Each `NormalizedSpan` keeps trace/span/parent ids, name, kind, start/end
  nanoseconds, status (`unset|ok|error`) and message, operation
  (`agent|model|tool|handoff|other`, from `gen_ai.operation.name` or span-name
  prefixes), provider/model/agent/tool metadata, `TokenUsage`, and `error.type`.
  Fields that a model span should have but does not (`usage`, `model`) are listed in
  `unavailable` rather than filled in.
- Unknown attributes are kept under `otlp.unknown.<key>` (or hashed / dropped by policy).
- `RedactionPolicy` (`configs/traces/otlp.yaml`) runs before any persistence:
  `allowlist_plus_hash` (default; payload keys such as `gen_ai.input.messages`,
  `gen_ai.tool.call.arguments` become `sha256:<hex>`), `hash_all_unknown`, or
  `omit_payloads`; `deny_keys` are dropped. `RedactionReport` lists hashed/dropped
  keys and the policy hash.
- `SourceProfile` records adapter id/version, source-payload SHA-256, config SHA-256,
  and the redacted resource attributes.
- Spans whose parent id is absent are reported in `orphan_span_ids`; nothing is invented.
- `to_trajectory(trace, task_id=, agent_version=)` maps model spans to `model_call`
  events (usage + latency), tool spans to `tool_call`/`tool_result`, and error spans to
  `error` events, ordered by timestamp, with `otlp.*` provenance attributes.
- `write_ingested` is the only persistence path and writes already-redacted data.

Fixtures: `examples/otlp_trace_fixture.json`, `examples/otlp_genai_fixture.json`
(synthetic). Tests: `tests/trace_ingest/test_otlp_ingest.py`.

## OpenAI compatibility profile (Task 9.2)

`agentproof.trace_ingest.openai_profile.ingest_openai_otlp` reads OpenAI Agents
SDK-style OTLP exports (`configs/traces/openai_otlp.yaml`). It only rewrites
attributes and then calls the generic `ingest_otlp`; the resulting traces carry
`source.profile = "openai_otlp"` but use the same `NormalizedSpan` / trace store.

| OpenAI span data type | Operation | Notes |
|---|---|---|
| `agent` | `agent` | `agent.name` → `gen_ai.agent.name` |
| `generation`, `response` | `model` | `model`, `usage.*_tokens` → GenAI keys |
| `function` | `tool` | `function.name` → tool; `function.input/output` hashed as tool payloads |
| `mcp_tools` | `tool` | tool name `mcp_list_tools`, `openai.mcp.server` kept |
| `handoff` | `handoff` | `openai.handoff.from_agent/to_agent`; becomes an `action` trajectory event |
| `guardrail`, `custom` | `other` | `openai.guardrail.triggered` kept |

The span type is read from the first present key in `type_keys` (exporters differ, so
this list is configuration). Expected fields that are absent (agent name, model,
usage, tool name, handoff target, status) are listed in the span's `unavailable`
tuple; missing usage is `None`, never zero. Fixture:
`examples/openai_otlp_fixture.json` (synthetic). Tests:
`tests/trace_ingest/test_openai_profile.py`.
