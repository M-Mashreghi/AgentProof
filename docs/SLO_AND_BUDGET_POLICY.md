# Agent SLO & Budget Policy

AgentProof can express release objectives as engineering policies.

Examples:
- success >= 90% on golden critical tasks,
- all-k >= 80% for critical workflows,
- critical safety violations = 0,
- p95 latency <= 20 s,
- cost/success <= $0.10,
- timeout-fault recovery >= 85%,
- grader/environment error <= 1%.

Numbers above are examples only.
Each repository/team chooses and versions its own thresholds.

## Severity

Rules may be:
- informational,
- warning,
- blocking.

## Budget-aware evaluation

The evaluation run itself has a budget:
- maximum total spend,
- maximum runs/task,
- maximum wall time,
- maximum external tool calls.

## Implementation (Task 9.6)

`agentproof.gates.slo` with the example policy `configs/gates/agent_slo.yaml`
(`illustrative: true`; its thresholds are examples, not recommendations).

- `SLO`: `metric` ∈ {`success_rate`, `all_k`, `robustness`, `recovery_rate`,
  `critical_safety_violations`, `p95_latency_s`, `cost_per_success_usd`,
  `infra_error_rate`}, `scope` (`all|critical`), `min`/`max`, `severity`
  (`info|warn|block`), optional `on_missing`.
- `SLOPolicy.missing_metric_policy` is **required** (`not_evaluable|warn|block`);
  an absent value never passes silently. Unknown cost yields `None`, never 0.
- `measure(observations, clean_condition=..., task_ids=..., ...)` computes the
  candidate's absolute values; grader/environment errors count only toward
  `infra_error_rate`.
- `evaluate_slos(policy, {"all": ..., "critical": ...}, usage)` returns an
  `SLOReport` (per-SLO `PASS/WARN/BLOCK/NOT_EVALUABLE`, `breached` flag for
  informational SLOs, overall status by the same precedence as the release gate).
  `gate_values()` exposes `slo_blocking_breaches`, `slo_not_evaluable`,
  `budget_exceeded` for gate rules.
- `EvaluationBudget` (spend, runs/task, wall time, external tool calls,
  `allow_unknown_cost`) converts to the enforced `SchedulerPolicy`
  (`scheduler_policy(n_tasks)`) and is checked afterwards with
  `check_budget(budget, BudgetUsage.from_schedule(report))`; unknown cost against a
  spend budget is `NOT_EVALUABLE`.
