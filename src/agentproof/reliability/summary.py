"""Benchmark reliability summary (Task 3.11).

Aggregates per-task profiles metric by metric. For each metric:

* the per-task values are kept (``per_task``) so later uncertainty estimation
  (task-level bootstrap) can resample them;
* the aggregate is a weighted mean over tasks where the metric is defined, with
  the weighting stated explicitly (``uniform`` or a named ``task_weights``
  mapping) — tasks with undefined values are excluded and reported through
  ``coverage`` instead of being treated as 0;
* every metric names its reliability dimension. There is no cross-dimension
  aggregate here.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping, Sequence

from agentproof.domain.base import DomainModel
from agentproof.reliability.profile import TaskReliabilityProfile

Extractor = Callable[[TaskReliabilityProfile], float | None]


def _metric_table(ks: Sequence[int]) -> dict[str, tuple[str, Extractor]]:
    table: dict[str, tuple[str, Extractor]] = {
        "success_rate": ("capability", lambda p: p.capability.success_rate),
        "completion_rate": ("capability", lambda p: p.capability.completion_rate),
        "mean_completion_time_s": ("capability", lambda p: p.capability.mean_completion_time_s),
        "outcome_agreement": ("consistency", lambda p: p.outcome_consistency.outcome_agreement),
        "output_agreement": ("consistency", lambda p: p.outcome_consistency.output_agreement),
        "tokens_cv": ("consistency", lambda p: p.resource_consistency.resources["tokens"].cv),
        "wall_time_cv": (
            "consistency",
            lambda p: p.resource_consistency.resources["wall_time_s"].cv,
        ),
        "action_distribution_similarity": (
            "consistency",
            lambda p: p.trajectory_similarity.action_distribution_similarity,
        ),
        "edit_similarity": ("consistency", lambda p: p.trajectory_similarity.edit_similarity),
        "loop_rate": ("consistency", lambda p: p.diagnostic_flag_rates["loop"]),
        "mean_tokens": ("economics", lambda p: p.resource_consistency.resources["tokens"].mean),
        "mean_cost_usd": (
            "economics",
            lambda p: p.resource_consistency.resources["cost_usd"].mean,
        ),
    }
    for k in ks:
        table[f"pass_at_{k}"] = ("capability", _pass_at(k))
        table[f"pass_hat_{k}"] = ("consistency", _pass_hat(k))
    return table


def _pass_at(k: int) -> Extractor:
    def extract(p: TaskReliabilityProfile) -> float | None:
        return p.capability.pass_at_k.get(k)

    return extract


def _pass_hat(k: int) -> Extractor:
    def extract(p: TaskReliabilityProfile) -> float | None:
        return p.all_k.pass_hat_k.get(k)

    return extract


class MetricAggregate(DomainModel):
    metric: str
    dimension: str
    value: float | None
    weighting: str
    n_tasks: int
    n_defined: int
    coverage: float | None
    per_task: dict[str, float | None]


class BenchmarkReliabilitySummary(DomainModel):
    condition_key: str
    n_tasks: int
    n_runs: int
    weighting: str
    metrics: dict[str, MetricAggregate]

    def by_dimension(self) -> dict[str, list[MetricAggregate]]:
        out: dict[str, list[MetricAggregate]] = {}
        for agg in self.metrics.values():
            out.setdefault(agg.dimension, []).append(agg)
        return out


def summarize(
    profiles: Sequence[TaskReliabilityProfile],
    *,
    ks: Sequence[int] = (1, 3, 5),
    task_weights: Mapping[str, float] | None = None,
    weighting_name: str | None = None,
) -> BenchmarkReliabilitySummary:
    if not profiles:
        raise ValueError("no task profiles to summarize")
    conditions = {p.condition_key for p in profiles}
    if len(conditions) != 1:
        raise ValueError("summaries cover exactly one condition")
    if task_weights is not None:
        missing = sorted({p.task_id for p in profiles} - set(task_weights))
        if missing or any(w < 0 for w in task_weights.values()):
            raise ValueError(f"task_weights must be non-negative and cover all tasks: {missing}")
        if not weighting_name:
            raise ValueError("custom weights need a weighting_name for the report")
    weighting = weighting_name if task_weights is not None else "uniform"
    metrics = {}
    for name, (dimension, extract) in _metric_table(ks).items():
        per_task = {p.task_id: extract(p) for p in profiles}
        defined = {t: v for t, v in per_task.items() if v is not None}
        weights = {t: (task_weights[t] if task_weights else 1.0) for t in defined}
        total = sum(weights.values())
        value = sum(v * weights[t] for t, v in defined.items()) / total if total else None
        metrics[name] = MetricAggregate(
            metric=name,
            dimension=dimension,
            value=value,
            weighting=weighting or "uniform",
            n_tasks=len(per_task),
            n_defined=len(defined),
            coverage=len(defined) / len(per_task),
            per_task=per_task,
        )
    return BenchmarkReliabilitySummary(
        condition_key=conditions.pop(),
        n_tasks=len(profiles),
        n_runs=sum(len(p.run_ids) for p in profiles),
        weighting=weighting or "uniform",
        metrics=metrics,
    )
