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
- `contamination_warnings(set, corpus)` flags exact or ≥50% word-5-gram overlap
  between a case instruction and any training / prompt-tuning / few-shot text.
