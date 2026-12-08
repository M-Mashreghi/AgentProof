"""OpenAI agent OTLP compatibility profile (Task 9.2).

A *thin* layer over :mod:`agentproof.trace_ingest.otlp`: OpenAI Agents SDK span
data (``agent``, ``generation``/``response``, ``function``/``mcp_tools``,
``handoff``, ``guardrail``, ``custom``) exported as OTLP JSON is rewritten into
OpenTelemetry GenAI attribute names and then ingested by the generic adapter, so
there is exactly one trace store and one normalized span model.

Where the export does not carry a field (agent name, model, usage, tool name,
handoff target, status) the span lists it in ``unavailable``; nothing is guessed.
Tool inputs/outputs are mapped onto the payload keys that the redaction policy
hashes before persistence.
"""

from __future__ import annotations

import copy
from collections.abc import Mapping
from pathlib import Path
from typing import Any

import yaml

from agentproof.domain.base import DomainModel
from agentproof.trace_ingest.otlp import (
    IngestedTrace,
    SpanOperation,
    TraceIngestConfig,
    ingest_otlp,
)

PROFILE = "openai_otlp"
DEFAULT_TYPE_KEYS = ("openai.agents.span_data.type", "openai.span.type", "span_data.type")
# OpenAI span-data type -> GenAI operation name understood by the generic adapter.
TYPE_TO_OPERATION = {
    "agent": "invoke_agent",
    "generation": "chat",
    "response": "chat",
    "function": "execute_tool",
    "mcp_tools": "execute_tool",
    "handoff": "handoff",
    "guardrail": "guardrail",
    "custom": "custom",
}
# Exported attribute aliases -> canonical keys (payload targets are hashed by policy).
ALIASES = {
    "agent.name": "gen_ai.agent.name",
    "openai.agent.name": "gen_ai.agent.name",
    "function.name": "gen_ai.tool.name",
    "mcp.server": "openai.mcp.server",
    "function.input": "gen_ai.tool.call.arguments",
    "function.output": "gen_ai.tool.call.result",
    "model": "gen_ai.request.model",
    "response.model": "gen_ai.response.model",
    "usage.input_tokens": "gen_ai.usage.input_tokens",
    "usage.output_tokens": "gen_ai.usage.output_tokens",
    "handoff.from_agent": "openai.handoff.from_agent",
    "handoff.to_agent": "openai.handoff.to_agent",
    "guardrail.triggered": "openai.guardrail.triggered",
}
PROFILE_KEYS = (
    "openai.span_type",
    "openai.mcp.server",
    "openai.handoff.from_agent",
    "openai.handoff.to_agent",
    "openai.guardrail.triggered",
)
REQUIRED_BY_TYPE = {
    "agent": ("gen_ai.agent.name",),
    "generation": ("gen_ai.request.model", "gen_ai.usage.input_tokens"),
    "response": ("gen_ai.request.model", "gen_ai.usage.input_tokens"),
    "function": ("gen_ai.tool.name",),
    "mcp_tools": ("openai.mcp.server",),
    "handoff": ("openai.handoff.to_agent",),
}


class OpenAIProfileConfig(DomainModel):
    adapter: str = "openai_otlp_profile"
    base_adapter: str = "configs/traces/otlp.yaml"
    version: int = 1
    map_agent_tool_spans: bool = True
    type_keys: tuple[str, ...] = DEFAULT_TYPE_KEYS

    @classmethod
    def load(cls, path: Path) -> OpenAIProfileConfig:
        return cls.model_validate(yaml.safe_load(path.read_text(encoding="utf-8")) or {})


def _get(attrs: list[dict[str, Any]], key: str) -> Any:
    for item in attrs:
        if item.get("key") == key:
            value = item.get("value") or {}
            return next(iter(value.values()), None)
    return None


def _set(attrs: list[dict[str, Any]], key: str, value: Mapping[str, Any]) -> None:
    attrs[:] = [a for a in attrs if a.get("key") != key]
    attrs.append({"key": key, "value": dict(value)})


def span_type(span: Mapping[str, Any], type_keys: tuple[str, ...]) -> str | None:
    attrs = span.get("attributes") or []
    for key in type_keys:
        value = _get(attrs, key)
        if value:
            return str(value).lower()
    return None


def normalize_payload(
    payload: Mapping[str, Any], config: OpenAIProfileConfig
) -> tuple[dict[str, Any], dict[str, tuple[str, ...]]]:
    """Rewrite OpenAI span attributes to GenAI names; return payload + missing fields."""
    data = copy.deepcopy(dict(payload))
    missing: dict[str, tuple[str, ...]] = {}
    for rs in data.get("resourceSpans") or []:
        for ss in rs.get("scopeSpans") or []:
            for span in ss.get("spans") or []:
                attrs: list[dict[str, Any]] = span.setdefault("attributes", [])
                kind = span_type(span, config.type_keys)
                for item in list(attrs):
                    target = ALIASES.get(str(item.get("key")))
                    if target and _get(attrs, target) is None:
                        _set(attrs, target, item.get("value") or {})
                        attrs.remove(item)
                if kind is None:
                    continue
                _set(attrs, "openai.span_type", {"stringValue": kind})
                for key in config.type_keys:
                    attrs[:] = [a for a in attrs if a.get("key") != key]
                op = TYPE_TO_OPERATION.get(kind)
                if (
                    op
                    and config.map_agent_tool_spans
                    and _get(attrs, "gen_ai.operation.name") is None
                ):
                    _set(attrs, "gen_ai.operation.name", {"stringValue": op})
                if kind == "mcp_tools" and _get(attrs, "gen_ai.tool.name") is None:
                    _set(attrs, "gen_ai.tool.name", {"stringValue": "mcp_list_tools"})
                absent = [k for k in REQUIRED_BY_TYPE.get(kind, ()) if _get(attrs, k) is None]
                if not span.get("status"):
                    absent.append("status")
                if absent:
                    missing[str(span.get("spanId"))] = tuple(absent)
    return data, missing


def ingest_openai_otlp(
    payload: Mapping[str, Any],
    config: OpenAIProfileConfig | None = None,
    base: TraceIngestConfig | None = None,
) -> list[IngestedTrace]:
    """Ingest an OpenAI agent OTLP export via the generic OTLP adapter."""
    config = config or OpenAIProfileConfig()
    base = base or TraceIngestConfig()
    base = base.model_copy(
        update={
            "redaction": base.redaction.model_copy(
                update={"allow_keys": tuple(sorted({*base.redaction.allow_keys, *PROFILE_KEYS}))}
            )
        }
    )
    data, missing = normalize_payload(payload, config)
    traces = ingest_otlp(data, base, profile=PROFILE)
    out = []
    for trace in traces:
        spans = []
        for span in trace.spans:
            extra = missing.get(span.span_id, ())
            if (
                span.operation is SpanOperation.HANDOFF
                and "openai.handoff.to_agent" in span.attributes
            ):
                extra = tuple(k for k in extra if k != "openai.handoff.to_agent")
            unavailable = tuple(sorted({*span.unavailable, *extra}))
            spans.append(span.model_copy(update={"unavailable": unavailable}))
        out.append(trace.model_copy(update={"spans": tuple(spans)}))
    return out
