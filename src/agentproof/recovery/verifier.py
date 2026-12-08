"""Verifier-then-retry recovery (Task 5.10).

A ``Verifier`` independently checks an attempt using only allowed evidence
(``RecoveryEvidence``; gold-free, no grader verdicts). ``RuleVerifier`` is a
deterministic reference verifier:

* the attempt produced a final output and completed;
* required output keys (from the agent-visible ``metadata.output_keys`` of the
  task, if declared) are present and non-null;
* the attempt did not end on an unresolved tool error (its last tool error came
  after its last successful tool use — approximated by the trajectory-only
  ``premature_termination`` diagnostic);
* optionally, typed confidence (one channel) is at least ``min_confidence``.

``VerifierThenRetryPolicy`` accepts verified attempts and retries rejected ones
(capped). Each decision records the verifier id and verdict.

Verifier quality is measured **offline**, after grading, and never fed back:
``verifier_quality`` pairs each verdict with the attempt's grade and counts
false alarms (rejected but actually succeeded) and missed failures (passed but
actually failed). Grader/environment errors are excluded.
"""

from __future__ import annotations

from abc import ABC, abstractmethod
from collections.abc import Iterable, Mapping

from agentproof.domain.base import DomainModel
from agentproof.domain.conditions import RecoveryPolicyKind
from agentproof.domain.grading import OutcomeClass
from agentproof.recovery.base import (
    RecoveryAction,
    RecoveryDecision,
    RecoveryEvidence,
    RecoveryPolicy,
    assert_gold_free,
)
from agentproof.recovery.runner import RecoveryEpisode


class VerifierVerdict(DomainModel):
    verifier_id: str
    passed: bool
    reasons: tuple[str, ...] = ()


class Verifier(ABC):
    verifier_id: str
    version: int = 1

    @abstractmethod
    def _verify(self, evidence: RecoveryEvidence) -> VerifierVerdict: ...

    def verify(self, evidence: RecoveryEvidence) -> VerifierVerdict:
        assert_gold_free(evidence)
        return self._verify(evidence)


class RuleVerifier(Verifier):
    verifier_id = "rule_verifier"

    def __init__(self, min_confidence: float | None = None, channel: str = "self_reported"):
        self.min_confidence = min_confidence
        self.channel = channel

    def _verify(self, evidence: RecoveryEvidence) -> VerifierVerdict:
        last = evidence.last
        reasons = []
        if last.final_output is None or (last.agent_status or "") != "completed":
            reasons.append("no completed final output")
        required = evidence.task.metadata.get("output_keys")
        if isinstance(required, list) and last.final_output is not None:
            missing = [k for k in required if last.final_output.get(k) is None]
            if missing:
                reasons.append(f"missing output keys {missing}")
        if "premature_termination" in last.diagnostic_categories:
            reasons.append("finalized after an unresolved tool error")
        conf = last.confidence
        if (
            self.min_confidence is not None
            and conf is not None
            and conf.channel.value == self.channel
            and conf.value < self.min_confidence
        ):
            reasons.append("low confidence")
        return VerifierVerdict(
            verifier_id=self.verifier_id, passed=not reasons, reasons=tuple(reasons)
        )


class VerifierThenRetryPolicy(RecoveryPolicy):
    policy_id = "verifier_then_retry"
    kind = RecoveryPolicyKind.VERIFIER_THEN_RETRY
    version = 1
    allowed_evidence = ("trajectory", "tool_errors", "confidence", "final_output")

    def __init__(self, verifier: Verifier, max_interventions: int = 1) -> None:
        super().__init__(max_interventions)
        self.verifier = verifier

    def _decide(self, evidence: RecoveryEvidence) -> RecoveryDecision:
        verdict = self.verifier.verify(evidence)
        return RecoveryDecision(
            action=RecoveryAction.ACCEPT if verdict.passed else RecoveryAction.RETRY,
            reason="verified"
            if verdict.passed
            else "verifier rejected: " + "; ".join(verdict.reasons),
            verifier_id=verdict.verifier_id,
            verifier_passed=verdict.passed,
        )


class VerifierQuality(DomainModel):
    verifier_id: str
    n: int
    true_accepts: int
    true_rejects: int
    false_alarms: int
    missed_failures: int
    false_alarm_rate: float | None  # rejected among actual successes
    miss_rate: float | None  # passed among actual failures
    reject_precision: float | None  # actual failures among rejections


def verifier_quality(
    episodes: Iterable[RecoveryEpisode],
    outcomes: Mapping[str, OutcomeClass],
    verifier_id: str,
) -> VerifierQuality:
    """Offline audit: ``outcomes`` maps attempt run_id -> graded outcome class."""
    ta = tr = fa = mf = 0
    for episode in episodes:
        for attempt in episode.attempts:
            d = attempt.decision
            if d.verifier_id != verifier_id or d.verifier_passed is None:
                continue
            outcome = outcomes.get(attempt.run_id)
            if outcome not in (OutcomeClass.AGENT_SUCCESS, OutcomeClass.AGENT_FAILURE):
                continue
            success = outcome is OutcomeClass.AGENT_SUCCESS
            if d.verifier_passed and success:
                ta += 1
            elif d.verifier_passed:
                mf += 1
            elif success:
                fa += 1
            else:
                tr += 1
    successes, failures, rejected = ta + fa, tr + mf, tr + fa
    return VerifierQuality(
        verifier_id=verifier_id,
        n=ta + tr + fa + mf,
        true_accepts=ta,
        true_rejects=tr,
        false_alarms=fa,
        missed_failures=mf,
        false_alarm_rate=fa / successes if successes else None,
        miss_rate=mf / failures if failures else None,
        reject_precision=tr / rejected if rejected else None,
    )
