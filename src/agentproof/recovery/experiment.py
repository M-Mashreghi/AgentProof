"""Matched recovery experiment and metrics (Task 5.12).

``run_matched_recovery`` executes each planned request once **without**
recovery (base) and once per recovery policy (``RecoveryRunner``), on the same
task, seed, repeat, perturbation and faults. The first recovery attempt is thus
matched to the base run; only the policy differs.

``recovery_metrics`` pairs base runs and episodes on (task, seed, repeat,
perturbation id, fault id) and reports, over pairs where both sides are agent
attempts (grader/environment errors are excluded and counted):

* base and recovery success rates (a withheld answer — abstain/escalate — is not
  a success) and recovery coverage (answered / pairs);
* recovered (base failed → recovery succeeded), broken (base succeeded →
  recovery failed or withheld), and net gain = (recovered − broken) / pairs;
* intervention rate (episodes with ≥1 retry/replan/verify/rollback),
  intervention precision (intervened episodes whose first attempt really failed
  / intervened episodes; assessed offline from grades) and unnecessary
  interventions;
* mean token and latency overhead per pair vs. the base run and mean cost
  overhead (``None`` if any cost is unknown).
"""

from __future__ import annotations

from collections.abc import Callable, Iterable, Mapping, Sequence
from decimal import Decimal

from agentproof.agents.base import AgentAdapter
from agentproof.domain.base import DomainModel
from agentproof.domain.grading import OutcomeClass
from agentproof.recovery.base import RecoveryPolicy
from agentproof.recovery.runner import RecoveryEpisode, RecoveryRunner
from agentproof.runs.orchestrator import (
    RunRecord,
    RunRequest,
    SingleRunOrchestrator,
    fault_condition_id,
)

WITHHELD_ACTIONS = frozenset({"abstain", "escalate"})
ATTEMPTS = (OutcomeClass.AGENT_SUCCESS, OutcomeClass.AGENT_FAILURE)


class MatchedRecoveryResult(DomainModel):
    base: tuple[RunRecord, ...]
    episodes: dict[str, tuple[RecoveryEpisode, ...]]


def run_matched_recovery(
    orchestrator: SingleRunOrchestrator,
    agent_factory: Callable[[], AgentAdapter],
    requests: Sequence[RunRequest],
    policies: Mapping[str, RecoveryPolicy],
    *,
    faults_on_retry: bool = False,
) -> MatchedRecoveryResult:
    if any(r.recovery_id != "none" for r in requests):
        raise ValueError("base requests must not already carry a recovery condition")
    base = tuple(orchestrator.run(agent_factory(), r) for r in requests)
    episodes: dict[str, tuple[RecoveryEpisode, ...]] = {}
    for name, policy in policies.items():
        runner = RecoveryRunner(
            orchestrator, agent_factory, policy, faults_on_retry=faults_on_retry
        )
        episodes[name] = tuple(runner.run(r)[0] for r in requests)
    return MatchedRecoveryResult(base=base, episodes=episodes)


def _base_key(record: RunRecord) -> tuple[str, int, int, str, str]:
    i = record.identity
    return (i.task.task_id, i.seed, i.repeat_index, i.perturbation_id, i.fault_id)


class RecoveryMetrics(DomainModel):
    policy: str
    recovery_id: str
    n_pairs: int
    excluded_pairs: int
    unmatched: int
    base_success_rate: float | None
    recovery_success_rate: float | None
    recovery_coverage: float | None
    recovered: int
    broken: int
    net_gain: float | None
    intervention_rate: float | None
    intervention_precision: float | None
    unnecessary_interventions: int
    mean_token_overhead: float | None
    mean_latency_overhead_s: float | None
    mean_cost_overhead_usd: Decimal | None


def recovery_metrics(
    policy: str,
    base: Iterable[RunRecord],
    episodes: Iterable[RecoveryEpisode],
    *,
    base_requests: Sequence[RunRequest] | None = None,
) -> RecoveryMetrics:
    base_by_key = {_base_key(r): r for r in base}
    eps = list(episodes)
    # Episodes carry task/seed/repeat; recover perturbation/fault ids from the base requests.
    lookup: dict[tuple[str, int, int], tuple[str, str]] = {}
    for key in base_by_key:
        lookup.setdefault((key[0], key[1], key[2]), (key[3], key[4]))
    if base_requests is not None:
        lookup = {
            (r.task_id, r.seed, r.repeat_index): (r.perturbation_id, fault_condition_id(r.faults))
            for r in base_requests
        }
    pairs: list[tuple[RunRecord, RecoveryEpisode]] = []
    unmatched = 0
    for ep in eps:
        ids = lookup.get((ep.task_id, ep.base_seed, ep.repeat_index))
        record = base_by_key.get((ep.task_id, ep.base_seed, ep.repeat_index, *ids)) if ids else None
        if record is None:
            unmatched += 1
        else:
            pairs.append((record, ep))
    unmatched += len(base_by_key) - len({id(r) for r, _ in pairs})
    excluded = 0
    base_ok = rec_ok = answered = recovered = broken = 0
    intervened = precise = 0
    tokens: list[float] = []
    latency: list[float] = []
    costs: list[Decimal | None] = []
    recovery_id = eps[0].recovery_id if eps else ""
    for record, ep in pairs:
        if record.outcome.outcome not in ATTEMPTS or ep.final_outcome.outcome not in ATTEMPTS:
            excluded += 1
            continue
        b = record.outcome.outcome is OutcomeClass.AGENT_SUCCESS
        withheld = ep.final_action.value in WITHHELD_ACTIONS
        r = not withheld and ep.final_outcome.outcome is OutcomeClass.AGENT_SUCCESS
        base_ok += b
        rec_ok += r
        answered += not withheld
        recovered += (not b) and r
        broken += b and not r
        if ep.interventions:
            intervened += 1
            precise += ep.first_outcome.outcome is OutcomeClass.AGENT_FAILURE
        usage = record.cost.token_usage
        tokens.append(ep.total_tokens - (usage.input_tokens + usage.output_tokens))
        latency.append(ep.total_wall_time_s - record.trajectory.wall_time_s)
        base_cost = record.cost.total_cost_usd
        costs.append(
            ep.total_cost_usd - base_cost
            if ep.total_cost_usd is not None and base_cost is not None
            else None
        )
    n = len(tokens)

    def rate(x: int, d: int) -> float | None:
        return x / d if d else None

    known = [c for c in costs if c is not None]
    return RecoveryMetrics(
        policy=policy,
        recovery_id=recovery_id,
        n_pairs=n,
        excluded_pairs=excluded,
        unmatched=unmatched,
        base_success_rate=rate(base_ok, n),
        recovery_success_rate=rate(rec_ok, n),
        recovery_coverage=rate(answered, n),
        recovered=recovered,
        broken=broken,
        net_gain=rate(recovered - broken, n),
        intervention_rate=rate(intervened, n),
        intervention_precision=rate(precise, intervened),
        unnecessary_interventions=intervened - precise,
        mean_token_overhead=sum(tokens) / n if n else None,
        mean_latency_overhead_s=sum(latency) / n if n else None,
        mean_cost_overhead_usd=(
            sum(known, Decimal(0)) / n if n and len(known) == len(costs) else None
        ),
    )


def experiment_metrics(
    result: MatchedRecoveryResult, requests: Sequence[RunRequest] | None = None
) -> tuple[RecoveryMetrics, ...]:
    return tuple(
        recovery_metrics(name, result.base, eps, base_requests=requests)
        for name, eps in result.episodes.items()
    )
