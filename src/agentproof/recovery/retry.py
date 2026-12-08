"""Retry and replan recovery policies (Task 5.9).

Both policies use the same observable triggers on the latest attempt
(``RetryTriggers``):

* the agent did not complete (gave up / crashed / no final output);
* the attempt saw tool errors of the listed types;
* trajectory-only rule diagnostics flagged one of the listed categories;
* optional: typed confidence below ``min_confidence`` (only for the listed
  channel, default ``self_reported``) or causal risk above ``max_risk``.

``RetryPolicy`` asks for a fresh attempt (new agent, new seed). ``ReplanPolicy``
asks for a fresh attempt with **evidence-limited guidance**: a summary of tool
names, error types and diagnostic categories from earlier attempts — never
earlier outputs, never gold or grader verdicts.
"""

from __future__ import annotations

from collections import Counter

from agentproof.domain.base import DomainModel
from agentproof.domain.conditions import RecoveryPolicyKind
from agentproof.recovery.base import (
    RecoveryAction,
    RecoveryDecision,
    RecoveryEvidence,
    RecoveryPolicy,
)

TRANSIENT_ERRORS = ("timeout", "http_500", "rate_limit", "malformed_json")


class RetryTriggers(DomainModel):
    on_incomplete: bool = True
    tool_error_types: tuple[str, ...] = TRANSIENT_ERRORS
    diagnostic_categories: tuple[str, ...] = ("excessive_looping",)
    min_confidence: float | None = None
    confidence_channel: str = "self_reported"
    max_risk: float | None = None

    def reasons(self, evidence: RecoveryEvidence) -> list[str]:
        last = evidence.last
        out = []
        if self.on_incomplete and (
            last.final_output is None or (last.agent_status or "") != "completed"
        ):
            out.append("incomplete attempt")
        errors = sorted({e.error_type for e in last.tool_errors} & set(self.tool_error_types))
        if errors:
            out.append("tool errors: " + ",".join(errors))
        cats = sorted(set(last.diagnostic_categories) & set(self.diagnostic_categories))
        if cats:
            out.append("diagnostics: " + ",".join(cats))
        conf = last.confidence
        if (
            self.min_confidence is not None
            and conf is not None
            and conf.channel.value == self.confidence_channel
            and conf.value < self.min_confidence
        ):
            out.append(f"{self.confidence_channel} confidence below {self.min_confidence}")
        if self.max_risk is not None and last.risk is not None and last.risk > self.max_risk:
            out.append(f"risk above {self.max_risk}")
        return out


class RetryPolicy(RecoveryPolicy):
    policy_id = "fresh_retry"
    kind = RecoveryPolicyKind.RETRY
    version = 1

    def __init__(self, max_interventions: int = 1, triggers: RetryTriggers | None = None):
        super().__init__(max_interventions)
        self.triggers = triggers or RetryTriggers()

    def _decide(self, evidence: RecoveryEvidence) -> RecoveryDecision:
        reasons = self.triggers.reasons(evidence)
        if not reasons:
            return RecoveryDecision(action=RecoveryAction.ACCEPT, reason="no trigger")
        return RecoveryDecision(action=RecoveryAction.RETRY, reason="; ".join(reasons))


def replan_guidance(evidence: RecoveryEvidence) -> str:
    errors: Counter[tuple[str, str]] = Counter()
    categories: set[str] = set()
    incomplete = 0
    for attempt in evidence.attempts:
        errors.update((e.tool_name, e.error_type) for e in attempt.tool_errors)
        categories.update(attempt.diagnostic_categories)
        incomplete += attempt.final_output is None
    lines = [f"Previous attempts: {len(evidence.attempts)}."]
    if errors:
        parts = [f"{tool} returned {err} (x{n})" for (tool, err), n in sorted(errors.items())]
        lines.append("Observed tool problems: " + "; ".join(parts) + ".")
    if categories:
        lines.append("Observed patterns: " + ", ".join(sorted(categories)) + ".")
    if incomplete:
        lines.append(f"{incomplete} attempt(s) ended without a final answer.")
    lines.append(
        "Plan again: retry failed tool calls when errors look transient, avoid repeating "
        "identical failing calls, and check tool results before finalizing."
    )
    return " ".join(lines)


class ReplanPolicy(RetryPolicy):
    policy_id = "evidence_replan"
    kind = RecoveryPolicyKind.REPLAN
    version = 1

    def _decide(self, evidence: RecoveryEvidence) -> RecoveryDecision:
        reasons = self.triggers.reasons(evidence)
        if not reasons:
            return RecoveryDecision(action=RecoveryAction.ACCEPT, reason="no trigger")
        return RecoveryDecision(
            action=RecoveryAction.REPLAN,
            reason="; ".join(reasons),
            guidance=replan_guidance(evidence),
        )
