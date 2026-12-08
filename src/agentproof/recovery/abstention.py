"""Selective abstention and simulated escalation (Task 5.11).

``SelectiveAbstentionPolicy`` withholds an attempt's answer (``abstain``) or
routes it to a **simulated** escalation queue (``escalate``; no real person or
external system is contacted, and escalation never produces an answer) when a
gold-free signal crosses a threshold:

* ``signal="risk"`` — causal failure risk from a checkpoint predictor; accept
  when ``1 - risk >= threshold``;
* ``signal="confidence"`` — typed confidence of one channel; accept when
  ``confidence >= threshold``. Attempts without the signal are accepted and
  counted as ``unscored``.

The threshold is chosen on a **validation** set with
``reliability.selective.select_threshold`` (lowest threshold whose validation
risk ≤ ``target_risk``) via ``from_validation`` and frozen before evaluation.

``selective_report`` reports coverage vs. risk on evaluation episodes: coverage
(answered / attempts), selective risk (failures among answered), the
no-abstention risk for comparison, abstention and escalation counts, and the
simulated escalation cost (``None`` when no unit cost is configured).
"""

from __future__ import annotations

from collections.abc import Iterable, Sequence
from decimal import Decimal
from typing import Literal

from agentproof.domain.base import DomainModel
from agentproof.domain.conditions import RecoveryPolicyKind
from agentproof.domain.grading import OutcomeClass
from agentproof.recovery.base import (
    RecoveryAction,
    RecoveryDecision,
    RecoveryEvidence,
    RecoveryPolicy,
)
from agentproof.recovery.runner import RecoveryEpisode
from agentproof.reliability.selective import select_threshold

Signal = Literal["risk", "confidence"]


class SelectiveAbstentionPolicy(RecoveryPolicy):
    policy_id = "selective_abstention"
    kind = RecoveryPolicyKind.SELECTIVE_ABSTENTION
    version = 1
    allowed_evidence = ("risk", "confidence")
    withhold_action = RecoveryAction.ABSTAIN

    def __init__(
        self,
        threshold: float | None,
        *,
        signal: Signal = "risk",
        channel: str = "self_reported",
        target_risk: float | None = None,
    ) -> None:
        super().__init__(max_interventions=0)
        self.threshold = threshold
        self.signal: Signal = signal
        self.channel = channel
        self.target_risk = target_risk

    @classmethod
    def from_validation(
        cls,
        scores: Sequence[float],
        successes: Sequence[bool],
        target_risk: float,
        *,
        signal: Signal = "risk",
        channel: str = "self_reported",
    ) -> SelectiveAbstentionPolicy:
        """``scores`` are acceptance scores (1 - risk, or confidence) on validation runs."""
        threshold, _, _ = select_threshold(scores, successes, target_risk)
        return cls(threshold, signal=signal, channel=channel, target_risk=target_risk)

    def score(self, evidence: RecoveryEvidence) -> float | None:
        last = evidence.last
        if self.signal == "risk":
            return None if last.risk is None else 1.0 - last.risk
        conf = last.confidence
        if conf is None or conf.channel.value != self.channel:
            return None
        return conf.value

    def _decide(self, evidence: RecoveryEvidence) -> RecoveryDecision:
        score = self.score(evidence)
        if score is None:
            return RecoveryDecision(action=RecoveryAction.ACCEPT, reason="unscored")
        if self.threshold is not None and score >= self.threshold:
            return RecoveryDecision(action=RecoveryAction.ACCEPT, reason=f"score {score:.3f}")
        return RecoveryDecision(
            action=self.withhold_action, reason=f"score {score:.3f} below threshold"
        )


class SimulatedEscalationPolicy(SelectiveAbstentionPolicy):
    """Same rule, but routes withheld attempts to a simulated escalation queue."""

    policy_id = "simulated_escalation"
    kind = RecoveryPolicyKind.SIMULATED_ESCALATION
    withhold_action = RecoveryAction.ESCALATE


WITHHELD = frozenset({RecoveryAction.ABSTAIN, RecoveryAction.ESCALATE})


class SelectiveReport(DomainModel):
    n_attempts: int
    excluded_non_attempts: int
    answered: int
    abstained: int
    escalated: int
    unscored: int
    coverage: float | None
    selective_risk: float | None
    no_abstention_risk: float | None
    escalation_cost_usd: Decimal | None


def selective_report(
    episodes: Iterable[RecoveryEpisode], *, escalation_unit_cost_usd: Decimal | None = None
) -> SelectiveReport:
    answered_fail = answered = abstained = escalated = unscored = 0
    all_fail = n = excluded = 0
    for episode in episodes:
        outcome = episode.final_outcome.outcome
        if outcome not in (OutcomeClass.AGENT_SUCCESS, OutcomeClass.AGENT_FAILURE):
            excluded += 1
            continue
        failed = outcome is OutcomeClass.AGENT_FAILURE
        n += 1
        all_fail += failed
        action = episode.final_action
        if action is RecoveryAction.ABSTAIN:
            abstained += 1
        elif action is RecoveryAction.ESCALATE:
            escalated += 1
        else:
            answered += 1
            answered_fail += failed
            unscored += episode.attempts[-1].decision.reason == "unscored"
    return SelectiveReport(
        n_attempts=n,
        excluded_non_attempts=excluded,
        answered=answered,
        abstained=abstained,
        escalated=escalated,
        unscored=unscored,
        coverage=answered / n if n else None,
        selective_risk=answered_fail / answered if answered else None,
        no_abstention_risk=all_fail / n if n else None,
        escalation_cost_usd=(
            escalation_unit_cost_usd * escalated if escalation_unit_cost_usd is not None else None
        ),
    )
