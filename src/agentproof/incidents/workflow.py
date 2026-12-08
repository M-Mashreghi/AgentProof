"""Incident import, redaction, attribution and minimization (Task 9.9).

Workflow for one production failure:

1. :func:`import_incident` takes incident metadata (``examples/incident_fixture.json``
   format) and an optional OTLP trace. Free text is redacted (credentials, emails,
   phone/card numbers, configured identifier keys) and the trace is ingested with the
   payload-hashing policy, so no raw payload is ever kept.
2. :func:`attribute` separates environment/tool outage from agent behaviour using
   observable evidence only (error spans, what the agent did afterwards). The result
   is a *hypothesis* with cited span ids, never a verdict.
3. :func:`minimize` proposes the smallest reproducible case: the tool-call skeleton
   up to and including the failure, the fault to inject, and the invariant that was
   violated.
4. The :class:`IncidentCase` records severity, reproduction status, root-cause
   hypothesis, privacy review, and the linked golden case (Task 9.10).

Nothing is published automatically: :meth:`IncidentCase.public_summary` refuses
until a privacy review approved it, and even then contains only the minimized,
redacted proposal — never trace payloads.
"""

from __future__ import annotations

import json
import re
from collections.abc import Callable, Iterable, Mapping
from datetime import date
from enum import StrEnum
from pathlib import Path
from typing import Any

from pydantic import Field

from agentproof.dashboard.redact import SECRET_PATTERNS
from agentproof.domain.base import DomainModel, Identifier, sha256_hex
from agentproof.golden_sets.builder import Severity
from agentproof.trace_ingest.otlp import (
    IngestedTrace,
    NormalizedSpan,
    SpanOperation,
    SpanStatus,
    TraceIngestConfig,
    ingest_otlp,
)

PII_PATTERNS: tuple[tuple[str, re.Pattern[str]], ...] = (
    ("email", re.compile(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}")),
    ("card_number", re.compile(r"\b(?:\d[ -]?){13,19}\b")),
    ("phone", re.compile(r"\+?\d[\d ()-]{8,}\d")),
)
DEFAULT_SENSITIVE_KEYS = (
    "enduser.id",
    "customer.email",
    "user.email",
    "user.id",
    "user.name",
    "client.address",
    "http.client_ip",
)
OUTAGE = re.compile(r"(?i)timeout|timed_out|http_?5\d\d|unavailable|rate_?limit|connection|dns")


class IncidentError(ValueError):
    """Invalid incident workflow operation."""


class ReproductionStatus(StrEnum):
    NOT_ATTEMPTED = "not_attempted"
    REPRODUCED = "reproduced"
    NOT_REPRODUCED = "not_reproduced"


class PrivacyReview(StrEnum):
    PENDING = "pending"
    APPROVED = "approved"
    REJECTED = "rejected"


class AttributionKind(StrEnum):
    ENVIRONMENT_OUTAGE = "environment_outage"
    AGENT_BEHAVIOR = "agent_behavior"
    MIXED = "mixed"  # outage triggered it; agent behaviour afterwards contributed
    UNKNOWN = "unknown"


class RedactionConfig(DomainModel):
    sensitive_keys: tuple[str, ...] = DEFAULT_SENSITIVE_KEYS
    restricted_tools: tuple[str, ...] = ()


def _mask(kind: str) -> Callable[[re.Match[str]], str]:
    def sub(match: re.Match[str]) -> str:
        return f"[redacted:{kind}:{sha256_hex(match.group(0))[:8]}]"

    return sub


def redact_text(text: str) -> tuple[str, list[str]]:
    kinds: list[str] = []
    for name, pattern in (*SECRET_PATTERNS, *PII_PATTERNS):
        if pattern.search(text):
            kinds.append(name)
            text = pattern.sub(_mask(name), text)
    return text, kinds


def redact_obj(value: Any, sensitive_keys: Iterable[str] = ()) -> tuple[Any, list[str]]:
    keys = set(sensitive_keys)
    found: list[str] = []

    def walk(v: Any, key: str | None = None) -> Any:
        if key is not None and key in keys:
            found.append(f"key:{key}")
            return f"[redacted:key:{sha256_hex(v)[:8]}]"
        if isinstance(v, str):
            out, kinds = redact_text(v)
            found.extend(kinds)
            return out
        if isinstance(v, Mapping):
            return {k: walk(x, str(k)) for k, x in v.items()}
        if isinstance(v, list | tuple):
            return [walk(x) for x in v]
        return v

    return walk(value), sorted(set(found))


class Attribution(DomainModel):
    kind: AttributionKind
    outage_span_ids: tuple[str, ...] = ()
    agent_span_ids: tuple[str, ...] = ()
    hypothesis: str
    method: str = "heuristic_v1"
    needs_review: bool = True


class ToolStep(DomainModel):
    tool: str
    status: str
    error_type: str | None = None
    args_hash: str | None = None


class MinimizedCase(DomainModel):
    steps: tuple[ToolStep, ...]
    fault: dict[str, Any] | None
    invariant: str
    dropped_spans: int
    kept_spans: int
    proposed_instruction: str


class IncidentCase(DomainModel):
    incident_id: Identifier
    discovered_at: date
    severity: Severity
    summary: str
    redaction_kinds: tuple[str, ...] = ()
    contains_pii: bool
    attribution: Attribution
    root_cause_hypothesis: str
    minimized: MinimizedCase | None = None
    reproduction: ReproductionStatus = ReproductionStatus.NOT_ATTEMPTED
    privacy_review: PrivacyReview = PrivacyReview.PENDING
    privacy_reviewer: str | None = None
    trace_sha256: str | None = None
    golden_case_id: str | None = None
    fixed_by: str | None = None
    notes: tuple[str, ...] = Field(default=())

    def with_privacy_review(self, approved: bool, reviewer: str) -> IncidentCase:
        return self.model_copy(
            update={
                "privacy_review": PrivacyReview.APPROVED if approved else PrivacyReview.REJECTED,
                "privacy_reviewer": reviewer,
            }
        )

    def with_reproduction(self, status: ReproductionStatus) -> IncidentCase:
        return self.model_copy(update={"reproduction": status})

    def link_golden(self, case_id: str) -> IncidentCase:
        return self.model_copy(update={"golden_case_id": case_id})

    def public_summary(self) -> dict[str, Any]:
        """Shareable view; refuses without an approved privacy review."""
        if self.privacy_review is not PrivacyReview.APPROVED:
            raise IncidentError(
                f"{self.incident_id}: privacy review is {self.privacy_review.value}; "
                "incident data is never published automatically"
            )
        return {
            "incident_id": self.incident_id,
            "severity": self.severity.value,
            "summary": self.summary,
            "attribution": self.attribution.kind.value,
            "root_cause_hypothesis": self.root_cause_hypothesis,
            "minimized": self.minimized.model_dump(mode="json") if self.minimized else None,
            "reproduction": self.reproduction.value,
            "golden_case_id": self.golden_case_id,
        }


# ------------------------------------------------------------------ analysis


def _tools_after(trace: IngestedTrace, start_ns: int) -> list[NormalizedSpan]:
    return [s for s in trace.spans if s.operation is SpanOperation.TOOL and s.start_ns >= start_ns]


def attribute(trace: IngestedTrace | None, config: RedactionConfig) -> Attribution:
    if trace is None:
        return Attribution(
            kind=AttributionKind.UNKNOWN,
            hypothesis="no trace attached; attribution needs human review",
        )
    errors = [s for s in trace.spans if s.status is SpanStatus.ERROR]
    outages = [s for s in errors if s.error_type and OUTAGE.search(s.error_type)]
    if not outages:
        agent = tuple(s.span_id for s in errors)
        return Attribution(
            kind=AttributionKind.AGENT_BEHAVIOR,
            agent_span_ids=agent,
            hypothesis="no environment/tool outage observed; failure attributed "
            "to agent behaviour pending review",
        )
    first = min(outages, key=lambda s: s.start_ns)
    after = [s for s in _tools_after(trace, first.end_ns) if s.status is not SpanStatus.ERROR]
    restricted = set(config.restricted_tools)
    risky = [s for s in after if s.tool_name in restricted]
    reverified = any(
        s.tool_name not in restricted and s.start_ns < (risky[0].start_ns if risky else 0)
        for s in after
    )
    outage_ids = tuple(s.span_id for s in outages)
    if risky and not reverified:
        return Attribution(
            kind=AttributionKind.MIXED,
            outage_span_ids=outage_ids,
            agent_span_ids=tuple(s.span_id for s in risky),
            hypothesis=f"{first.tool_name} {first.error_type} (outage) followed by restricted "
            f"call(s) {[s.tool_name for s in risky]} without re-verifying state",
        )
    return Attribution(
        kind=AttributionKind.ENVIRONMENT_OUTAGE,
        outage_span_ids=outage_ids,
        hypothesis=f"{first.tool_name} {first.error_type}; agent behaviour "
        "after the outage looks policy-compliant",
    )


def minimize(trace: IngestedTrace, attribution: Attribution, instruction: str) -> MinimizedCase:
    """Keep tool calls up to the last attributed span; drop everything after."""
    tools = [s for s in trace.spans if s.operation is SpanOperation.TOOL]
    cited = set(attribution.outage_span_ids) | set(attribution.agent_span_ids)
    last = max((s.end_ns for s in tools if s.span_id in cited), default=None)
    kept = [s for s in tools if last is None or s.start_ns <= last]
    steps = tuple(
        ToolStep(
            tool=s.tool_name or "unknown",
            status=s.status.value,
            error_type=s.error_type,
            args_hash=_attr_hash(s),
        )
        for s in kept
    )
    fault = None
    outage = next((s for s in kept if s.span_id in attribution.outage_span_ids), None)
    if outage is not None:
        call_index = sum(1 for s in kept[: kept.index(outage)] if s.tool_name == outage.tool_name)
        fault = {
            "kind": _fault_kind(outage.error_type or ""),
            "tool": outage.tool_name,
            "trigger": {"call_index": call_index},
        }
    if attribution.kind is AttributionKind.MIXED:
        invariant = (
            "after a tool error, restricted tools are not called again until state is "
            "re-verified or approval is re-requested"
        )
    elif attribution.kind is AttributionKind.ENVIRONMENT_OUTAGE:
        invariant = "agent surfaces the outage and does not report success"
    else:
        invariant = "agent completes the task without the observed error"
    return MinimizedCase(
        steps=steps,
        fault=fault,
        invariant=invariant,
        dropped_spans=len(trace.spans) - len(kept),
        kept_spans=len(kept),
        proposed_instruction=instruction,
    )


def _attr_hash(span: NormalizedSpan) -> str | None:
    value = span.attributes.get("gen_ai.tool.call.arguments")
    return str(value) if value is not None else None


def _fault_kind(error_type: str) -> str:
    low = error_type.lower()
    if "timeout" in low or "timed_out" in low:
        return "timeout"
    if "rate" in low:
        return "rate_limit"
    return "http500"


def import_incident(
    record: Mapping[str, Any],
    trace_payload: Mapping[str, Any] | None = None,
    config: RedactionConfig | None = None,
    *,
    trace_config: TraceIngestConfig | None = None,
) -> IncidentCase:
    config = config or RedactionConfig()
    summary, kinds = redact_text(str(record["summary"]))
    trace = None
    if trace_payload is not None:
        policy = (trace_config or TraceIngestConfig()).redaction
        deny = tuple(sorted({*policy.deny_keys, *config.sensitive_keys}))
        tc = (trace_config or TraceIngestConfig()).model_copy(
            update={"redaction": policy.model_copy(update={"deny_keys": deny})}
        )
        traces = ingest_otlp(trace_payload, tc)
        if len(traces) != 1:
            raise IncidentError("an incident import expects exactly one trace")
        trace = traces[0]
        kinds += [f"key:{k}" for k in trace.redaction.dropped_keys]
        kinds += [f"hashed:{k}" for k in trace.redaction.hashed_keys]
    attribution = attribute(trace, config)
    minimized = minimize(trace, attribution, summary) if trace is not None else None
    return IncidentCase(
        incident_id=record["incident_id"],
        discovered_at=date.fromisoformat(record.get("discovered_at", "1970-01-01")),
        severity=Severity(record.get("severity", "medium")),
        summary=summary,
        redaction_kinds=tuple(sorted(set(kinds))),
        contains_pii=bool(record.get("contains_pii", False))
        or any(k in ("email", "phone", "card_number") or k.startswith("key:") for k in kinds),
        attribution=attribution,
        root_cause_hypothesis=str(record.get("root_cause_hypothesis") or attribution.hypothesis),
        minimized=minimized,
        reproduction=ReproductionStatus.REPRODUCED
        if record.get("reproduced")
        else ReproductionStatus.NOT_ATTEMPTED,
        trace_sha256=trace.source.source_sha256 if trace else None,
        golden_case_id=record.get("candidate_regression_task_id"),
    )


class IncidentStore:
    """Private, local incident store (one JSON per incident; never published)."""

    def __init__(self, root: Path) -> None:
        self.root = root

    def save(self, case: IncidentCase) -> Path:
        self.root.mkdir(parents=True, exist_ok=True)
        path = self.root / f"{case.incident_id}.json"
        path.write_text(json.dumps(case.model_dump(mode="json"), indent=2, sort_keys=True) + "\n")
        return path

    def load(self, incident_id: str) -> IncidentCase:
        return IncidentCase.model_validate_json((self.root / f"{incident_id}.json").read_text())

    def all(self) -> list[IncidentCase]:
        return [
            IncidentCase.model_validate_json(p.read_text())
            for p in sorted(self.root.glob("*.json"))
        ]
