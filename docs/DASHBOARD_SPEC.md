# Dashboard Specification

1. **Release Overview** — baseline vs candidate, PASS/WARN/BLOCK and blocking reasons.
2. **Capability & Multi-Run** — pass@1/pass@k/all-k and task distributions.
3. **Trace Comparison** — observable actions, tools, loops, errors, cost and latency.
4. **Calibration** — Brier, reliability curve, AUROC, risk-coverage.
5. **Robustness** — perturbation/fault degradation heatmaps.
6. **Failure Explorer** — evidence events, taxonomy, grader/environment status.
7. **Recovery & Safety** — recovery gains, intervention cost, violations/severity.
8. **Cost / SLO** — cost/success, p50/p95 latency, budgets, Pareto frontier.
9. **Tool Contracts** — MCP schema changes, negative tests, side-effect policy.
10. **Incident Regression Set** — incidents converted to golden tests.
11. **Longitudinal Drift** — agent/model/scaffold version changes over stable slices.
12. **Run Audit** — exact task/env/agent/prompt/tool hashes, seed, conditions, grader, cost, commit.

## Implementation notes

### Run / evaluation selector (Task 8.1)

- `agentproof.dashboard.store.EvaluationStore(root)` is a read-only view over immutable run
  artifacts. Every run is loaded through `ArtifactRegistry` (all files re-hashed); runs that fail
  verification are reported as integrity errors and excluded. The store never writes.
- An *evaluation* is one study × pinned benchmark version × agent evaluation unit. Each
  `EvaluationSummary` carries the integrity metadata a viewer needs: benchmark, adapter,
  environment and grader versions, agent label, unit hash and per-component hashes, run/task
  counts, runs per task, conditions, seeds, code commits and pricing tables.
- `src/agentproof/dashboard/app.py` is the Streamlit shell (`streamlit run
  src/agentproof/dashboard/app.py`, artifact root from `AGENTPROOF_ARTIFACTS`, default
  `data/runs`): a sidebar evaluation selector and an integrity table. Dashboard logic lives in
  typed view-model modules; Streamlit is treated as untyped by mypy.

### Capability & multi-run tab (Task 8.2)

`dashboard/views/capability.py` builds the tab from Phase 3 task profiles for one condition:
a metric table (each metric with its reliability dimension, value, defined-task count and
weighting — no aggregate score), per-task rows with success rate, pass@k, pass^k, the
all-runs indicator, outcome/output agreement, distinct outputs and resource CVs (unknown-cost
runs counted, never zero), a histogram of per-task success rates, and a repeated-run drilldown
(repeat, seed, outcome, resources and a final-output hash). Environment/grader errors are shown
as runs but are not attempts.

### Trajectory comparison tab (Task 8.3)

`dashboard/views/trajectories.py` compares two runs by observable behaviour only: an
edit-distance alignment of normalized action sequences (match / substitute / insert / delete)
with edit and LCS similarity, per-tool call counts and deltas, loop/retry diagnostics and flags,
and resource deltas (tokens, tool calls/errors, retries, wall time, cost). Event rows show
types, tool names, truncated argument/result hashes, error types, retry indices, latency and
tokens — never prompts, payloads or hidden reasoning.

### Predictability / calibration tab (Task 8.4)

`dashboard/views/calibration.py` analyses one typed confidence channel at a time (channels are
never pooled) for one condition: sample counts (attempts, with confidence, missing, successes,
failures), Brier, ECE, MCE, over-confidence, reliability-diagram bins, AUROC with status, the
risk-coverage curve with AURC/E-AURC, and an abstention simulation (threshold chosen on
validation tasks, applied to held-out tasks) for several target risks. Fewer than 30 samples,
missing confidences and undefined AUROC are shown as warnings.

### Robustness tab (Task 8.5)

`dashboard/views/robustness.py` derives arms from the stored `perturbation` and `request`
artifacts (perturbation family and generator@version; fault kind and target), so the same arm
is recognised across tasks even though perturbation ids are per task. Each arm is compared with
the baseline on matched pairs (same task, repeat index, seed) using the Task 4.12 formula:
pairs, excluded pairs, baseline/arm success, degradation, relative degradation, discordant
counts and token/cost overhead. A task × arm heatmap shows per-task degradation, and a
provenance table lists generators, families, semantic class, perturbation seeds and fault
triggers/seeds. Semantics-changing arms are labelled and never pooled; there is no overall
robustness score.

### Failure explorer tab (Task 8.6)

`dashboard/views/failures.py` lists non-success runs (outcome, failure source, rule-based
primary category) and, for one run, shows the grader outcome (class, failure source,
grader@version, reason, mismatched field names — never expected values), the attribution
(agent / grader / environment / ambiguous; grader and environment errors get no agent failure
label), the rule label's primary and contributing categories with cited evidence events (marked
in the observable event table) and the review state from a `ReviewLedger` (open/adjudicated,
decision count, agreement, verdict). Free text passes through `dashboard.redact.scrub`, which
masks common credential shapes.

### Recovery / safety tab (Task 8.7)

`RecoveryRunner` now persists each `RecoveryEpisode` (attempts, decisions, final action,
overheads) as its own immutable artifact (`episode_<hash>`, key `recovery_episode`), so the
read-only dashboard can rebuild recovery metrics without re-running anything. The store keeps
episodes separate from runs and links them to an evaluation through their attempt run ids.
`dashboard/views/recovery_safety.py` reports, per policy, the Task 5.12 matched metrics against
no-recovery base runs (base vs recovery success, recovered/broken, net gain, coverage,
intervention rate/precision, token/latency/cost overhead) and the final-action distribution;
and, per condition, the Task 6.5 safety report (violation and executed-violation rates, blocked
attempts, severity and constraint counts, unsafe successes, safe-failure and escalation rates).
Constraint coverage is shown as unknown because run artifacts do not record the constraint set.

### Cost / Pareto / drift tab (Task 8.8)

`dashboard/views/economics.py`:

- cost rows per condition: runs, unknown-cost runs, total cost, cost per task, cost per success
  (all `None` when any run's cost is unknown), success rate, pass^k, mean tokens, p50/p95 wall
  time and pricing-table versions;
- a reliability–cost frontier per pinned benchmark version over all evaluations' baseline
  runs, with objectives success rate and pass^k (max), cost per success and p95 latency (min).
  No weighting: each system is marked `frontier`, `dominated by …` or `incomplete: …`;
- drift rows from the `DriftRegistry` at `AGENTPROOF_DRIFT_REGISTRY` (default
  `data/drift_registry.jsonl`): reliability and cost change events with their classification.

### Run audit tab (Task 8.9)

`dashboard/views/audit.py` builds a `RunAudit` for one stored run: manifest hash, layout version,
creation time, code commit and per-file hashes; identity (task ref, environment hash, agent unit
hash, seed, repeat, perturbation/fault/recovery ids, condition key); agent components (model,
scaffold, system-prompt id/version/hash, tool names and schema hash, memory, reasoning, recovery
policy, confidence channel, per-component hashes); benchmark/adapter/environment/grader
versions; request and fault conditions; perturbation provenance; public task-context and
trajectory hashes with event counts; grader outcome (reason scrubbed); cost lines with pricing
table; recovery attempt, grading details and isolation findings. Checks recompute the run id,
agent unit hash, benchmark/task match and cost run id, and confirm no gold keys in agent-visible
artifacts; tampered artifacts fail to load. The tab offers the audit as canonical JSON.
