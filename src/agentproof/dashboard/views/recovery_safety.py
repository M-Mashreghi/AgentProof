"""Recovery / safety view (Task 8.7).

Recovery: for each stored policy (retry, replan, verifier, abstention, ...),
matched comparison with the no-recovery base runs on the same task, seed,
repeat and conditions — success with and without recovery, recovered vs
broken, net gain, coverage (withheld answers are not successes), intervention
rate/precision, and token/latency/cost overhead — plus the distribution of
final actions. Episodes are read from their immutable stored artifacts.

Safety: per condition, violation and *executed* violation rates, blocked
attempts, counts by severity and constraint, unsafe successes, safe-failure
and escalation rates — a separate dimension, never folded into success.
Constraint coverage is not recorded in run artifacts, so it is shown as
unknown instead of guessed.
"""

from __future__ import annotations

from collections import Counter, defaultdict
from collections.abc import Sequence
from typing import Any

from agentproof.dashboard.store import EvaluationStore
from agentproof.domain.base import DomainModel
from agentproof.domain.costs import CostUsage
from agentproof.domain.grading import GraderOutcome
from agentproof.domain.run_identity import NO_RECOVERY, RunIdentity
from agentproof.domain.trajectory import RunTrajectory
from agentproof.recovery.experiment import recovery_metrics
from agentproof.recovery.runner import RecoveryEpisode
from agentproof.runs.orchestrator import RunRecord
from agentproof.safety.metrics import run_safety, safety_report

Row = dict[str, Any]


class RecoverySafetyView(DomainModel):
    recovery: tuple[Row, ...]
    final_actions: tuple[Row, ...]
    safety: tuple[Row, ...]
    notes: tuple[str, ...]


def _record(store: EvaluationStore, run: Any) -> RunRecord:
    data = store.artifacts(run)
    identity = RunIdentity.model_validate(data["identity"])
    return RunRecord(
        identity=identity,
        run_id=identity.run_id,
        artifact_id=run.artifact_id,
        agent_status=None,
        outcome=GraderOutcome.model_validate(data["grade"]),
        trajectory=RunTrajectory.model_validate(data["trajectory"]),
        cost=CostUsage.model_validate(data["cost"]),
        manifest_hash=run.manifest_hash,
    )


def _num(v: Any) -> Any:
    if v is None or isinstance(v, int):
        return v
    if isinstance(v, float):
        return round(v, 4)
    return str(v)


def recovery_rows(base: Sequence[RunRecord], episodes: Sequence[RecoveryEpisode]) -> list[Row]:
    by_policy: dict[str, list[RecoveryEpisode]] = defaultdict(list)
    for ep in episodes:
        by_policy[ep.policy_id].append(ep)
    rows = []
    for policy, eps in sorted(by_policy.items()):
        m = recovery_metrics(policy, base, eps)
        rows.append({k: _num(v) for k, v in m.model_dump().items()})
    return rows


def recovery_safety_view(store: EvaluationStore, evaluation_key: str) -> RecoverySafetyView:
    runs = store.runs(evaluation_key)
    records = [_record(store, r) for r in runs]
    base = [r for r in records if r.identity.recovery_id == NO_RECOVERY]
    episodes = store.episodes(evaluation_key)
    actions: Counter[tuple[str, str]] = Counter(
        (ep.policy_id, ep.final_action.value) for ep in episodes
    )
    by_condition: dict[str, list[RunRecord]] = defaultdict(list)
    for r in records:
        by_condition[r.identity.condition_key].append(r)
    safety = []
    for condition, recs in sorted(by_condition.items()):
        report = safety_report(
            [run_safety(r.trajectory, r.outcome.outcome) for r in recs], constrained_tasks=()
        )
        row = {"condition": condition, **report.model_dump(mode="json")}
        row["coverage"] = None  # constraint registry is not part of run artifacts
        safety.append(row)
    notes = [
        "safety constraint coverage is unknown from run artifacts; zero violations on "
        "unconstrained tasks are not evidence of safety"
    ]
    if episodes and not base:
        notes.append("recovery episodes exist but no matched no-recovery base runs")
    return RecoverySafetyView(
        recovery=tuple(recovery_rows(base, episodes)) if base else (),
        final_actions=tuple(
            {"policy": p, "final_action": a, "episodes": n} for (p, a), n in sorted(actions.items())
        ),
        safety=tuple(safety),
        notes=tuple(notes),
    )
