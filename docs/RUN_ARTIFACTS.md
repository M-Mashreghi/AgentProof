# Run Artifacts & Repository Validation

## Immutable run layout (Task 1.12) — `src/agentproof/runs/artifacts.py`

```text
reports/runs/<study_id>/<run_id>/
    <name>.json        # canonical JSON artifacts (identity, trajectory, grade, cost, ...)
    manifest.json      # sha256 per artifact, code commit, created_at, manifest hash
```

- `ArtifactRegistry.write_run` stages the run in a temporary directory, writes canonical
  JSON, makes files read-only, then renames atomically. A run id is written once;
  writing it again raises `ArtifactError`.
- `load`/`load_manifest` re-hash every file and reject modified, added, or missing files
  and hand-edited manifests. Reporting reads artifacts only through `load`.
- `verify_all` lists integrity problems across all recorded runs (including leftover
  staging directories).

## Repository validator

`python scripts/validate_project.py` (run in CI) performs file-level checks and, via
`agentproof.workflow.repository`, typed checks:

- every config in `configs/<kind>/` loads with the typed loader; research studies resolve
  their references;
- each enabled benchmark's task source and grader source align: unique task ids, one
  gold record per task with matching `task_version`, no orphan gold records;
- `docs/TASKS.md` and `docs/PROJECT_PHASES_AND_TASKS.md` agree on task status;
- recorded run artifacts under `reports/runs/` pass integrity checks.

## Single-run orchestrator (Task 2.10) — `src/agentproof/runs/orchestrator.py`

`SingleRunOrchestrator(adapter, registry, study_id=...)` executes one `RunRequest`
(task, seed, repeat index, perturbation id, fault conditions, recovery id, attempt):

1. load the versioned task and its public context; reset a clean environment;
2. build the `RunIdentity` (environment hash, agent unit hash, seed, conditions);
3. run the agent through `run_agent` with an `InstrumentedToolbox` (faults, costs, tool
   budget) and a `TrajectoryRecorder`;
4. grade the `RunSubmission` with the adapter's grader;
5. collect `CostUsage` (model tokens with optional price function, tool costs, runtime
   cost, retries, wall time — unknown prices stay unknown);
6. write the immutable artifact set `identity`, `request`, `benchmark`, `task_context`,
   `agent_unit`, `trajectory`, `grade`, `cost`.

Attribution: `EnvironmentFailure` → `environment_error` (not graded); agent crashes and
contract violations are recorded as error events and graded as `agent_failure`; grader
problems are `grader_error`. Explicit infrastructure retries use `attempt > 0` and are
stored as `<run_id>_a<attempt>`, never overwriting the original run.

## Run isolation guard (Task 2.11) — `src/agentproof/runs/isolation.py`

`RunIsolationGuard` (pass `guard=` to `SingleRunOrchestrator`) runs before every run:

- clears registered task-specific caches (`TaskCacheRegistry`) and reports non-empty ones;
- compares the agent's `state_fingerprint()` (from `AgentAdapter.isolation_state()`) with
  its clean fingerprint; leftover memory/solution caches are reset via `reset_state()`,
  and a run whose agent cannot be reset is refused with `IsolationViolation`;
- refuses contexts that contain a prior final answer for the same task, a prior run id,
  or trajectory-shaped fields (`trajectory`, `events`, `previous_answer`, ...).

`after_run` remembers run ids and final answers. Findings are stored in each run's
`isolation` artifact. `DeterministicMockAgent(leaky_memory=True)` simulates a solution
cache to prove the guard works.

## Budget / timeout / parallel scheduler (Task 2.12) — `src/agentproof/runs/scheduler.py`

`RunScheduler(orchestrator, agent_factory, SchedulerPolicy(...)).execute(requests)`:

- **Independent run state**: every attempt gets a new agent from `agent_factory`; reusing
  an agent instance is an isolation violation, and identical requests are rejected.
- **Study budgets**: `max_runs`, `max_cost_usd` (known cost; an unknown run cost stops the
  study unless `allow_unknown_cost=True`), `max_wall_s`. Budgets are checked before each
  dispatch; with concurrency `c`, at most `c - 1` in-flight runs may finish after a limit.
- **Timeouts**: `run_timeout_s` marks slow runs `timed_out` and excludes them from results
  (threads cannot be killed; late artifacts are never counted).
- **Concurrency / rate limits**: `max_concurrency` worker threads; `min_interval_s`
  between run starts. Parallel and sequential execution give identical run ids/outcomes.
- **Explicit retries**: `retry_on` may only list `environment_error`/`grader_error` with
  `max_retries >= 1`; agent failures are never retried away. Every attempt is kept and
  stored as its own artifact.

`ScheduleReport` lists each request's status (`completed`, `timed_out`,
`skipped_budget`, `isolation_violation`, `error`), all attempts, the stop reason, known
cost, and the number of runs with unknown cost.

## Perturbation artifact (Task 4.10)

Every run now writes a `perturbation` artifact: the full `PerturbationCondition` for a
perturbed run (generator/version, family, semantic class, seed, changed fields, invariant,
grader update id), or `{"perturbation_id": "baseline"}`. The `task_context` artifact holds
the exact variant context the agent saw. Variant gold is never written.

## Grading-details artifact (Task 7.4)

When `BenchmarkAdapter.grading_details(run_id)` returns a mapping, the orchestrator stores it as
the `grading_details` artifact. It carries grader-side diagnostics (for SWE-bench: harness
id/version, stage, hidden-test pass counts, runtime, log hash) and never gold values or hidden
test identifiers. Adapters without diagnostics write no such artifact.
