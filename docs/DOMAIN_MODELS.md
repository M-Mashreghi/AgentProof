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

## Trajectories & events (Task 1.7) — `domain/trajectory.py`

Implements `docs/TRAJECTORY_CONTRACT.md` for observable behaviour only.

- `TrajectoryEvent`: index, timestamp, `EventType` (model call, tool call/result, action,
  error, retry, confidence, fault injected, termination), model call id, tool name/call id,
  argument/result **hashes** (`hash_payload`), `ActionType`, error type, retry index,
  `TokenUsage`, latency, typed `ConfidenceReport`. Shape rules: tool events need a tool
  name, errors an error type, retries `retry_index >= 1`, confidence events a report.
- There is no field for hidden chain-of-thought; unknown fields are rejected.
- `RunTrajectory` requires contiguous indices from 0, non-decreasing timestamps inside
  the run window; missing steps are never fabricated.
- `ConfidenceReport.channel` is `self_reported`, `external_predictor`, or `heuristic`,
  bounded to [0, 1].
- `TokenUsage` addition keeps unknown optional counts (`cached_input_tokens`,
  `reasoning_tokens`) as unknown instead of zero.

## Grader outcomes (Task 1.8) — `domain/grading.py`

- `OutcomeClass`: `agent_success`, `agent_failure`, `grader_error`, `environment_error`,
  `ambiguous` — always distinct.
- `FailureSource` (`none`, `agent`, `grader`, `environment`, `benchmark`, `unknown`) must
  be consistent with the outcome (e.g. a grader error can never be blamed on the agent).
- Only success/agent-failure carry a score and count as agent attempts; every non-success
  outcome needs a reason. `mismatched_fields` lists field names, never expected values.
- `OutcomeTally.agent_success_rate()` divides by agent attempts only and returns `None`
  when nothing was gradable; grader/environment/ambiguous counts are reported as
  `excluded`, never as agent failures.

## Cost & usage (Task 1.9) — `domain/costs.py`

- `CostUsage` records per-model usage (`ModelUsage`: calls, `TokenUsage`, cost), per-tool
  usage (`ToolUsage`: calls, errors, cost), runtime cost, retries, wall time, and the
  `pricing_table_id` used. Priced model usage requires a pricing table id.
- Money is `Decimal` or `None`. `status` is `known`, `partial`, or `unknown`;
  `total_cost_usd` is `None` unless every used component is priced, and
  `known_cost_usd` gives the known lower bound. Unknown cost is never treated as zero.

## Perturbation / fault / recovery conditions (Task 1.10) — `domain/conditions.py`

Each condition records provenance, seed, and `matched_baseline_id`, and exposes a
deterministic `condition_id` used in `RunIdentity`.

- `PerturbationCondition`: base task, generator + version, family, semantic class, seed,
  changed fields, invariant, optional grader update. Semantics-preserving variants keep
  the original grader; semantics-changing variants must use the `semantic_change` family
  and name a `grader_update_id`.
- `FaultCondition`: kind (timeout, HTTP 500, rate limit, malformed JSON, missing optional
  field, stale/delayed response), target, trigger (`on_call`, `times`), seed, duration,
  linked recovery condition. Faults may never alter grader truth; timeout/delay faults
  need a positive duration.
- `RecoveryCondition`: policy + version, intervention cap, allowed evidence. Gold access
  and gold-like evidence (`gold`, `expected`, `grader_state`, `gold_answer`) are rejected.
