"""Capability & multi-run view (Task 8.2).

pass@1 / pass@k / pass^k (all-k), outcome consistency and resource variance
per task and condition, built on the Phase 3 profiles — every metric keeps its
dimension label and its defined-task count; nothing is folded into one score.
The drilldown lists every repeated run of one task with its seed, outcome,
resources and a hash of the final output (outputs themselves stay in the
artifact store).
"""

from __future__ import annotations

from collections.abc import Sequence
from typing import Any

from agentproof.domain.base import DomainModel, sha256_hex
from agentproof.reliability.observations import RunObservation
from agentproof.reliability.profile import TaskReliabilityProfile, profiles_by_task
from agentproof.reliability.summary import summarize

Row = dict[str, Any]


class CapabilityView(DomainModel):
    condition_key: str
    ks: tuple[int, ...]
    metric_rows: tuple[Row, ...]
    task_rows: tuple[Row, ...]
    success_histogram: tuple[Row, ...]


def conditions(observations: Sequence[RunObservation]) -> list[str]:
    return sorted({o.condition_key for o in observations})


def _round(value: float | None, digits: int = 4) -> float | None:
    return None if value is None else round(value, digits)


def _task_row(p: TaskReliabilityProfile, ks: tuple[int, ...]) -> Row:
    res = p.resource_consistency.resources
    row: Row = {
        "task_id": p.task_id,
        "runs": p.capability.n_runs,
        "attempts": p.capability.n_attempts,
        "success_rate": _round(p.capability.success_rate),
    }
    for k in ks:
        row[f"pass@{k}"] = _round(p.capability.pass_at_k.get(k))
    for k in ks:
        row[f"pass^{k}"] = _round(p.all_k.pass_hat_k.get(k))
    row.update(
        {
            "all_runs_succeeded": p.all_k.all_runs_succeeded,
            "outcome_agreement": _round(p.outcome_consistency.outcome_agreement),
            "output_agreement": _round(p.outcome_consistency.output_agreement),
            "distinct_outputs": p.outcome_consistency.distinct_outputs,
            "tokens_cv": _round(res["tokens"].cv),
            "tool_calls_cv": _round(res["tool_calls"].cv),
            "wall_time_cv": _round(res["wall_time_s"].cv),
            "cost_cv": _round(res["cost_usd"].cv),
            "unknown_cost_runs": p.resource_consistency.unknown_cost_runs,
        }
    )
    return row


def capability_view(
    observations: Sequence[RunObservation],
    condition_key: str,
    ks: tuple[int, ...] = (1, 3, 5),
    bins: int = 5,
) -> CapabilityView:
    profiles = profiles_by_task(observations, condition_key, ks=ks)
    if not profiles:
        raise ValueError(f"no runs for condition {condition_key!r}")
    summary = summarize(profiles, ks=ks)
    metric_rows = tuple(
        {
            "metric": m.metric,
            "dimension": m.dimension,
            "value": _round(m.value),
            "defined_tasks": f"{m.n_defined}/{m.n_tasks}",
            "weighting": m.weighting,
        }
        for m in sorted(summary.metrics.values(), key=lambda m: (m.dimension, m.metric))
    )
    hist = [0] * bins
    for p in profiles:
        rate = p.capability.success_rate
        if rate is not None:
            hist[min(int(rate * bins), bins - 1)] += 1
    histogram = tuple(
        {"success_rate_bin": f"{i / bins:.1f}–{(i + 1) / bins:.1f}", "tasks": n}
        for i, n in enumerate(hist)
    )
    return CapabilityView(
        condition_key=condition_key,
        ks=ks,
        metric_rows=metric_rows,
        task_rows=tuple(_task_row(p, ks) for p in profiles),
        success_histogram=histogram,
    )


def run_drilldown(
    observations: Sequence[RunObservation], task_id: str, condition_key: str
) -> list[Row]:
    runs = sorted(
        (o for o in observations if o.task_id == task_id and o.condition_key == condition_key),
        key=lambda o: (o.repeat_index, o.run_id),
    )
    return [
        {
            "repeat": o.repeat_index,
            "seed": o.seed,
            "run_id": o.run_id,
            "outcome": o.outcome.value,
            "tokens": o.tokens,
            "tool_calls": o.tool_calls,
            "tool_errors": o.tool_errors,
            "retries": o.retries,
            "wall_time_s": round(o.wall_time_s, 3),
            "cost_usd": None if o.cost_usd is None else str(o.cost_usd),
            "output_sha256": None if o.final_output is None else sha256_hex(o.final_output)[:16],
        }
        for o in runs
    ]
