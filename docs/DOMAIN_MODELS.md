# Domain Models

Typed, frozen Pydantic models in `src/agentproof/domain/`. Every model rejects unknown
fields; hashes use canonical JSON (sorted keys, no whitespace) via `sha256_hex`.

## Benchmark & task (Task 1.4) — `domain/benchmark.py`

- `BenchmarkMetadata` pins benchmark, split, adapter, environment, and grader versions.
  `comparability_key()` changes when any of them changes; results with different keys
  must never be compared as identical (descriptions do not affect the key).
- `TaskRef` identifies one task version inside one benchmark version
  (`benchmark@version/task@version`).
- `PublicTaskContext` is the only task object an agent receives. It rejects grader-only
  keys (`expected`, `gold`, `gold_answer`, `reference_answer`, `winning_outcome`,
  `solution`) at any depth of `inputs`/`metadata`.
- `HiddenGraderState` holds expected state for the grader only; its `repr`/`str` never
  print the expected values.
- `BenchmarkTask` pairs both halves and requires identical refs; adapters split it before
  anything reaches an agent.

## Agent evaluation unit (Task 1.5) — `domain/agent_unit.py`

`AgentEvaluationUnit` is the hashed identity of what is evaluated. Model, scaffold,
system prompt (with optional content hash), tool schema (names + schema hash), memory/
retrieval, reasoning settings, recovery policy, and confidence channel are separate
components.

- `unit_hash()` is canonical: key order and formatting never change it.
- `diff(other)` names exactly which components changed between two units, so a
  model-vs-scaffold comparison never conflates the two.
- `cross_run_memory` must be false.
- `model.provider_nondeterministic` discloses provider nondeterminism (true for any
  non-mock provider when built with `from_agent_config`).

## Run identity & seeds (Task 1.6) — `domain/run_identity.py`

- `RunIdentity` = task ref + environment hash + agent unit hash + seed + repeat index +
  perturbation/fault/recovery condition ids. `run_id` is `run_` + the first 24 hex chars
  of its canonical hash; any field change gives a new id.
- `matched_baseline()` returns the same identity with baseline conditions, linking a
  perturbed/faulted/recovered run to its matched baseline.
- `derive_seed(base, *parts)` and `SeedPlan` give reproducible, independent per-repeat
  seeds: adding repeats never changes earlier seeds, and seeds never depend on another
  run's outcome.
