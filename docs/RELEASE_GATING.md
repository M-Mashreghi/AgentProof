# Candidate vs Baseline Release Gating

## Comparison unit

A candidate and baseline must be compared on compatible:
- task set/version,
- benchmark/environment,
- grader,
- perturbation/fault schedule,
- run-count policy.

## Gate dimensions

Possible policies:
- minimum success/non-regression,
- all-k reliability non-regression,
- robustness floor,
- zero new critical safety violations,
- maximum cost/success increase,
- maximum p95 latency increase,
- minimum task coverage,
- maximum grader/environment error rate.

## Result

Each policy rule returns:
- PASS
- WARN
- BLOCK
- NOT_EVALUABLE

Overall release status follows explicit severity rules, not an opaque weighted score.

## Statistical support

Where sample sizes permit, include paired task deltas and confidence intervals.
A gate can require both a magnitude threshold and statistical evidence, but the policy must declare this explicitly.

## Golden regression sets (Task 9.3)

`agentproof.golden_sets.builder` builds versioned golden sets:

- `GoldenSetBuilder(set_id, version)` collects `GoldenCase`s from JSONL fixture
  pairs (`add_fixture`), redacted traces (`case_from_trace`, always `draft`), or
  incidents (Task 9.10). Each case holds a `BenchmarkTask` whose
  `PublicTaskContext` and `HiddenGraderState` stay separate, plus `Provenance`
  (kind, ref, source hash, redacted flag), `severity`, `critical`, `review_status`
  (`draft|reviewed|rejected`), reviewer, invariants and tags.
- `build()` keeps only reviewed cases (drafts only with `allow_drafts=True`, recorded
  as `includes_drafts`), drops duplicates whose normalized public input matches an
  earlier case (listed in `dedup`), and sorts by case id.
- `GoldenSet.content_hash()` covers every case; `write_golden_set` writes
  `public.jsonl`, `hidden.jsonl` and `manifest.json`, and refuses to rewrite an
  existing version with different content. `load_golden_set` re-verifies the hash.
- `contamination_warnings(set, corpus)` flags exact or ≥50% (default threshold) word-5-gram overlap
  between a case instruction and any training / prompt-tuning / few-shot text.

## Paired diff engine (Task 9.4)

`agentproof.gates.diff.paired_diff(baseline, candidate)` takes two `SideEvidence`
records (benchmark metadata, clean condition key, `RunObservation`s, optional
golden-set hash, pricing table id, per-task critical safety violations, per-task
recovery success) and returns a `PairedDiff`:

- **Compatibility first.** Different benchmark/adapter/environment/grader versions,
  golden-set hash, clean condition, perturbation/fault condition schedule, or
  runs-per-cell policy make the diff `compatible=False` with explicit
  `not_evaluable_reasons`; every metric is then `not_evaluable`.
- **Matched cells only.** Metrics use the intersection of `(task, condition)` cells;
  `coverage` lists matched / baseline-only / candidate-only tasks.
- **Separate dimensions.** `success_rate` (clean), `all_k` (clean; cells with
  grader/environment errors are not evaluable), `robustness` (non-clean conditions),
  `recovery`, `infra_error_rate`, `new_critical_safety_violations`,
  `cost_per_success` (relative; unknown cost or different pricing tables →
  not evaluable), `p95_latency` (relative). Percentage-point metrics carry a
  deterministic task-level bootstrap CI of paired task deltas.
- **Task deltas.** Each matched task records success delta, all-k flip, and new
  critical safety violations; `regressed_tasks` lists every task that got worse even
  when the aggregate is flat.
- `metric_values()` exposes gate-facing names (`success_rate_delta_pp`,
  `all_k_delta_pp`, `robustness_delta_pp`, `new_critical_safety_violations`,
  `cost_per_success_relative_change`, `p95_latency_relative_change`, `task_coverage`, ...),
  with `None` for anything not evaluable.

## Policy engine (Task 9.5)

`agentproof.gates.policy`: `GatePolicy.load("configs/gates/pr_gate.yaml")` (versioned;
`policy_hash` recorded in every decision). Rules: `metric`, `severity` (`block|warn`),
`min`/`max`, optional `uncertainty: ci_excludes_threshold`, `on_missing`
(`not_evaluable|warn|block`). `critical_tasks: {severity, max_regressions}` forbids
regressions on critical golden cases.

Per-rule result: `PASS`, `WARN`, `BLOCK`, `NOT_EVALUABLE`, each with a reason,
value, threshold and CI bounds. Overall precedence (no weighted score):

1. any `BLOCK` → `BLOCK`;
2. incompatible comparison, or a block-severity rule `NOT_EVALUABLE` → `NOT_EVALUABLE`;
3. any `WARN` → `WARN`;
4. else `PASS`.

With `uncertainty: ci_excludes_threshold`, a magnitude breach blocks only when the
bootstrap CI lies entirely beyond the threshold; otherwise it is a `WARN`
("not statistically supported"); no CI → `NOT_EVALUABLE`.

`evaluate_gate(policy, paired_diff, critical_task_ids=...)` uses task-level evidence;
`evaluate_values(policy, values)` + `deltas_from_aggregates(baseline, candidate)`
handle aggregate snapshots such as `examples/baseline_candidate_fixture.json` (which
blocks on its −8 pp robustness drop). Thresholds in `pr_gate.yaml` are illustrative.
