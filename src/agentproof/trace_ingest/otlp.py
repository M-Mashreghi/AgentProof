"""OTLP / OpenTelemetry JSON trace ingestion (Task 9.1).

External OTLP JSON (``resourceSpans → scopeSpans → spans``) is normalized into
:class:`NormalizedSpan` records and, from there, into the observable
:class:`~agentproof.domain.trajectory.RunTrajectory` model.

Preserved per span: trace/span ids, parent relationships, name, kind, start/end
timestamps, status (+message), GenAI model/provider/agent/tool metadata, token
usage, and error type. Attributes that AgentProof does not understand are kept in
a namespaced ``otlp.unknown.<key>`` map (when the policy allows) instead of being
dropped or misinterpreted.

Redaction runs **before** anything is persisted: payload-bearing attributes
(prompts, messages, tool arguments/results by default) are replaced by
``sha256:<hex>`` hashes, denied keys are dropped, and the report lists exactly
which keys were hashed or dropped. Missing steps are never fabricated: an
unknown parent id is reported as an orphan, not invented.
"""

from __future__ import annotations

import json
import re
from collections.abc import Mapping
from datetime import UTC, datetime
from enum import StrEnum
from pathlib import Path
from typing import Any

import yaml
from pydantic import Field

from agentproof.domain.base import DomainModel, canonical_json, sha256_hex
from agentproof.domain.trajectory import EventType, RunTrajectory, TokenUsage, TrajectoryEvent

UNKNOWN_NS = "otlp.unknown."
ATTR = str | int | float | bool

# Attributes AgentProof interprets (OpenTelemetry GenAI semantic conventions + common aliases).
KNOWN_KEYS = frozenset(
    {
        "gen_ai.operation.name",
        "gen_ai.system",
        "gen_ai.provider.name",
        "gen_ai.request.model",
        "gen_ai.response.model",
        "gen_ai.agent.name",
        "gen_ai.agent.id",
        "gen_ai.tool.name",
        "gen_ai.tool.call.id",
        "gen_ai.usage.input_tokens",
        "gen_ai.usage.output_tokens",
        "gen_ai.usage.prompt_tokens",
        "gen_ai.usage.completion_tokens",
        "tool.name",
        "error.type",
        "service.name",
    }
)
# Payload-bearing attributes: hashed (never stored raw) under the default policy.
PAYLOAD_KEYS = frozenset(
    {
        "gen_ai.prompt",
        "gen_ai.completion",
        "gen_ai.input.messages",
        "gen_ai.output.messages",
        "gen_ai.system_instructions",
        "gen_ai.tool.call.arguments",
        "gen_ai.tool.call.result",
        "input.value",
        "output.value",
    }
)
_ID_SAFE = re.compile(r"[^A-Za-z0-9_.:-]")


class TraceIngestError(ValueError):
    """The OTLP payload is malformed or violates the trace contract."""


class SpanOperation(StrEnum):
    AGENT = "agent"
    MODEL = "model"
    TOOL = "tool"
    HANDOFF = "handoff"
    OTHER = "other"


class SpanStatus(StrEnum):
    UNSET = "unset"
    OK = "ok"
    ERROR = "error"


class RedactionPolicy(DomainModel):
    """Applied before persistence. ``mode``:

    * ``allowlist_plus_hash`` — known keys kept, payload/hash keys hashed, other keys
      kept as namespaced unknowns only if ``retain_unknown_attributes``;
    * ``hash_all_unknown`` — like above but unknown values are hashed, not kept raw;
    * ``omit_payloads`` — payload keys dropped entirely (hash still recorded in report).
    """

    mode: str = Field(
        default="allowlist_plus_hash",
        pattern=r"^(allowlist_plus_hash|hash_all_unknown|omit_payloads)$",
    )
    retain_unknown_attributes: bool = True
    hash_keys: tuple[str, ...] = tuple(sorted(PAYLOAD_KEYS))
    deny_keys: tuple[str, ...] = ()
    allow_keys: tuple[str, ...] = ()


class RedactionReport(DomainModel):
    policy_hash: str
    hashed_keys: tuple[str, ...] = ()
    dropped_keys: tuple[str, ...] = ()
    omitted_payload_hashes: dict[str, str] = {}


class SourceProfile(DomainModel):
    adapter: str
    adapter_version: int
    profile: str = "otlp_json"
    source_sha256: str
    config_sha256: str
    resource: dict[str, ATTR] = {}


class NormalizedSpan(DomainModel):
    trace_id: str
    span_id: str
    parent_span_id: str | None = None
    name: str
    kind: str = "internal"
    start_ns: int = Field(ge=0)
    end_ns: int = Field(ge=0)
    status: SpanStatus = SpanStatus.UNSET
    status_message: str | None = None
    operation: SpanOperation = SpanOperation.OTHER
    provider: str | None = None
    model: str | None = None
    agent_name: str | None = None
    tool_name: str | None = None
    tool_call_id: str | None = None
    usage: TokenUsage | None = None
    error_type: str | None = None
    attributes: dict[str, ATTR] = {}
    unknown_attributes: dict[str, ATTR] = {}
    unavailable: tuple[str, ...] = ()

    @property
    def duration_ms(self) -> float:
        return (self.end_ns - self.start_ns) / 1e6


class IngestedTrace(DomainModel):
    trace_id: str
    source: SourceProfile
    spans: tuple[NormalizedSpan, ...]
    orphan_span_ids: tuple[str, ...] = ()
    redaction: RedactionReport

    def children(self, span_id: str) -> tuple[NormalizedSpan, ...]:
        return tuple(s for s in self.spans if s.parent_span_id == span_id)

    @property
    def roots(self) -> tuple[NormalizedSpan, ...]:
        return tuple(s for s in self.spans if s.parent_span_id is None)


class TraceIngestConfig(DomainModel):
    adapter: str = "otlp_json"
    version: int = 1
    redaction: RedactionPolicy = RedactionPolicy()

    @classmethod
    def load(cls, path: Path) -> TraceIngestConfig:
        raw = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
        return cls.model_validate(raw)


# --------------------------------------------------------------------------- parsing


def _value(v: Mapping[str, Any]) -> ATTR:
    if "stringValue" in v:
        return str(v["stringValue"])
    if "boolValue" in v:
        return bool(v["boolValue"])
    if "intValue" in v:
        return int(v["intValue"])
    if "doubleValue" in v:
        return float(v["doubleValue"])
    if "arrayValue" in v:
        return canonical_json([_value(x) for x in v["arrayValue"].get("values", [])])
    if "kvlistValue" in v:
        return canonical_json(_attrs(v["kvlistValue"].get("values", [])))
    if "bytesValue" in v:
        return str(v["bytesValue"])
    return canonical_json(dict(v))


def _attrs(items: Any) -> dict[str, ATTR]:
    if items is None:
        return {}
    if not isinstance(items, list):
        raise TraceIngestError("attributes must be a list of {key, value}")
    out: dict[str, ATTR] = {}
    for item in items:
        if not isinstance(item, dict) or "key" not in item:
            raise TraceIngestError(f"malformed attribute: {item!r}")
        out[str(item["key"])] = _value(item.get("value") or {})
    return out


_STATUS = {0: SpanStatus.UNSET, 1: SpanStatus.OK, 2: SpanStatus.ERROR}
_STATUS_NAMES = {
    "STATUS_CODE_UNSET": SpanStatus.UNSET,
    "STATUS_CODE_OK": SpanStatus.OK,
    "STATUS_CODE_ERROR": SpanStatus.ERROR,
}
_KINDS = {0: "unspecified", 1: "internal", 2: "server", 3: "client", 4: "producer", 5: "consumer"}


def _status(raw: Any) -> tuple[SpanStatus, str | None]:
    if not raw:
        return SpanStatus.UNSET, None
    code = raw.get("code", 0)
    status = _STATUS_NAMES.get(code) if isinstance(code, str) else _STATUS.get(int(code))
    if status is None:
        raise TraceIngestError(f"unknown status code {code!r}")
    return status, raw.get("message") or None


def _kind(raw: Any) -> str:
    if raw is None:
        return "internal"
    if isinstance(raw, str):
        return raw.removeprefix("SPAN_KIND_").lower()
    return _KINDS.get(int(raw), "unspecified")


def classify(name: str, attrs: Mapping[str, ATTR]) -> SpanOperation:
    op = str(attrs.get("gen_ai.operation.name", "")).lower()
    lname = name.lower()
    if op == "execute_tool" or lname.startswith("execute_tool") or "gen_ai.tool.name" in attrs:
        return SpanOperation.TOOL
    if "tool.name" in attrs:
        return SpanOperation.TOOL
    if op in {"invoke_agent", "create_agent"} or lname.startswith("invoke_agent"):
        return SpanOperation.AGENT
    if op in {"chat", "text_completion", "generate_content", "embeddings"}:
        return SpanOperation.MODEL
    if lname.startswith(("chat", "text_completion", "generate_content")):
        return SpanOperation.MODEL
    if "handoff" in op or lname.startswith("handoff"):
        return SpanOperation.HANDOFF
    return SpanOperation.OTHER


def _redact(
    attrs: dict[str, ATTR],
    policy: RedactionPolicy,
    hashed: set[str],
    dropped: set[str],
    omitted: dict[str, str],
) -> tuple[dict[str, ATTR], dict[str, ATTR]]:
    known: dict[str, ATTR] = {}
    unknown: dict[str, ATTR] = {}
    hash_keys = set(policy.hash_keys)
    for key in sorted(attrs):
        value = attrs[key]
        if key in policy.deny_keys:
            dropped.add(key)
            continue
        if key in hash_keys:
            digest = "sha256:" + sha256_hex(value)
            if policy.mode == "omit_payloads":
                dropped.add(key)
                omitted[key] = digest
            else:
                hashed.add(key)
                known[key] = digest
            continue
        if key in KNOWN_KEYS or key in policy.allow_keys:
            known[key] = value
            continue
        if not policy.retain_unknown_attributes:
            dropped.add(key)
        elif policy.mode == "hash_all_unknown":
            hashed.add(key)
            unknown[UNKNOWN_NS + key] = "sha256:" + sha256_hex(value)
        else:
            unknown[UNKNOWN_NS + key] = value
    return known, unknown


def _int(value: ATTR | None) -> int | None:
    if value is None or isinstance(value, bool):
        return None
    try:
        return int(value)
    except (TypeError, ValueError):
        return None


def _usage(attrs: Mapping[str, ATTR]) -> TokenUsage | None:
    inp = _int(attrs.get("gen_ai.usage.input_tokens", attrs.get("gen_ai.usage.prompt_tokens")))
    out = _int(attrs.get("gen_ai.usage.output_tokens", attrs.get("gen_ai.usage.completion_tokens")))
    if inp is None and out is None:
        return None
    return TokenUsage(input_tokens=inp or 0, output_tokens=out or 0)


def _opt_str(value: ATTR | None) -> str | None:
    return None if value is None else str(value)


def ingest_otlp(
    payload: Mapping[str, Any] | str | bytes,
    config: TraceIngestConfig | None = None,
    *,
    profile: str = "otlp_json",
) -> list[IngestedTrace]:
    """Parse an OTLP JSON export into one :class:`IngestedTrace` per trace id."""
    config = config or TraceIngestConfig()
    raw_text = payload if isinstance(payload, str | bytes) else json.dumps(payload)
    data = json.loads(raw_text) if isinstance(payload, str | bytes) else dict(payload)
    source_sha = sha256_hex(data)
    if not isinstance(data.get("resourceSpans"), list):
        raise TraceIngestError("OTLP JSON requires a resourceSpans list")
    policy = config.redaction
    by_trace: dict[str, list[NormalizedSpan]] = {}
    resources: dict[str, dict[str, ATTR]] = {}
    reports: dict[str, tuple[set[str], set[str], dict[str, str]]] = {}
    for rs in data["resourceSpans"]:
        resource = _attrs((rs.get("resource") or {}).get("attributes"))
        for ss in rs.get("scopeSpans") or rs.get("instrumentationLibrarySpans") or []:
            for span in ss.get("spans") or []:
                for key in ("traceId", "spanId", "name", "startTimeUnixNano", "endTimeUnixNano"):
                    if key not in span:
                        raise TraceIngestError(f"span missing required field {key!r}")
                trace_id = str(span["traceId"])
                hashed, dropped, omitted = reports.setdefault(trace_id, (set(), set(), {}))
                resources.setdefault(trace_id, {}).update(
                    _redact(resource, policy, hashed, dropped, omitted)[0]
                )
                attrs = _attrs(span.get("attributes"))
                operation = classify(str(span["name"]), attrs)
                known, unknown = _redact(attrs, policy, hashed, dropped, omitted)
                status, message = _status(span.get("status"))
                start, end = int(span["startTimeUnixNano"]), int(span["endTimeUnixNano"])
                if end < start:
                    raise TraceIngestError(f"span {span['spanId']} ends before it starts")
                tool_name = _opt_str(attrs.get("gen_ai.tool.name", attrs.get("tool.name")))
                if operation is SpanOperation.TOOL and tool_name is None:
                    tool_name = str(span["name"]).removeprefix("execute_tool").strip() or None
                error_type = _opt_str(attrs.get("error.type"))
                if status is SpanStatus.ERROR and error_type is None:
                    error_type = "span_error"
                usage = _usage(attrs)
                model = _opt_str(
                    attrs.get("gen_ai.response.model", attrs.get("gen_ai.request.model"))
                )
                unavailable = []
                if operation is SpanOperation.MODEL and usage is None:
                    unavailable.append("usage")
                if operation is SpanOperation.MODEL and model is None:
                    unavailable.append("model")
                by_trace.setdefault(trace_id, []).append(
                    NormalizedSpan(
                        trace_id=trace_id,
                        span_id=str(span["spanId"]),
                        parent_span_id=str(span["parentSpanId"])
                        if span.get("parentSpanId")
                        else None,
                        name=str(span["name"]),
                        kind=_kind(span.get("kind")),
                        start_ns=start,
                        end_ns=end,
                        status=status,
                        status_message=message,
                        operation=operation,
                        provider=_opt_str(
                            attrs.get("gen_ai.provider.name", attrs.get("gen_ai.system"))
                        ),
                        model=model,
                        agent_name=_opt_str(attrs.get("gen_ai.agent.name")),
                        tool_name=tool_name,
                        tool_call_id=_opt_str(attrs.get("gen_ai.tool.call.id")),
                        usage=usage,
                        error_type=error_type,
                        attributes=known,
                        unknown_attributes=unknown,
                        unavailable=tuple(unavailable),
                    )
                )
    traces = []
    for trace_id in sorted(by_trace):
        spans = sorted(by_trace[trace_id], key=lambda s: (s.start_ns, s.end_ns, s.span_id))
        ids = [s.span_id for s in spans]
        if len(ids) != len(set(ids)):
            raise TraceIngestError(f"duplicate span ids in trace {trace_id}")
        orphans = tuple(
            s.span_id for s in spans if s.parent_span_id and s.parent_span_id not in set(ids)
        )
        hashed, dropped, omitted = reports[trace_id]
        traces.append(
            IngestedTrace(
                trace_id=trace_id,
                source=SourceProfile(
                    adapter=config.adapter,
                    adapter_version=config.version,
                    profile=profile,
                    source_sha256=source_sha,
                    config_sha256=sha256_hex(config),
                    resource=resources.get(trace_id, {}),
                ),
                spans=tuple(spans),
                orphan_span_ids=orphans,
                redaction=RedactionReport(
                    policy_hash=sha256_hex(policy),
                    hashed_keys=tuple(sorted(hashed)),
                    dropped_keys=tuple(sorted(dropped)),
                    omitted_payload_hashes=dict(sorted(omitted.items())),
                ),
            )
        )
    return traces


# ----------------------------------------------------------------- trajectory mapping


def _ident(value: str) -> str:
    cleaned = _ID_SAFE.sub("_", value).lstrip("_.:-")
    return cleaned or "x"


def _ts(ns: int) -> datetime:
    return datetime.fromtimestamp(ns / 1e9, tz=UTC)


def to_trajectory(
    trace: IngestedTrace, *, task_id: str, agent_version: str, run_id: str | None = None
) -> RunTrajectory:
    """Map normalized spans to observable trajectory events (no fabricated steps)."""
    if not trace.spans:
        raise TraceIngestError("trace has no spans")
    pending: list[tuple[int, int, dict[str, Any]]] = []
    for order, span in enumerate(trace.spans):
        base: dict[str, ATTR] = {
            "otlp.trace_id": span.trace_id,
            "otlp.span_id": span.span_id,
            "otlp.span_name": span.name,
            "otlp.operation": span.operation.value,
        }
        if span.parent_span_id:
            base["otlp.parent_span_id"] = span.parent_span_id
        if span.agent_name:
            base["gen_ai.agent.name"] = span.agent_name
        if span.provider:
            base["gen_ai.provider.name"] = span.provider
        if span.unavailable:
            base["otlp.unavailable"] = ",".join(span.unavailable)
        if span.operation is SpanOperation.MODEL:
            pending.append(
                (
                    span.end_ns,
                    order * 3,
                    {
                        "event_type": EventType.MODEL_CALL,
                        "model_call_id": _ident(span.span_id),
                        "token_usage": span.usage,
                        "latency_ms": span.duration_ms,
                        "attributes": base | ({"gen_ai.model": span.model} if span.model else {}),
                    },
                )
            )
        elif span.operation is SpanOperation.TOOL:
            tool = _ident(span.tool_name or "unknown_tool")
            call_id = _ident(span.tool_call_id or span.span_id)
            pending.append(
                (
                    span.start_ns,
                    order * 3,
                    {
                        "event_type": EventType.TOOL_CALL,
                        "tool_name": tool,
                        "tool_call_id": call_id,
                        "attributes": base,
                    },
                )
            )
            if span.status is not SpanStatus.ERROR:
                pending.append(
                    (
                        span.end_ns,
                        order * 3 + 1,
                        {
                            "event_type": EventType.TOOL_RESULT,
                            "tool_name": tool,
                            "tool_call_id": call_id,
                            "latency_ms": span.duration_ms,
                            "attributes": base,
                        },
                    )
                )
        elif span.operation is SpanOperation.HANDOFF:
            pending.append(
                (
                    span.start_ns,
                    order * 3,
                    {
                        "event_type": EventType.ACTION,
                        "attributes": base,
                    },
                )
            )
        if span.status is SpanStatus.ERROR:
            pending.append(
                (
                    span.end_ns,
                    order * 3 + 2,
                    {
                        "event_type": EventType.ERROR,
                        "error_type": _ident(span.error_type or "span_error"),
                        "tool_name": _ident(span.tool_name) if span.tool_name else None,
                        "attributes": base
                        | (
                            {"otlp.status_message": span.status_message}
                            if span.status_message
                            else {}
                        ),
                    },
                )
            )
    pending.sort(key=lambda item: (item[0], item[1]))
    events = tuple(
        TrajectoryEvent(event_index=i, timestamp=_ts(ns), **fields)
        for i, (ns, _, fields) in enumerate(pending)
    )
    start = min(s.start_ns for s in trace.spans)
    end = max(s.end_ns for s in trace.spans)
    return RunTrajectory(
        run_id=_ident(run_id or f"otlp-{trace.trace_id}"),
        task_id=_ident(task_id),
        agent_version=_ident(agent_version),
        started_at=_ts(start),
        ended_at=_ts(end),
        events=events,
    )


def write_ingested(trace: IngestedTrace, out_dir: Path) -> Path:
    """Persist an already-redacted trace (the only persistence entry point)."""
    out_dir.mkdir(parents=True, exist_ok=True)
    path = out_dir / f"trace_{_ident(trace.trace_id)}.json"
    path.write_text(canonical_json(trace) + "\n", encoding="utf-8")
    return path
