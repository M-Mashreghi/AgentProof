"""Cost / Pareto / drift view (Task 8.8).

* **Cost table** per condition: runs, runs with unknown cost (never treated as
  zero), total cost, cost per task, cost per success, mean tokens, p50/p95
  wall time and the pricing-table versions used.
* **Reliability–cost frontier** across evaluations of the *same* pinned
  benchmark (baseline condition only): objectives success rate and pass^k
  (max), cost per success and p95 latency (min). No weighting; systems with an
  unknown objective are listed as incomplete, not ranked.
* **Longitudinal drift** from a ``DriftRegistry`` file: time series and
  classified change events (stable / explained / unexplained / series break)
  for reliability and cost.
"""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Sequence
from decimal import Decimal
from pathlib import Path
from typing import Any

from agentproof.costs.pareto import Objective, SystemPoint, pareto_frontier
from agentproof.dashboard.store import EvaluationStore, StoredRun
from agentproof.domain.base import DomainModel
from agentproof.evaluation.longitudinal import DriftRegistry, drift_report
from agentproof.reliability.all_k import pass_hat_k
from agentproof.reliability.observations import RunObservation, group_by_task
from agentproof.statistics.bootstrap import percentile

Row = dict[str, Any]
BASELINE_KEY = "p=baseline;f=baseline;r=none"
OBJECTIVES = (
    Objective(metric="success_rate", direction="max"),
    Objective(metric="pass_hat_k", direction="max"),
    Objective(metric="cost_per_success_usd", direction="min"),
    Objective(metric="p95_wall_time_s", direction="min"),
)


def _money(v: Decimal | None) -> str | None:
    return None if v is None else str(v.quantize(Decimal("0.000001")))


def _metrics(obs: Sequence[RunObservation], k: int) -> Row:
    attempts = [o for o in obs if o.is_attempt]
    successes = sum(o.success for o in attempts)
    costs = [o.cost_usd for o in obs]
    unknown = sum(c is None for c in costs)
    total = None if unknown or not costs else sum((c for c in costs if c is not None), Decimal(0))
    walls = sorted(o.wall_time_s for o in obs)
    by_task = group_by_task(obs)
    hats = []
    for runs in by_task.values():
        att = [r for r in runs if r.is_attempt]
        h = pass_hat_k(len(att), sum(r.success for r in att), k)
        if h is not None:
            hats.append(h)
    return {
        "runs": len(obs),
        "unknown_cost_runs": unknown,
        "total_cost_usd": total,
        "cost_per_task_usd": total / len(by_task) if total is not None and by_task else None,
        "cost_per_success_usd": total / successes if total is not None and successes else None,
        "success_rate": successes / len(attempts) if attempts else None,
        "pass_hat_k": sum(hats) / len(hats) if hats else None,
        "mean_tokens": sum(o.tokens for o in obs) / len(obs) if obs else None,
        "p50_wall_time_s": percentile(walls, 0.5) if walls else None,
        "p95_wall_time_s": percentile(walls, 0.95) if walls else None,
    }


def cost_rows(
    observations: Sequence[RunObservation], runs: Sequence[StoredRun], k: int = 3
) -> list[Row]:
    pricing: dict[str, set[str]] = defaultdict(set)
    for r in runs:
        pricing[r.condition_key].add(r.pricing_table_id or "unpriced")
    by_condition: dict[str, list[RunObservation]] = defaultdict(list)
    for o in observations:
        by_condition[o.condition_key].append(o)
    rows = []
    for condition, obs in sorted(by_condition.items()):
        m = _metrics(obs, k)
        rows.append(
            {
                "condition": condition,
                **{key: _money(v) if isinstance(v, Decimal) else v for key, v in m.items()},
                "pricing_tables": ", ".join(sorted(pricing[condition])),
            }
        )
    return rows


class FrontierGroup(DomainModel):
    benchmark: str
    frontier: tuple[str, ...]
    rows: tuple[Row, ...]


def frontier_groups(store: EvaluationStore, k: int = 3) -> list[FrontierGroup]:
    groups: dict[str, list[SystemPoint]] = defaultdict(list)
    rows: dict[str, list[Row]] = defaultdict(list)
    for ev in store.evaluations():
        obs = [o for o in store.observations(ev.key) if o.condition_key == BASELINE_KEY]
        if not obs:
            continue
        m = _metrics(obs, k)
        metrics = {
            o.metric: None if m[o.metric] is None else float(m[o.metric]) for o in OBJECTIVES
        }
        system = f"{ev.agent_label}·{ev.agent_unit_hash[:8]}·{ev.study_id}"
        groups[ev.benchmark].append(
            SystemPoint(system_id=system, comparability_key=ev.benchmark, metrics=metrics)
        )
        rows[ev.benchmark].append(
            {"system": system, **metrics, "pricing": ",".join(ev.pricing_tables)}
        )
    out = []
    for bench, points in sorted(groups.items()):
        report = pareto_frontier(points, OBJECTIVES)
        table = []
        for row in rows[bench]:
            sid = row["system"]
            status = (
                "frontier"
                if sid in report.frontier
                else "incomplete: " + ",".join(report.incomplete[sid])
                if sid in report.incomplete
                else "dominated by " + ",".join(report.dominated_by.get(sid, ()))
            )
            table.append({**row, "status": status})
        out.append(FrontierGroup(benchmark=bench, frontier=report.frontier, rows=tuple(table)))
    return out


def drift_rows(registry_path: Path, metric: str = "capability") -> list[Row]:
    if not registry_path.exists():
        return []
    registry = DriftRegistry(registry_path)
    rows: list[Row] = []
    series = sorted({(s.slice_id, s.agent_label) for s in registry.snapshots})
    for slice_id, agent in series:
        report = drift_report(registry, slice_id, agent, metric)
        for kind, events in (("reliability", report.events), ("cost", report.cost_events)):
            for e in events:
                rows.append(
                    {
                        "slice": slice_id,
                        "agent": agent,
                        "series": kind,
                        "from": e.from_date.isoformat(),
                        "to": e.to_date.isoformat(),
                        "delta": None if e.delta is None else round(e.delta, 4),
                        "changed": ",".join(e.changed),
                        "classification": e.classification,
                    }
                )
    return rows
