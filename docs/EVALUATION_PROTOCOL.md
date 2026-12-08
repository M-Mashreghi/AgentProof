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
- **Search registry (Task 6.8)** — `agentproof.statistics.search_registry.SearchRegistry`
  logs every evaluated agent/model/scaffold/prompt/threshold/perturbation/recovery-policy/
  hyperparameter candidate (config hash, split, metric, value) in order, records selections,
  flags `test_peeking` when a selection uses or follows test-split evaluations of that kind,
  and discloses per-kind search breadth with a Bonferroni per-comparison alpha.
  `holm_adjust` gives Holm–Bonferroni adjusted p-values; `registry_hash` fingerprints the log.
- **Stratification (Task 6.9)** — `agentproof.reliability.stratify`: a predeclared, hashed
  `StratumSpec` over agent-visible metadata/inputs or `instruction_words` (categorical labels
  or fixed numeric edges; result- or gold-like fields are refused). `stratify` reports per
  stratum the task and run counts, the uniform task-mean metric, a `low_sample` flag below
  `min_tasks`, and an `unknown` stratum for tasks missing the field.
- **Model-vs-scaffold comparison (Task 6.11)** — `agentproof.statistics.attribution`:
  `component_diff` lists changed agent-unit components (model, scaffold, system prompt,
  tools, memory, reasoning, recovery policy, confidence channel); `attribution_label` returns
  `identical`, `single:<component>`, or `confounded:<a>+<b>`. `compare_units` attaches the
  label, changed components, provider-nondeterminism disclosure, and a note to the matched
  paired comparison; confounded changes are never attributed to one component.
  `single_component_pairs` finds the one-component contrasts among many units. These are
  descriptive matched comparisons, not causal estimates.
- **Research report builder (Task 6.12)** — `agentproof.reporting.research`:
  `observations_from_registry` reads verified artifacts only; `ResearchReportBuilder` adds
  separate sections (per reliability dimension, uncertainty, robustness, recovery, safety,
  cost, calibration, benchmark quality, search disclosure) as tables plus figure data specs,
  derives limitations (undefined metrics, unknown costs, unverified subset, infrastructure
  errors, test peeking, missing safety coverage), and builds a `ResearchReport` with no overall
  score. `write(dir)` emits `report.json`, `report.md`, and `tables/*.csv` without timestamps,
  so rebuilding from the same artifacts is byte-identical (`report_hash`).

## Cross-benchmark reporting (Task 7.10)

Results from different benchmarks are compared dimension by dimension. Pooling is allowed only
across benchmarks with identical task structure and metric definition; agent comparisons across
benchmarks are reported as per-benchmark paired deltas and direction counts, never as one
averaged score.

## Longitudinal evaluation / drift registry (Task 7.11) — `evaluation/longitudinal.py`

- `StableSlice` freezes a sorted, unique task list on a pinned benchmark version; its hash is
  stored with every snapshot and re-registering an id with other tasks is refused.
- `DriftSnapshot` records one dated evaluation: agent label and unit hash, model id/version,
  environment version/digest, grader id@version, pricing table, runs per task, reliability
  dimensions with CIs (from `benchmark_profile`) and cost per success.
- `DriftRegistry` is an append-only JSONL file; loading re-validates every line, slice hashes and
  snapshot-id uniqueness.
- `drift_report` returns the time series and change events between consecutive snapshots:
  `stable` (|Δ| ≤ tolerance), `explained_drift` (agent unit, model version, environment or
  pricing changed), `unexplained_drift` (nothing recorded changed — provider nondeterminism or a
  silent update) and `series_break` (grader or slice changed; not comparable). Cost events use
  relative change and attribute moves to pricing-table changes when the table changed.

## Release gating and production learning (Phase 9)

- Candidate releases are compared to a baseline only on matched task/condition cells
  of compatible versions (`gates/diff.py`); incompatible comparisons are
  `NOT_EVALUABLE`, never `PASS` (`docs/RELEASE_GATING.md`).
- Gate policies and SLOs are versioned YAML with explicit missing-metric handling;
  decisions list blocking reasons per dimension, with no aggregate score.
- Production traces enter evaluation only through the redacting OTLP adapter and
  only with a recorded data-use permission; shadow evaluation is read-only and never
  promotes a candidate (`docs/INCIDENT_TO_EVAL.md`, Task 9.12).
