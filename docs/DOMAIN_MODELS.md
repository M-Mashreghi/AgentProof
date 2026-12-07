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
