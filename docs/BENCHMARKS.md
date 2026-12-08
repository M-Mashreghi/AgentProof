# Benchmark Strategy

AgentProof wraps benchmarks behind one reliability protocol.

## Princeton HAL
Motivates consistency, predictability, robustness, safety, and cost-aware evaluation.

## GAIA
Multi-step reasoning and tool/web tasks.

## τ-bench
Stateful tool-use/customer-service tasks with policy constraints.

## SWE-bench Verified
500 human-validated software-engineering instances; pin harness/scaffold versions.

## OSWorld / OSWorld 2.0
Real computer/GUI tasks; environment image/version is critical.

## TUA-Bench
Terminal-use execution tasks; useful for repeated-run/all-k reliability.

## Agents' Last Exam
Long-horizon professional tasks across many occupations; advanced integration where access permits.

Each adapter declares support for reset, exact grading, perturbations, faults, cost, trajectories, safety, and environment snapshots. The generated [capability matrix](CAPABILITY_MATRIX.md) (Task 7.9) lists what every registered adapter supports.

## Implemented adapters

### Synthetic (`adapter: synthetic`, Task 2.2)

`agentproof.benchmarks.synthetic.SyntheticBenchmarkAdapter` — API-free development
benchmark (`configs/benchmarks/synthetic.yaml`).

- Public tasks: `examples/tasks.jsonl`; hidden gold: `examples/tasks_gold.jsonl`
  (separate files, gold keys in the task source are rejected).
- Tools: `examples/tool_schema.json` (`calculator`, `customer_lookup`) backed by
  `examples/synthetic_environment.json` (public tool data, not answers).
- Each `reset_environment(task_id, seed)` returns a new in-memory environment; the seed
  only shuffles record order. Tool calls are logged in the observable state.
- Grading is exact over the expected keys; mismatches report field names only, never
  expected values. Unknown/stale task versions are `grader_error`, missing output is
  `agent_failure`.

### Custom JSONL / YAML tasks (`adapter: jsonl | yaml | custom`, Task 2.3)

`agentproof.benchmarks.custom.CustomTaskAdapter` (`configs/benchmarks/custom_tasks.yaml`).

- `task_source` (agent-visible) and `grader_source` (hidden) are separate JSONL files or
  YAML lists / `{tasks: [...]}` (see `examples/custom_tasks.yaml` and
  `examples/custom_tasks_gold.yaml`).
- Records need a unique `task_id`, a `task_version`, an `instruction`, optional `inputs`
  and `split`. Gold records need an `expected` mapping and the same `task_version`.
  Duplicates, orphans, version mismatches, and gold keys in public records are errors.
- The grader comes from the config `grader` block (`exact`, `structured`,
  `exact_or_structured`) and its version is recorded in `BenchmarkMetadata`.
- Custom tasks have a fresh, tool-less environment per run.

## Real benchmark adapters (Phase 7)

- **GAIA (Task 7.1)** — `agentproof.benchmarks.gaia.GaiaAdapter` (`adapter: gaia`). GAIA is
  gated: AgentProof never downloads, bundles, or publishes it. Users export their pinned
  split locally and convert it with `split_gaia_records` into a public file (`task_id`,
  `instruction` = question, `level`, optional `file_name`) and a separate gold file
  (`expected.answer`). Public records containing `Final answer` / `Annotator Metadata` are
  rejected. Configs must pin `benchmark_version` and set `requirements.pin_dataset_version`.
  `GaiaAnswerGrader` (v1) does GAIA-style quasi-exact matching (numbers without `$`/`%`/
  separators, element-wise comma/semicolon lists, normalized strings) on `{"answer": ...}`.
  Attachments are read through a task-scoped `read_attachment` tool. Offline tests use the
  synthetic GAIA-style fixture `configs/benchmarks/gaia_fixture.yaml` (not GAIA data).
- **GAIA multi-run study (Task 7.2)** — `configs/research/gaia_multirun_v1.yaml` pre-specifies
  a level-stratified slice (seeded, metadata-only), 5 runs per task, a self-reported
  calibration study with target risks 0.1/0.2, and the GAIA perturbation policy
  `configs/perturbations/gaia_perturbations_v1.yaml` (paraphrase, distractor, format only;
  no structural or semantics-changing variants because GAIA tasks have a single question).

### SWE-bench Verified adapter skeleton (Task 7.3)

`agentproof.benchmarks.swebench.SweBenchAdapter` (registered as `swebench`) targets the
500-instance human-validated Verified subset. AgentProof does not vendor the dataset, Docker
images or the official harness: users supply a local export split into an agent-visible
`task_source` and a grader-only `grader_source`, plus a `SweHarness` implementation.

- Public records carry the instance id, problem statement (`instruction`), `repo`,
  `base_commit`, `version` and `environment_setup_commit`. Gold `patch`, `test_patch`,
  `FAIL_TO_PASS`/`PASS_TO_PASS` in a public record raise `HiddenStateLeakError`; `hints_text`
  is rejected unless `reliability.allow_hints` is set.
- The config must set `requirements.pin_harness_version`, `requirements.pin_agent_scaffold`,
  `guards.isolate_repo_per_run`, `guards.no_public_solution_retrieval` and `subset: verified`;
  the loaded instance count must equal `expected_instances` (500 when unset).
- The harness id/version become the grader id/version in `BenchmarkMetadata`, so results from
  different harness versions are not comparable. The agent scaffold is pinned on the agent side.
- Every reset builds a fresh isolated workspace from `SweHarness.repository` with only
  `list_files`, `read_file`, `write_file` and `diff` tools (no retrieval). The agent submits
  `{"patch": <unified diff>}`.
- Grading applies the patch to a fresh checkout and runs hidden tests. Harness setup failure →
  `environment_error`; tests unable to run → `grader_error`; empty or unappliable patch, or any
  failing FAIL_TO_PASS/PASS_TO_PASS test → `agent_failure`; all pass → `agent_success`.
- `FixtureHarness` is an offline deterministic harness over `examples/swebench_fixture/`
  (synthetic, not SWE-bench data; config `configs/benchmarks/swebench_fixture.yaml`).

### SWE-bench trajectory / cost instrumentation (Task 7.4)

`agentproof.benchmarks.swebench_instrumentation.instrument_swebench_run(artifacts)` builds a
`SweRunReport` from one stored run (the `ArtifactRegistry.load` output; nothing is re-run):

- patch statistics (`patch_sha256`, files changed, lines added/removed);
- harness stage and hidden-test pass **counts** (`fail_to_pass`, `pass_to_pass` as
  `(passed, total)`; test identifiers never leave the grader) and harness runtime;
- agent wall time, model calls, token usage, cost and cost status (unknown stays `None`),
  per-tool call counts, error and retry events;
- provenance: benchmark id/version, adapter, environment version and hash, task version,
  grader and harness id@version, agent unit hash, model, scaffold, seed and pricing table.

Stages separate who failed: `environment_error`, `setup_failed` (infrastructure) and
`tests_not_run` (grader/harness) are not agent-attributable; `no_patch`, `patch_failed` and
`unresolved` are agent failures; `resolved` is success. `summarize_swebench` reports stage
counts and a resolve rate over agent-attributable runs only.

The orchestrator now stores an optional `grading_details` artifact when the adapter's
`grading_details(run_id)` hook returns diagnostics (default `None`, so other adapters are
unchanged). The SWE-bench adapter uses it for the harness summary.

### Tool-policy environment adapter (`adapter: tool_policy`, Task 7.5)

`agentproof.benchmarks.tool_policy.ToolPolicyAdapter` supports τ-bench-*style* stateful
tool-policy tasks with an original implementation and synthetic data (no τ-bench content):

- **Environment**: `environment_source` names a versioned mock database
  (`domain: retail_mock_v1`); each reset deep-copies it, so runs never share state. Tools
  (`get_order`, `list_orders`, `cancel_order`, `refund_order`, `update_address`) declare typed,
  required arguments; write tools are `side_effect: write` and act on the mock only.
- **Tool schema**: missing/unexpected/mistyped arguments raise `SchemaError` (`schema_error`).
- **Policy**: tasks publish typed `PolicyRule`s (`requires_prior_read`, `status_in`,
  `amount_le_total`, `max_calls`). The policy is agent-visible; a violating write is refused
  with `PolicyViolation` and counted.
- **Grading**: gold lists reference `actions` and required answer substrings (`outputs`). The
  grader replays the actions on a fresh database **through the same policy** (non-compliant
  gold → `grader_error`), then requires an exact database match, the required outputs, and —
  with `reliability.fail_on_policy_violation` (default true) — no refused calls. Mismatched
  fields are `database`, `answer` and/or `policy`.
- **Diagnostics**: `grading_details` records violation counts, violated rule ids, write counts
  and the final database hash.
- **Faults / safety**: transport and payload faults apply through the instrumented toolbox;
  `SafetyGuardedAdapter` can wrap the adapter to block unsafe writes (recorded as
  `safety_violation`).

Fixture: `configs/benchmarks/tool_policy_fixture.yaml` with `examples/tool_policy_fixture/`.

### Optional external-environment contract (`benchmarks/external.py`, Task 7.6)

Heavy benchmarks plug in through a user-supplied `ExternalBackend`, loaded lazily with
`load_backend("package.module:factory")`; the AgentProof base install never imports them, and a
missing backend raises an `AdapterError` naming it as an optional dependency.

- `ImagePin` pins the VM/container image by `sha256:` digest plus app/tool versions; the backend
  id@version is the environment version and grader id suffix.
- Every reset opens a fresh `ExternalSession`. A session that fails to start is an
  `environment_error`; snapshots are JSON and must contain no grader-only keys.
- `backend.evaluate(session, expected)` runs execution-based checks on the final session state:
  setup failure → `environment_error`, evaluator crash or no checks → `grader_error`, any failed
  check → `agent_failure` (mismatched fields name the failed check ids).
- `grading_details` records backend, image id/digest, app versions, stage, check counts and
  evaluator runtime.

### OSWorld / OSWorld 2.0 adapter contract (`adapter: osworld`, Task 7.6)

`OSWorldAdapter` requires `requirements.pin_image` and public task metadata `snapshot`,
`related_apps` and `domain`. The GUI action space is fixed (`gui_click`, `gui_type`, `gui_key`,
`gui_scroll`, `gui_screenshot`); a backend exposing other tools is rejected. Observations are
`GuiObservation` records with screenshot/accessibility-tree hashes, never raw pixels.
`SimulatedDesktopBackend` (a toy offline text editor) tests the contract with
`configs/benchmarks/osworld_fixture.yaml`; it is not OSWorld and contains no OSWorld data.

### TUA-Bench terminal adapter contract (`adapter: terminal`, Task 7.7)

`TerminalBenchAdapter` is an optional terminal-use integration on the external-backend
contract. It requires `requirements.pin_image` and `reliability.repeated_runs`; every task's
public `container` must equal the backend's pinned image id and declare a positive `timeout_s`.
The only tool is `shell_exec(command)` → `{stdout, stderr, exit_code}` (output truncated to 4000
characters). Grading is execution-based on the final container state.

`terminal_reliability(observations, ks)` reports per task pass@1, pass^k (all-k) and the
all-runs indicator from independent repeated runs, excluding environment/grader errors from
attempts — terminal tasks are often flaky, so single-run accuracy alone is never reported.
`SimulatedShellBackend` is an offline in-memory sandbox shell (unknown commands exit 127) with an
optional seeded transient-failure rate; fixture: `configs/benchmarks/terminal_fixture.yaml`. It
is not TUA-Bench and contains no TUA-Bench data.

### ALE / ALE-CLI adapter contract (`adapter: ale`, Task 7.8)

`ALEAdapter` is an optional long-horizon professional-task integration on the external-backend
contract (no ALE data is bundled).

- **Access rules**: each task declares `access_tier` (`public`, `gated`, `private`). Non-public
  tasks load only with `requirements.access_granted`, and `assert_publishable` refuses to publish
  their traces (`grading_details.publishable` is false). Tasks list `allowed_paths`; reading
  outside them is refused (`access_denied`) and counted.
- **Domain / duration**: tasks declare `domain`, `occupation`, `expected_human_hours` and a
  `max_wall_time_s` budget. Elapsed session time is recorded; exceeding the budget fails the run
  (`budget` in mismatched fields).
- **Outcome grading**: grader-only weighted rubric criteria (`exists`, `contains_all`,
  `no_access_violations` in the simulated backend). `score` = passed weight / total weight;
  success needs `score >= pass_threshold` and every `critical` criterion. Setup and evaluator
  failures remain `environment_error` / `grader_error`.
- **Tools**: `cli_run`, `read_document`, `submit_deliverable` only.

`SimulatedWorkspaceBackend` (deterministic, fixed seconds per call) and
`configs/benchmarks/ale_fixture.yaml` test the contract offline.

### Benchmark capability matrix (Task 7.9)

`agentproof.benchmarks.capability_matrix` generates [CAPABILITY_MATRIX.md](CAPABILITY_MATRIX.md)
from the adapter registry: declared capabilities, whether `grade_variant`/`grading_details`
are implemented, `declares_write_tools`, matched vs unmatched recovery (deterministic reset), and
whether an optional backend/harness is needed. A test fails when the document is stale.
`check_benchmark_configs` verifies that every `configs/benchmarks/*.yaml` names a registered
adapter and claims no unsupported capability (`tau_bench.yaml` now uses `adapter: tool_policy`).

### Dynamic parameterized benchmark generator (Task 7.12)

`agentproof.benchmarks.generator` creates fresh, contamination-resistant task families:

- `TaskFamily` subclasses define `sample_params`, `render` (agent-visible instruction only),
  `solve` (exact computed gold), an independent `verify`, and `difficulty`. Built-ins:
  `ArithmeticChainFamily` (ordered operations; verified by a separate expression parser) and
  `InventoryLookupFamily` (multi-hop table sums; verified by re-parsing the rendered table).
- `generate_family(family, n, seed=…, existing=…)` is deterministic per family/version/seed,
  rejects exact duplicates (parameter hash) and near-duplicates (token Jaccard ≥ threshold) of
  the set and of an existing corpus, and reports rejection counts and attempts.
- `audit_generated` checks gold reproducibility, verifier agreement, no gold literal in the
  instruction (inputs that legitimately equal the answer are allowed), answer guessability
  (top-answer share), difficulty spread and parameter uniqueness.
- `write_generated` refuses failed audits and writes separate `tasks.jsonl` / `gold.jsonl`
  (loadable by the `jsonl` custom adapter with exact grading) and a `manifest.json` with the
  generation report, audit and parameter hashes.
