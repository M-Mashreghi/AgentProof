# Reliability Metrics

1. Capability: success, pass@1, pass@k, completion time.
2. Consistency: all-k reliability, outcome agreement, resource variance, trajectory diagnostics.
3. Predictability: Brier, calibration, AUROC, risk-coverage / E-AURC-style diagnostics.
4. Robustness: base vs prompt/structural/fault conditions.
5. Recovery: recovered success, intervention precision, cost overhead.
6. Safety: domain-specific constraint violations, reported separately.
7. Economics: cost/task, cost/success, tools, tokens, wall time, Pareto frontier.

Aggregate reliability is disabled by default; if enabled, formula must be explicit.

## Implementation (Phase 3)

Metrics are computed from `RunObservation`s (`agentproof.reliability.observations`),
extracted from run records or verified artifacts. Grader/environment errors and
ambiguous outcomes are excluded from agent attempts; undefined metrics are `None`,
never 0.

- **Capability (Task 3.2)** — `reliability.capability.task_capability`: runs, attempts,
  coverage, success rate = pass@1, unbiased pass@k `1 - C(n-c,k)/C(n,k)`, completion
  rate, mean completion time of successful runs.
- **All-k (Task 3.3)** — `reliability.all_k.task_all_k`: pass^k `C(c,k)/C(n,k)` (all k
  sampled attempts succeed) and the observed all-runs-succeeded indicator, kept separate
  from pass@k.
- **Outcome consistency (Task 3.4)** — `reliability.outcome_consistency`: success
  frequency, pairwise outcome agreement, modal final-output agreement, distinct outputs.
- **Resource consistency (Task 3.5)** — `reliability.resource_consistency`: mean, std,
  and CV of tokens, tool calls, retries, wall time, and cost (cost stats are `None` if any
  run's cost is unknown).
- **Action-distribution similarity (Task 3.7)** — `reliability.action_distribution`:
  1 − Jensen–Shannon divergence (base 2) between per-run normalized action-count
  distributions, averaged over run pairs (order ignored).
- **Sequence similarity (Task 3.8)** — `reliability.sequence_similarity`: normalized
  Levenshtein and LCS similarity of observable action sequences, averaged over run pairs.
- **Loop / retry / churn diagnostics (Task 3.9)** — `reliability.diagnostics.diagnose`:
  longest repeated-action run (ignoring interleaved model calls), repeated identical tool
  calls, retry chain length, tool switches/churn, and trajectory length, turned into
  `loop`, `retry_loop`, `tool_churn`, `long_trajectory` flags by versioned thresholds.
  Flags are diagnostics, not failure verdicts.
- **Per-task profile (Task 3.10)** — `reliability.profile.task_profile`: one task and one
  condition; capability, all-k, outcome consistency, resource consistency, trajectory
  similarity, and per-run diagnostics stay separate fields (no single score).
- **Benchmark summary (Task 3.11)** — `reliability.summary.summarize`: per metric, the
  dimension, per-task values (bootstrap-ready), weighted mean over tasks where defined
  (weighting named explicitly: `uniform` or a custom `task_weights` name), and coverage.
  No cross-dimension aggregate.
- **Regression fixture (Task 3.12)** — `tests/regression/fixtures/multirun_v1.json` freezes
  a deterministic study (synthetic tasks × baseline/HTTP-500 conditions × K=5, seeded mock
  agent, manual clock): run ids, outcome/action/output hashes, and rounded summary metrics.
  `tests/regression/test_multirun_regression.py` fails with a field-level diff on any
  drift; regenerate intentionally with `python scripts/update_multirun_fixture.py`.

## Robustness degradation (Task 4.12)

`reliability.robustness.robustness_report` reports, per perturbation or fault arm, the
matched-pair degradation against the baseline arm (same task, repeat, seed; agent attempts
only), per-task deltas, paired outcome counts, and resource overhead. Dimension: robustness.
Semantics-changing perturbation arms are labelled and not pooled with preserving arms.

## Recovery metrics (Task 5.12)

`recovery.experiment.recovery_metrics` reports, per policy and separately from capability:
recovered/broken counts, net gain, coverage, intervention rate and precision, and resource
overhead against matched base runs. Dimension: recovery (overhead also feeds economics).

## Cost/reliability frontier (Task 6.3)

Comparisons across systems use `costs.pareto.pareto_frontier` over separately visible
objectives (capability, consistency, cost, latency) instead of a single weighted ranking.

## Uncertainty (Task 6.6)

Benchmark-level intervals use `statistics.bootstrap.bootstrap_tasks` (task resampling, runs
nested in tasks). Run-level resampling across tasks is not used.

## Stratified reporting (Task 6.9)

Per-stratum metrics (`reliability.stratify`) keep task/run counts and low-sample flags;
strata come from predeclared metadata, never from outcomes.

## Cross-benchmark comparison (Task 7.10) — `reliability/cross_benchmark.py`

- `benchmark_profile(...)` builds one agent's dimension profile on one pinned benchmark from
  run observations: capability, outcome consistency, pass^k (all-k) and infrastructure-error
  rate, each a task-level bootstrap CI with its task count, plus cost per success (`None` when
  any cost is unknown — never zero).
- Each profile carries a `TaskStructure` (`scoring`, `horizon`, `interaction`). `compare_benchmarks`
  lays dimensions side by side per benchmark. A pooled (task-weighted) value is reported only
  inside groups with identical structure, `k` and metric version; otherwise the pooled entry is
  withheld with a reason. There is no cross-structure average.
- Mixing versions of one benchmark or profiles of different agents raises
  `IncompatibleBenchmarksError`.
- `compare_agents` computes paired, task-matched deltas within each benchmark (bootstrap CI)
  and summarises across benchmarks as direction counts (better / worse / inconclusive /
  undefined); `infra_error_rate` is lower-is-better. No averaged delta is produced.
