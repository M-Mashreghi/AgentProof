"""Run one recovery episode: attempts + policy decisions + accounting (Task 5.9).

``RecoveryRunner.run`` executes the first attempt exactly like the base
condition (same task, seed, perturbation and faults), then repeatedly asks the
policy what to do using gold-free evidence. Each retry/replan is a **fresh**
attempt: a new agent from the factory and a new seed derived from the base seed
and attempt number. Injected faults are treated as transient by default
(``faults_on_retry=False``): they apply to the first attempt only, and every
attempt artifact records whether faults were injected.

Every attempt is graded by the orchestrator as usual, but grades are never
passed to the policy. The episode's outcome is the grade of the attempt the
policy finally accepted. Accounting covers every attempt: total tokens, wall
time, tool calls, and cost (``None`` if any attempt's cost is unknown), plus the
overhead relative to the first attempt.
"""

from __future__ import annotations

from collections.abc import Callable
from decimal import Decimal

from agentproof.agents.base import AgentAdapter
from agentproof.domain.base import DomainModel, sha256_hex
from agentproof.domain.grading import GraderOutcome
from agentproof.domain.run_identity import derive_seed
from agentproof.recovery.base import (
    AttemptEvidence,
    RecoveryAction,
    RecoveryDecision,
    RecoveryEvidence,
    RecoveryPolicy,
    attempts_cost,
)
from agentproof.runs.orchestrator import (
    RecoveryAttempt,
    RunRecord,
    RunRequest,
    SingleRunOrchestrator,
)

RiskFn = Callable[[RunRecord], float | None]


class EpisodeAttempt(DomainModel):
    attempt_index: int
    run_id: str
    seed: int
    faults_injected: bool
    guidance: str | None
    decision: RecoveryDecision


class RecoveryEpisode(DomainModel):
    task_id: str
    base_seed: int
    repeat_index: int
    policy_id: str
    recovery_id: str
    attempts: tuple[EpisodeAttempt, ...]
    final_action: RecoveryAction
    final_attempt_index: int
    first_outcome: GraderOutcome
    final_outcome: GraderOutcome
    interventions: int
    total_tokens: int
    total_wall_time_s: float
    total_tool_calls: int
    total_cost_usd: Decimal | None
    token_overhead: int
    latency_overhead_s: float
    cost_overhead_usd: Decimal | None


EPISODE_ARTIFACT = "recovery_episode"


def episode_artifact_id(episode: RecoveryEpisode) -> str:
    return (
        "episode_"
        + sha256_hex(
            [episode.task_id, episode.base_seed, episode.repeat_index, episode.recovery_id]
        )[:24]
    )


class RecoveryRunner:
    def __init__(
        self,
        orchestrator: SingleRunOrchestrator,
        agent_factory: Callable[[], AgentAdapter],
        policy: RecoveryPolicy,
        *,
        faults_on_retry: bool = False,
        risk_fn: RiskFn | None = None,
        persist_episodes: bool = True,
    ) -> None:
        self.persist_episodes = persist_episodes
        self.orchestrator = orchestrator
        self.agent_factory = agent_factory
        self.policy = policy
        self.faults_on_retry = faults_on_retry
        self.risk_fn = risk_fn

    def _persist(self, episode: RecoveryEpisode, records: list[RunRecord]) -> None:
        """Store the episode (decisions included) as its own immutable artifact."""
        orch = self.orchestrator
        orch.registry.write_run(
            orch.study_id,
            episode_artifact_id(episode),
            {EPISODE_ARTIFACT: episode},
            code_commit=orch.code_commit,
            created_at=records[-1].trajectory.ended_at,
        )

    def run(self, base: RunRequest) -> tuple[RecoveryEpisode, tuple[RunRecord, ...]]:
        public = self.orchestrator.adapter.task_context(base.task_id)
        recovery_id = self.policy.recovery_id
        records: list[RunRecord] = []
        evidence_list: list[AttemptEvidence] = []
        attempts: list[EpisodeAttempt] = []
        guidance: str | None = None
        interventions = 0
        while True:
            index = len(records)
            seed = base.seed if index == 0 else derive_seed(base.seed, "recovery", index)
            inject = index == 0 or self.faults_on_retry
            request = base.model_copy(update={"seed": seed, "recovery_id": recovery_id})
            record = self.orchestrator.run(
                self.agent_factory(),
                request,
                RecoveryAttempt(
                    attempt_index=index,
                    policy_id=self.policy.policy_id,
                    guidance=guidance,
                    inject_faults=inject,
                ),
            )
            records.append(record)
            evidence_list.append(
                AttemptEvidence.from_trajectory(
                    index,
                    record.trajectory,
                    record.agent_status,
                    risk=self.risk_fn(record) if self.risk_fn else None,
                    cost_usd=record.cost.total_cost_usd,
                )
            )
            decision = self.policy.decide(
                RecoveryEvidence(
                    task=public, attempts=tuple(evidence_list), interventions_used=interventions
                )
            )
            attempts.append(
                EpisodeAttempt(
                    attempt_index=index,
                    run_id=record.run_id,
                    seed=seed,
                    faults_injected=inject and bool(base.faults),
                    guidance=guidance,
                    decision=decision,
                )
            )
            if decision.action in (RecoveryAction.RETRY, RecoveryAction.REPLAN):
                interventions += 1
                guidance = decision.guidance if decision.action is RecoveryAction.REPLAN else None
                continue
            break

        first, final = evidence_list[0], evidence_list[-1]
        total_cost = attempts_cost(evidence_list)
        episode = RecoveryEpisode(
            task_id=base.task_id,
            base_seed=base.seed,
            repeat_index=base.repeat_index,
            policy_id=self.policy.policy_id,
            recovery_id=recovery_id,
            attempts=tuple(attempts),
            final_action=attempts[-1].decision.action,
            final_attempt_index=final.attempt_index,
            first_outcome=records[0].outcome,
            final_outcome=records[-1].outcome,
            interventions=interventions,
            total_tokens=sum(a.tokens for a in evidence_list),
            total_wall_time_s=sum(a.wall_time_s for a in evidence_list),
            total_tool_calls=sum(a.tool_calls for a in evidence_list),
            total_cost_usd=total_cost,
            token_overhead=sum(a.tokens for a in evidence_list) - first.tokens,
            latency_overhead_s=sum(a.wall_time_s for a in evidence_list) - first.wall_time_s,
            cost_overhead_usd=(
                total_cost - first.cost_usd
                if total_cost is not None and first.cost_usd is not None
                else None
            ),
        )
        if self.persist_episodes:
            self._persist(episode, records)
        return (
            episode,
            tuple(records),
        )
