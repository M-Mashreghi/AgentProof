# Grading

## Grader interface & structured grader (Task 2.8)

`agentproof.grading.base.Grader` grades `(hidden expected state, agent output)` into a
`GraderOutcome` (`docs/DOMAIN_MODELS.md`). Every outcome records `grader_id` and
`grader_version`; `fingerprint()` hashes the grader's logic settings, so a changed grader
is a new evaluation version (`docs/BENCHMARK_INTEGRITY_POLICY.md`).

Error separation:

- missing gold, malformed per-task grader config, or a crashing grader → `grader_error`;
- missing or non-mapping final output, or mismatches → `agent_failure`;
- gold marked `ambiguous: true` → `ambiguous` (failure source `benchmark`).

`agentproof.grading.structured.StructuredGrader` modes:

| Mode | Rule |
|---|---|
| `exact` | output equals the expected mapping (extra keys fail) |
| `structured` | every expected key matches; extra keys ignored; nested mappings/lists compared recursively |
| `exact_or_structured` | accepted if either holds |

Options: `numeric_tolerance` (absolute) and `normalize_strings` (strip + casefold).
Per-task hidden `grader_config` may override them and add `accept_any_of` alternatives.
Booleans never match numbers, and strings never match numbers. Mismatches list dotted
field paths only, never expected values.

The synthetic adapter uses `structured`; the custom adapter uses the config `grader.type`
and `grader.version`.

## Grader quality fixtures (Task 2.9)

`examples/grader_quality_fixtures.json` holds labelled cases covering positive,
negative, ambiguous, and grader-error outcomes (type confusion, booleans vs numbers,
missing output, tolerance, normalization, alternative answers, nested lists).

`agentproof.grading.quality.run_grader_quality_suite(cases, reruns=N)` grades every case
N times and reports per case whether the label matched, whether all reruns were
identical, and any gold values leaked into the outcome's reason/field names that the
agent did not produce itself. `tests/reliability/test_grader_quality.py` requires the
suite to pass and shows that wrong labels, nondeterministic graders, and leaking graders
are caught.

## Benchmark / grader quality audit (Task 6.10)

`agentproof.grading.audit.audit_benchmark` reports outcome-class counts and rates,
tasks with grader errors / environment errors / ambiguous outcomes, review candidates whose
infrastructure-error share reaches `review_threshold` (flagged, never silently dropped),
invalid tasks with reasons, environment reset failures, grader quality-suite status and label
coverage, and verified-subset status (`verified`, `partial`, `unverified`) with unverified task
ids. `clean` is true only when none of these problems are present.
