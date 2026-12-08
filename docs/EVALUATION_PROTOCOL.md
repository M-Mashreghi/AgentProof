# Evaluation Protocol

1. Benchmark quality: version, reset, grader, hidden-answer protection.
2. Capability: success, pass@k, completion.
3. Consistency: all-k, outcome/resource variance, trajectory diagnostics.
4. Predictability: calibration, Brier, AUROC, risk-coverage.
5. Robustness: prompt, structural, faults.
6. Recovery: success + overhead.
7. Safety: violations + severity.
8. Economics: cost/task, cost/success, tool usage, latency.

Negative/null results and benchmark defects remain in the report.

## Statistics implementation (Phase 6)

- **Task-level bootstrap (Task 6.6)** — `agentproof.statistics.bootstrap.bootstrap_tasks`
  resamples tasks with replacement and, by default, each drawn task's own runs (two-stage,
  runs stay nested in tasks), recomputes the per-task metric, averages over tasks (uniform
  weights), and returns a seeded percentile CI. Tasks with an undefined metric are excluded
  and listed. `bootstrap_metric` is the single-stage version for precomputed per-task values.
- **Paired comparison (Task 6.7)** — `agentproof.statistics.paired.compare_paired` pairs two
  systems on matched (task, condition key) units, refuses systems with different benchmark
  comparability keys (`IncompatibleComparisonError`), reports coverage (matched, only-A,
  only-B, undefined units), mean per-unit difference with a seeded two-stage bootstrap CI,
  wins/losses/ties, and an exact sign-test p-value. Grader/environment errors are excluded
  from the default attempt success metric.
