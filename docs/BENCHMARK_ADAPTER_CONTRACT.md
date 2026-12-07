# Benchmark Adapter Contract

Required:
- benchmark_metadata()
- list_tasks(split)
- load_task(task_id)
- reset_environment(task_id, seed)
- task_context(task_id)
- grade(run_artifact)
- cleanup()

Capabilities:
- deterministic_reset
- exact_grader
- prompt_perturbation
- structural_perturbation
- fault_injection
- environment_snapshot
- tool_schema_instrumentation
- cost_capture
- trajectory_capture

Unsupported capabilities must fail/skip clearly, never be faked.

## Implementation (Task 2.1)

`agentproof.benchmarks.base`:

- `BenchmarkAdapter` (ABC) with `benchmark_metadata`, `list_tasks`, `load_task` (returns a
  versioned `TaskRef`), `task_context` (returns only a `PublicTaskContext`),
  `reset_environment` (returns a new `Environment` per run), `grade(RunSubmission)`, and
  `cleanup`.
- `Capability` mirrors the list above. `require()` raises `UnsupportedCapabilityError`;
  the default `grade` requires `exact_grader`.
- `create_adapter(config)` instantiates a registered adapter (`register_adapter`) and
  rejects configs that claim capabilities the adapter does not support.
- `Environment` exposes `tool_specs`, `call_tool`, and an observable `state_snapshot`/
  `state_hash`. `EnvironmentFailure` marks environment (not agent) failures.

## Environment reset / snapshot contract (Task 2.7)

`agentproof.benchmarks.environment_contract.verify_environment_reset(adapter, task_id,
seed, exercise)` returns a `ResetReport` with these checks:

- `fresh_instance` — each reset returns a new environment object;
- `deterministic_reset` — same seed, same state hash (required if declared);
- `snapshot_is_json`, `snapshot_has_no_gold` — observable state is canonical JSON with
  no grader-only keys;
- `exercise_changes_state` — tool use is visible in state;
- `no_shared_state` — using one environment never changes another (no class-level or
  module-level state shared across runs);
- `clean_after_use` — resetting after use returns the clean state.

`environment_hash(adapter, task_id, seed)` returns the pinned environment hash used in
`RunIdentity` and requires the `environment_snapshot` capability.
