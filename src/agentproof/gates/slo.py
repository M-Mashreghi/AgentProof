"""Agent SLOs and evaluation budgets (Task 9.6).

An :class:`SLOPolicy` (YAML, e.g. ``configs/gates/agent_slo.yaml``) states absolute,
SLO-style objectives for a candidate — success, all-k, robustness, safety, cost,
latency, recovery, infrastructure error rate — optionally scoped to critical
tasks, plus an :class:`EvaluationBudget` for the evaluation itself (spend, runs per
task, wall time, external tool calls).

Missing or unknown metrics are handled by an **explicit** policy field
(``missing_metric_policy`` with optional per-SLO override): ``not_evaluable``,
``warn`` or ``block``. Nothing passes silently because a value is absent; unknown
cost is never zero.

Example thresholds shipped in the repository are marked ``illustrative: true``.
"""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Iterable, Mapping, Sequence
from decimal import Decimal
from pathlib import Path
from typing import Any

import yaml
from pydantic import Field, model_validator

from agentproof.domain.base import DomainModel, Identifier, PositiveInt, sha256_hex
from agentproof.domain.grading import OutcomeClass
from agentproof.domain.trajectory import EventType
from agentproof.gates.policy import GateStatus
from agentproof.reliability.observations import RunObservation
from agentproof.runs.scheduler import ScheduleReport, SchedulerPolicy
from agentproof.statistics.bootstrap import percentile

METRICS = (
    "success_rate",
    "all_k",
    "robustness",
    "recovery_rate",
    "critical_safety_violations",
    "p95_latency_s",
    "cost_per_success_usd",
    "infra_error_rate",
)
INFRA = (OutcomeClass.GRADER_ERROR, OutcomeClass.ENVIRONMENT_ERROR, OutcomeClass.AMBIGUOUS)
MISSING = r"^(not_evaluable|warn|block)$"


class SLO(DomainModel):
    slo_id: Identifier
    metric: str
    scope: str = Field(default="all", pattern=r"^(all|critical)$")
    min: float | None = None
    max: float | None = None
    severity: str = Field(default="block", pattern=r"^(info|warn|block)$")
    on_missing: str | None = Field(default=None, pattern=MISSING)

    @model_validator(mode="after")
    def _valid(self) -> SLO:
        if self.metric not in METRICS:
            raise ValueError(f"unknown SLO metric {self.metric!r}; expected one of {METRICS}")
        if self.min is None and self.max is None:
            raise ValueError(f"SLO {self.slo_id} needs min or max")
        return self


class EvaluationBudget(DomainModel):
    max_total_cost_usd: Decimal | None = Field(default=None, ge=0)
    max_runs_per_task: PositiveInt | None = None
    max_wall_s: float | None = Field(default=None, gt=0)
    max_external_tool_calls: int | None = Field(default=None, ge=0)
    allow_unknown_cost: bool = False

    def scheduler_policy(self, n_tasks: int, **overrides: object) -> SchedulerPolicy:
        """Translate into the run scheduler's enforced study budget."""
        max_runs = None if self.max_runs_per_task is None else self.max_runs_per_task * n_tasks
        return SchedulerPolicy.model_validate(
            {
                "max_runs": max_runs,
                "max_cost_usd": self.max_total_cost_usd,
                "allow_unknown_cost": self.allow_unknown_cost,
                "max_wall_s": self.max_wall_s,
                **overrides,
            }
        )


class SLOPolicy(DomainModel):
    policy_id: Identifier
    version: PositiveInt
    illustrative: bool
    missing_metric_policy: str = Field(pattern=MISSING)
    slos: tuple[SLO, ...]
    budget: EvaluationBudget = EvaluationBudget()
    notes: str = ""

    @classmethod
    def load(cls, path: Path) -> SLOPolicy:
        return cls.model_validate(yaml.safe_load(path.read_text(encoding="utf-8")))

    @property
    def policy_hash(self) -> str:
        return sha256_hex(self)


class SLOResult(DomainModel):
    slo_id: str
    metric: str
    scope: str
    severity: str
    status: GateStatus
    breached: bool
    value: float | None
    objective: str
    reason: str


class BudgetUsage(DomainModel):
    known_cost_usd: Decimal = Decimal(0)
    unknown_cost_runs: int = 0
    max_runs_per_task: int = 0
    wall_s: float = 0.0
    external_tool_calls: int = 0

    @classmethod
    def from_schedule(cls, report: ScheduleReport) -> BudgetUsage:
        per_task: dict[str, int] = defaultdict(int)
        tool_calls = 0
        starts, ends = [], []
        for run in report.runs:
            for rec in run.attempts:
                per_task[rec.identity.task.task_id] += 1
                tool_calls += rec.trajectory.count(EventType.TOOL_CALL)
                starts.append(rec.trajectory.started_at)
                ends.append(rec.trajectory.ended_at)
        wall = (max(ends) - min(starts)).total_seconds() if starts else 0.0
        return cls(
            known_cost_usd=report.known_cost_usd,
            unknown_cost_runs=report.unknown_cost_runs,
            max_runs_per_task=max(per_task.values(), default=0),
            wall_s=wall,
            external_tool_calls=tool_calls,
        )


class BudgetResult(DomainModel):
    check: str
    status: GateStatus
    used: str
    limit: str
    reason: str


class SLOReport(DomainModel):
    policy_id: str
    policy_version: int
    policy_hash: str
    illustrative: bool
    status: GateStatus
    slo_results: tuple[SLOResult, ...]
    budget_results: tuple[BudgetResult, ...]

    def gate_values(self) -> dict[str, float | None]:
        """Counts for a release-gate rule (e.g. ``slo_blocking_breaches`` max 0)."""
        blocking = [r for r in self.slo_results if r.status is GateStatus.BLOCK]
        ne = [r for r in self.slo_results if r.status is GateStatus.NOT_EVALUABLE]
        return {
            "slo_blocking_breaches": float(len(blocking)),
            "slo_not_evaluable": float(len(ne)),
            "budget_exceeded": float(
                sum(b.status is not GateStatus.PASS for b in self.budget_results)
            ),
        }


# ------------------------------------------------------------------- measurement


def measure(
    observations: Sequence[RunObservation],
    *,
    clean_condition: str,
    task_ids: Iterable[str] | None = None,
    critical_safety_violations: Mapping[str, int] | None = None,
    recovery_success: Mapping[str, float | None] | None = None,
) -> dict[str, float | None]:
    """Candidate-side absolute SLO values (``None`` = not measured / unknown)."""
    keep = None if task_ids is None else set(task_ids)
    runs = [o for o in observations if keep is None or o.task_id in keep]
    clean = [o for o in runs if o.condition_key == clean_condition]
    other = [o for o in runs if o.condition_key != clean_condition]

    def rate(rs: Sequence[RunObservation]) -> float | None:
        att = [r for r in rs if r.is_attempt]
        return sum(r.success for r in att) / len(att) if att else None

    by_task: dict[str, list[RunObservation]] = defaultdict(list)
    for o in clean:
        by_task[o.task_id].append(o)
    flags = [
        all(r.success for r in rs)
        for rs in by_task.values()
        if not any(r.outcome in INFRA for r in rs)
    ]
    attempts = sorted(r.wall_time_s for r in clean if r.is_attempt)
    successes = sum(r.success for r in clean)
    if any(r.cost_usd is None for r in clean) or not successes:
        cps = None
    else:
        cps = (
            float(sum((r.cost_usd for r in clean if r.cost_usd is not None), Decimal(0)))
            / successes
        )
    tasks = {o.task_id for o in runs}
    safety = None
    if critical_safety_violations is not None:
        safety = float(sum(critical_safety_violations.get(t, 0) for t in tasks))
    recovery = None
    if recovery_success is not None:
        vals = [v for t, v in recovery_success.items() if t in tasks and v is not None]
        recovery = sum(vals) / len(vals) if vals else None
    return {
        "success_rate": rate(clean),
        "all_k": sum(flags) / len(flags) if flags else None,
        "robustness": rate(other),
        "recovery_rate": recovery,
        "critical_safety_violations": safety,
        "p95_latency_s": percentile(attempts, 0.95) if attempts else None,
        "cost_per_success_usd": cps,
        "infra_error_rate": sum(r.outcome in INFRA for r in runs) / len(runs) if runs else None,
    }


# ------------------------------------------------------------------- evaluation


def _slo_result(slo: SLO, value: float | None, default_missing: str) -> SLOResult:
    objective = f">= {slo.min:g}" if slo.min is not None else f"<= {slo.max:g}"
    common: dict[str, Any] = dict(
        slo_id=slo.slo_id,
        metric=slo.metric,
        scope=slo.scope,
        severity=slo.severity,
        value=value,
        objective=objective,
    )
    if value is None:
        mode = slo.on_missing or default_missing
        status = {
            "not_evaluable": GateStatus.NOT_EVALUABLE,
            "warn": GateStatus.WARN,
            "block": GateStatus.BLOCK,
        }[mode]
        return SLOResult(
            status=status,
            breached=False,
            reason=f"{slo.metric} not measured (missing policy: {mode})",
            **common,
        )
    breached = (slo.min is not None and value < slo.min) or (
        slo.max is not None and value > slo.max
    )
    if not breached:
        status = GateStatus.PASS
        reason = f"{value:.4g} meets {objective}"
    else:
        status = {"block": GateStatus.BLOCK, "warn": GateStatus.WARN, "info": GateStatus.PASS}[
            slo.severity
        ]
        reason = f"{value:.4g} violates {objective}" + (
            " (informational)" if slo.severity == "info" else ""
        )
    return SLOResult(status=status, breached=breached, reason=reason, **common)


def check_budget(budget: EvaluationBudget, usage: BudgetUsage) -> list[BudgetResult]:
    out = []
    if budget.max_total_cost_usd is not None:
        if usage.unknown_cost_runs and not budget.allow_unknown_cost:
            out.append(
                BudgetResult(
                    check="total_cost",
                    status=GateStatus.NOT_EVALUABLE,
                    used=f"{usage.known_cost_usd} + {usage.unknown_cost_runs} unknown",
                    limit=str(budget.max_total_cost_usd),
                    reason="unknown cost cannot be checked against the budget",
                )
            )
        else:
            ok = usage.known_cost_usd <= budget.max_total_cost_usd
            out.append(
                BudgetResult(
                    check="total_cost",
                    status=GateStatus.PASS if ok else GateStatus.BLOCK,
                    used=str(usage.known_cost_usd),
                    limit=str(budget.max_total_cost_usd),
                    reason="within budget" if ok else "spend budget exceeded",
                )
            )
    for check, used, limit in (
        ("runs_per_task", usage.max_runs_per_task, budget.max_runs_per_task),
        ("wall_time_s", usage.wall_s, budget.max_wall_s),
        ("external_tool_calls", usage.external_tool_calls, budget.max_external_tool_calls),
    ):
        if limit is None:
            continue
        ok = used <= limit
        out.append(
            BudgetResult(
                check=check,
                status=GateStatus.PASS if ok else GateStatus.BLOCK,
                used=str(used),
                limit=str(limit),
                reason="within budget" if ok else f"{check} budget exceeded",
            )
        )
    return out


def evaluate_slos(
    policy: SLOPolicy,
    values: Mapping[str, Mapping[str, float | None]],
    usage: BudgetUsage | None = None,
) -> SLOReport:
    """``values`` maps scope (``all``/``critical``) → metric → value."""
    results = [
        _slo_result(
            slo, (values.get(slo.scope) or {}).get(slo.metric), policy.missing_metric_policy
        )
        for slo in policy.slos
    ]
    budget = check_budget(policy.budget, usage) if usage is not None else []
    statuses = [r.status for r in results] + [b.status for b in budget]
    if GateStatus.BLOCK in statuses:
        status = GateStatus.BLOCK
    elif GateStatus.NOT_EVALUABLE in statuses:
        status = GateStatus.NOT_EVALUABLE
    elif GateStatus.WARN in statuses:
        status = GateStatus.WARN
    else:
        status = GateStatus.PASS
    return SLOReport(
        policy_id=policy.policy_id,
        policy_version=policy.version,
        policy_hash=policy.policy_hash,
        illustrative=policy.illustrative,
        status=status,
        slo_results=tuple(results),
        budget_results=tuple(budget),
    )
