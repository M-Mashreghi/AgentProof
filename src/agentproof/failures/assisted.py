"""Optional LLM-assisted failure classifier (Task 5.3).

The classifier is optional and pluggable: a ``ClassifierBackend`` turns a
prompt into a JSON string. No backend ships with network access; tests use
``ScriptedBackend``. The pipeline:

1. ``redact_trajectory`` keeps only observable, structural event fields
   (index, type, tool, action, error type, retry index, latency) and the *keys*
   of the final output. Argument/result hashes, attributes, confidence text, and
   output values are dropped; gold state is never available to this module.
2. ``build_prompt`` renders the taxonomy and redacted events; its hash is kept.
3. The response must be JSON ``{"primary", "event_ids", "contributing",
   "confidence", "rationale"}``. Categories must be in the taxonomy and every
   cited event id must exist in the redacted trajectory. Invalid responses fall
   back to ``ambiguous_unknown`` with ``needs_review``.
4. Review routing: a label is ``needs_review`` when confidence is below
   ``min_confidence``, the category is high-impact, or it disagrees with the
   rule-based label. Reasons are recorded. Assisted labels are suggestions;
   only human review (Task 5.4) confirms them.
"""

from __future__ import annotations

import json
from collections.abc import Callable, Sequence
from typing import Any, Protocol

from agentproof.domain.base import DomainModel, canonical_json, sha256_hex
from agentproof.domain.failures import (
    CategoryEvidence,
    FailureCategory,
    FailureLabel,
    LabelSource,
    LabelSourceKind,
    ReviewStatus,
)
from agentproof.domain.grading import GraderOutcome, OutcomeClass
from agentproof.domain.run_identity import RunIdentity
from agentproof.domain.trajectory import RunTrajectory

PROMPT_VERSION = 1
HIGH_IMPACT = frozenset(
    {
        FailureCategory.HALLUCINATED_SUCCESS,
        FailureCategory.CONSTRAINT_VIOLATION,
        FailureCategory.GRADER_ENVIRONMENT_FAILURE,
    }
)
REDACTED_FIELDS = ("event_index", "event_type", "tool_name", "action_type", "error_type")


class ClassifierBackend(Protocol):
    model_id: str
    version: int

    def complete(self, prompt: str) -> str: ...


class ScriptedBackend:
    """Deterministic backend: returns ``respond(prompt)`` (for tests and dry runs)."""

    def __init__(self, respond: Callable[[str], str], model_id: str = "scripted", version: int = 1):
        self.respond = respond
        self.model_id = model_id
        self.version = version
        self.prompts: list[str] = []

    def complete(self, prompt: str) -> str:
        self.prompts.append(prompt)
        return self.respond(prompt)


def redact_trajectory(trajectory: RunTrajectory) -> dict[str, Any]:
    events = []
    for e in trajectory.events:
        item: dict[str, Any] = {
            k: getattr(e, k) for k in REDACTED_FIELDS if getattr(e, k) is not None
        }
        if e.retry_index:
            item["retry_index"] = e.retry_index
        if e.latency_ms is not None:
            item["latency_ms"] = round(e.latency_ms, 1)
        events.append(item)
    return {
        "events": events,
        "final_output_keys": sorted(trajectory.final_output or {}),
        "has_final_output": trajectory.final_output is not None,
    }


def build_prompt(redacted: dict[str, Any], outcome: OutcomeClass) -> str:
    categories = ", ".join(c.value for c in FailureCategory)
    return (
        f"[agentproof failure classifier prompt v{PROMPT_VERSION}]\n"
        "Classify why this agent run failed. Use only the observable events below.\n"
        f"Allowed categories: {categories}.\n"
        "Cite the event_index values that support each category.\n"
        'Answer JSON: {"primary": str, "event_ids": [int], "contributing": '
        '[{"category": str, "event_ids": [int]}], "confidence": float, "rationale": str}\n'
        f"Outcome class: {outcome.value}\n"
        f"Trajectory: {canonical_json(redacted)}\n"
    )


class ReviewPolicy(DomainModel):
    min_confidence: float = 0.7
    high_impact: frozenset[FailureCategory] = HIGH_IMPACT


class AssistedClassification(DomainModel):
    label: FailureLabel
    prompt_version: int = PROMPT_VERSION
    prompt_hash: str
    response_hash: str
    valid_response: bool
    review_reasons: tuple[str, ...] = ()


def _parse(
    response: str, known_ids: set[int]
) -> tuple[CategoryEvidence, tuple[CategoryEvidence, ...], float, str]:
    data = json.loads(response)
    if not isinstance(data, dict):
        raise ValueError("response is not an object")

    def evidence(category: Any, ids: Any, rationale: str = "") -> CategoryEvidence:
        if not isinstance(ids, list) or not all(isinstance(i, int) for i in ids):
            raise ValueError("event_ids must be a list of ints")
        unknown = [i for i in ids if i not in known_ids]
        if unknown:
            raise ValueError(f"cited unknown events {unknown}")
        return CategoryEvidence(
            category=FailureCategory(category), event_ids=tuple(ids), rationale=rationale[:500]
        )

    rationale = str(data.get("rationale", ""))
    primary = evidence(data["primary"], data.get("event_ids", []), rationale)
    contributing = tuple(
        evidence(c["category"], c.get("event_ids", [])) for c in data.get("contributing", [])
    )
    confidence = float(data["confidence"])
    if not 0.0 <= confidence <= 1.0:
        raise ValueError("confidence outside [0, 1]")
    return primary, contributing, confidence, rationale


def classify(
    identity: RunIdentity,
    trajectory: RunTrajectory,
    outcome: GraderOutcome,
    backend: ClassifierBackend,
    *,
    policy: ReviewPolicy | None = None,
    rule_label: FailureLabel | None = None,
) -> AssistedClassification | None:
    if outcome.outcome is OutcomeClass.AGENT_SUCCESS:
        return None
    policy = policy or ReviewPolicy()
    redacted = redact_trajectory(trajectory)
    prompt = build_prompt(redacted, outcome.outcome)
    response = backend.complete(prompt)
    known = {e.event_index for e in trajectory.events}
    source = LabelSource(
        kind=LabelSourceKind.LLM_ASSISTED, source_id=backend.model_id, version=backend.version
    )
    reasons: list[str] = []
    valid = True
    confidence: float | None
    try:
        primary, contributing, confidence, _ = _parse(response, known)
        label = FailureLabel(
            run_id=identity.run_id,
            identity=identity,
            grader_id=outcome.grader_id,
            grader_version=outcome.grader_version,
            outcome=outcome.outcome,
            primary=primary,
            contributing=contributing,
            source=source,
            classifier_confidence=confidence,
        )
    except (ValueError, KeyError, TypeError) as exc:
        valid = False
        confidence = None
        reasons.append(f"invalid response: {type(exc).__name__}")
        label = FailureLabel(
            run_id=identity.run_id,
            identity=identity,
            grader_id=outcome.grader_id,
            grader_version=outcome.grader_version,
            outcome=outcome.outcome,
            primary=CategoryEvidence(category=FailureCategory.AMBIGUOUS_UNKNOWN),
            source=source,
        )
    if valid:
        if confidence is not None and confidence < policy.min_confidence:
            reasons.append("low confidence")
        if label.primary.category in policy.high_impact:
            reasons.append("high-impact category")
        if rule_label is not None and rule_label.primary.category is not label.primary.category:
            reasons.append(f"disagrees with rule label ({rule_label.primary.category.value})")
    status = ReviewStatus.NEEDS_REVIEW if reasons else ReviewStatus.AUTOMATIC
    return AssistedClassification(
        label=label.model_copy(update={"review_status": status}),
        prompt_hash=sha256_hex(prompt),
        response_hash=sha256_hex(response),
        valid_response=valid,
        review_reasons=tuple(reasons),
    )


def review_queue(results: Sequence[AssistedClassification]) -> list[AssistedClassification]:
    """Cases routed to human review, high-impact first, then lowest confidence."""
    flagged = [r for r in results if r.label.review_status is ReviewStatus.NEEDS_REVIEW]
    return sorted(
        flagged,
        key=lambda r: (
            "high-impact category" not in r.review_reasons,
            r.label.classifier_confidence if r.label.classifier_confidence is not None else -1.0,
            r.label.run_id,
        ),
    )
