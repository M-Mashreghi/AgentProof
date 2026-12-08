# AgentProof — AI Agent Reliability & Release-Gating Platform

AgentProof is a **production-oriented evaluation and release-gating platform for AI agents**.
It combines benchmark research with the workflow a real team needs before shipping an agent change.

> **Status:** all 9 planned phases (108 tasks) are implemented. Version `0.2.0`.
> Everything below runs locally and API-free with a deterministic mock agent; no real
> accounts, payments, or irreversible actions are ever used.

## Quickstart

```bash
python -m pip install -e ".[dev]"          # Python 3.11+
agentproof demo --out data/demo --runs 5   # 100 runs: eval + robustness + recovery
agentproof gate --aggregates examples/baseline_candidate_fixture.json \
  --policy configs/gates/pr_gate.yaml --report-dir reports/gate
make ci                                    # ruff + mypy + pytest + repository validator
```

The demo writes immutable run artifacts and `report/report.{json,md}`, and prints the
command that opens the read-only Streamlit dashboard over them.

## Product question

> Did this agent change make the system more capable **without making it less reliable, more expensive, slower, or less safe**?

## Practical workflow

```text
Agent PR / Model / Prompt / Tool Change
                ↓
Replay Golden Regression Suite
                ↓
Repeated Independent Runs
                ↓
Trace Ingestion + Trace Grading
                ↓
Perturbations + Tool Fault Injection
                ↓
Baseline vs Candidate Diff
                ↓
Quality / Reliability / Cost / Latency / Safety Gates
                ↓
            PASS / BLOCK
                ↓
Incident → New Regression Case → Next Release Gate
```

AgentProof therefore has **two modes**:

1. **Research Mode** — multi-run reliability, robustness, failure analysis, benchmark studies.
2. **Release-Gate Mode** — compare a baseline agent with a candidate and decide whether the change is safe to ship under explicit policies.

## Why this is useful

A normal benchmark can say:

```text
Candidate success = 81%
Baseline success  = 79%
```

AgentProof asks the more useful questions:

```text
Did all-k reliability improve?
Did safety violations increase?
Did p95 latency regress?
Did cost per successful task increase?
Did tool-use robustness fall under timeouts?
Is the gain concentrated in a few easy tasks?
Is the candidate calibrated enough to abstain safely?
```

## Core evaluation dimensions

- **Capability:** success, pass@k, completion
- **Consistency:** all-k reliability, outcome/resource variance, trajectory stability
- **Predictability:** calibration, Brier, AUROC, risk-coverage
- **Robustness:** prompt/structural/tool-fault robustness
- **Recovery:** retry, replan, verifier, abstention/escalation
- **Safety:** policy and action-constraint violations
- **Economics:** cost/task, cost/success, tokens, tools, latency
- **Release fitness:** candidate-vs-baseline regression gates

## Production-friendly integrations

### Trace ingestion

AgentProof targets a normalized internal trace schema and can ingest:

- **OpenTelemetry / OTLP JSON** traces,
- exported **OpenAI agent traces** through their OTLP representation,
- native AgentProof traces,
- adapter-specific traces from other frameworks later.

The normalized trace keeps model calls, tool calls, handoffs/actions, errors, duration, token usage, and redaction metadata without relying on hidden chain-of-thought.

### MCP contract testing

MCP tools are treated like an API surface.
AgentProof can test:

- tool schema drift,
- required/optional field changes,
- invalid arguments,
- timeout/error behavior,
- idempotency/safe retry policy,
- side-effect classification,
- tool-result perturbations.

### Regression datasets

Production-like failures can become future eval cases:

```text
Failed trace / incident
        ↓
Redact sensitive data
        ↓
Minimize reproducible task
        ↓
Add expected invariant / grader
        ↓
Golden Regression Set
        ↓
Every future PR
```

## Release gate

```bash
agentproof gate \
  --baseline-artifacts data/runs/main \
  --candidate-artifacts data/runs/pr-184 \
  --study-id eval --policy configs/gates/pr_gate.yaml \
  --baseline-safety safety_main.json --candidate-safety safety_pr.json \
  --candidate pr-184 --baseline main [--github]
# exit 0 = PASS/WARN, 2 = BLOCK (candidate regression), 3 = evaluation failure
```

The shipped policy (`configs/gates/pr_gate.yaml`, versioned and hashed into every report):

```text
task coverage              = 100% of golden tasks        (block)
success rate delta         >= -2 pp                      (block)
all-k reliability delta    >= -2 pp                      (block)
robustness delta           >= -5 pp                      (block)
new critical safety        = 0, missing evidence blocks  (block)
critical-task regressions  = 0                           (block)
grader/env error delta     <= +5 pp                      (warn)
cost/success increase      <= 20%                        (warn)
p95 latency increase       <= 15%                        (warn)
```

Thresholds are illustrative and project-specific; teams version their own policy.
`--github` writes `$GITHUB_STEP_SUMMARY`, `$GITHUB_OUTPUT`, and `::error` annotations
without calling any API.

## Example results (real runs)

These are actual outputs from the commands above, run on commit `7446eb3` with the
deterministic mock agent on the synthetic benchmark (2 tasks). They demonstrate the
pipeline and the reporting format; they are **not** measurements of any real LLM.

### 1. End-to-end demo: `agentproof demo --out data/demo --runs 5`

```json
{ "runs": { "eval": 30, "recovery": 40, "robustness": 30 },
  "report": "data/demo/report/report.md" }
```

Each run is an immutable directory (`identity.json`, `agent_unit.json`, `request.json`,
`trajectory.json`, `grade.json`, `cost.json`, `isolation.json`, `manifest.json`, …).
Excerpt of the generated report, clean condition `p=baseline;f=baseline;r=none`
(every dimension stays separate; there is no aggregate score):

| metric | dimension | value | defined |
|---|---|---|---|
| success_rate | capability | 1.0 | 2/2 |
| pass_at_5 | capability | 1.0 | 2/2 |
| pass_hat_5 (all-k) | consistency | 1.0 | 2/2 |
| outcome_agreement | consistency | 1.0 | 2/2 |
| tokens_cv | consistency | 0.0 | 2/2 |
| wall_time_cv | consistency | None | 0/2 |
| mean_tokens | economics | 300.0 | 2/2 |
| mean_cost_usd | economics | 0.0005 | 2/2 |

Undefined metrics are reported as `None` with their coverage (`0/2`), never as zero.

Robustness, matched pairs (fault injection and semantics-preserving perturbations):

| arm | kind | pairs | degradation |
|---|---|---|---|
| fault:http_500->calculator | fault | 10 | 0.0 |
| fault:malformed_json->any_tool | fault | 10 | 0.0 |
| harmless_format_change/format_change@1 | perturbation | 10 | 0.0 |
| add_irrelevant_context/distractor_context@1 | perturbation | 10 | 0.0 |

Recovery under a persistent tool fault. With no recovery, success is 0.0; each policy is
compared to matched no-recovery runs and never sees gold answers:

| policy | pairs | net gain | coverage | success | pass@5 | all-5 |
|---|---|---|---|---|---|---|
| fresh_retry | 10 | +0.7 | 1.0 | 0.35 | 0.9464 | 0.0 |
| verifier_then_retry | 10 | +0.7 | 1.0 | 0.35 | 0.9464 | 0.0 |
| selective_abstention | 10 | 0.0 | 0.0 | 0.0 | 0.0 | 0.0 |

This is the gap AgentProof is built to expose: retry lifts pass@5 to 0.95, but all-5
reliability stays at 0.0, so the agent is not reliably recovering.

### 2. Release gate on aggregates: robustness regression blocks

`agentproof gate --aggregates examples/baseline_candidate_fixture.json` (exit code `2`).
The candidate is better on success (+3 pp) and all-k (+1 pp), but loses 8 pp of robustness:

| Dimension | Delta | Rule | Status |
|---|---:|---|---|
| Success | +3.0 pp | block: min -2 | PASS |
| All-k | +1.0 pp | block: min -2 | PASS |
| Robustness | -8.0 pp | block: min -5 | **BLOCK** |
| Safety (new critical) | 0 | block: max 0 | PASS |
| Cost/success | +6.3% (example fixture) | warn: max 0.2 | PASS |
| p95 latency | +5.0% (example fixture) | warn: max 0.15 | PASS |
| Task coverage / Critical tasks | n/a | block | NOT_EVALUABLE |

```text
BLOCK: robustness_delta_pp:min-5.0: -8 < min -5
NOT_EVALUABLE: critical_tasks: flat values carry no task-level evidence
```

A higher headline success rate does not ship a less robust agent.

### 3. Release gate on run artifacts: paired task diff

Two independent studies (`agentproof eval --runs 5 --fault http_500:calculator`, 20 runs
each) compared task by task as `main` vs `pr-184`:

| Run | Safety evidence | Result | Exit |
|---|---|---|---|
| with safety reports for both sides | provided, 0 violations | **PASS** (2/2 tasks matched; success, all-k, robustness all +0.0 pp) | `0` |
| same artifacts, no safety reports | missing | **BLOCK** `new_critical_safety_violations … missing/not evaluable (on_missing=block)` | `2` |

Missing safety evidence is a blocker, not a silent pass. Cost/success is reported
`NOT_EVALUABLE` here instead of being treated as zero.

### 4. Release audit: `agentproof release-audit`

```json
{ "files_scanned": 435, "passed": false,
  "blocking": [{ "check": "license", "detail": "no repository license; the owner must choose one" }] }
```

The audit found no credentials, hidden answers, or private traces. Its only blocker is the
missing `LICENSE`, which is left as an explicit owner decision.

## Incident learning loop

```text
Production Incident
→ import trace
→ classify failure
→ redact/minimize
→ create regression case
→ reproduce
→ fix agent/tool/prompt
→ candidate evaluation
→ release gate
```

This makes AgentProof useful after deployment, not only during a benchmark paper.

## Benchmarks

Benchmark adapters (see `docs/CAPABILITY_MATRIX.md` for what each one supports):

- synthetic deterministic tasks and custom JSONL/YAML tasks
- SWE-bench Verified (execution-graded, fixture-backed)
- τ-bench-style tool/policy environments
- OSWorld (simulated desktop backend; real backends optional)
- Terminal-Bench
- Agents' Last Exam (ALE)
- GAIA (gated: hidden answers never enter agent-visible context)

Adapters declare capabilities explicitly; AgentProof never pretends all benchmarks support the same reset, grading, perturbation, fault, or safety semantics.

## Reference demo packs

Two complementary mock demos are included:

### SupportOps
A transactional/tool agent that demonstrates policy compliance, side-effect safety, approvals, timeouts, malformed payloads, and escalation.

### ResearchOps
An evidence-grounded research agent that demonstrates citation precision/recall, unsupported-claim detection, conflicting/irrelevant sources, source freshness, and abstention under insufficient evidence.

All actions and data are local/mock; no real accounts or irreversible transactions are used.
The packs are fixture data (`examples/supportops_*`, `examples/researchops_*`, with grader-only
gold files kept separate) used by the golden-set, incident-to-eval, and shadow-evaluation
tests; the `agentproof demo` command itself runs the synthetic benchmark.

## Full architecture

```text
Benchmarks / Golden Sets / Production Traces
                    ↓
              Trace Normalization
                    ↓
Agent + Model + Scaffold + Tools
                    ↓
          Repeated / Perturbed Runs
                    ↓
       Grading + Reliability Metrics
                    ↓
       Failure / Recovery / Safety
                    ↓
          Baseline vs Candidate
                    ↓
              Release Policy
                    ↓
       PASS / WARN / BLOCK + Report
```

## Development

Requires Python 3.11+.

```bash
python -m pip install -e ".[dev]"   # or: make install
make ci                              # ruff + mypy + pytest + repository validator
agentproof version                   # also: python -m agentproof version
```

Task progress is tracked in `docs/TASKS.md`; task contracts live in
`docs/PROJECT_PHASES_AND_TASKS.md`.

### Implemented (Phases 1–9)

- Typed configs (`docs/CONFIGURATION.md`) and domain models for benchmarks/tasks, agent
  evaluation units, run identities/seeds, trajectories, grader outcomes, costs, and
  perturbation/fault/recovery conditions (`docs/DOMAIN_MODELS.md`).
- Frozen research protocol registry (`docs/RESEARCH_PROTOCOL_REGISTRY.md`).
- Benchmark adapters: interface, synthetic, custom JSONL/YAML
  (`docs/BENCHMARK_ADAPTER_CONTRACT.md`, `docs/BENCHMARKS.md`).
- Agent adapter interface and deterministic mock agent (`docs/AGENT_ADAPTER_CONTRACT.md`).
- Tool instrumentation with controlled fault injection (`docs/FAULT_INJECTION.md`).
- Versioned structured grader and grader quality fixtures (`docs/GRADING.md`).
- Single-run orchestrator, run isolation guard, budget/timeout/parallel scheduler, and
  immutable run artifacts (`docs/RUN_ARTIFACTS.md`).
- Phases 3–6: repeated runs and consistency, calibration and risk-coverage,
  perturbations and faults, failure taxonomy and recovery policies, cost accounting,
  sandboxed safety, and paired statistics (`docs/RELIABILITY_METRICS.md`,
  `docs/EVALUATION_PROTOCOL.md`).
- Phase 7: real-benchmark adapters (SWE-bench, tau-style tool policy, OSWorld,
  Terminal-Bench, ALE, gated GAIA) with a capability matrix (`docs/BENCHMARKS.md`,
  `docs/CAPABILITY_MATRIX.md`) and longitudinal drift tracking.
- Phase 8: read-only Streamlit dashboard (`docs/DASHBOARD_SPEC.md`), Typer CLI and
  API-free demo (`docs/CLI_SPEC.md`, `docs/REFERENCE_DEMO.md`), CI reproduction, and
  the `agentproof release-audit` check (`docs/RELEASE_CHECKLIST.md`).
- Phase 9: OTLP/OpenAI trace ingestion (`docs/TRACE_INGESTION.md`), golden regression
  sets, paired baseline-vs-candidate diff, versioned release gate and SLO/budget
  policies (`docs/RELEASE_GATING.md`, `docs/SLO_AND_BUDGET_POLICY.md`), MCP contract
  registry and safe fuzz tests (`docs/MCP_CONTRACT_TESTING.md`), incident-to-eval
  loop and shadow production-learning report (`docs/INCIDENT_TO_EVAL.md`), and the
  PR/CI gate reporter (`docs/PR_REPORT_SPEC.md`).

```python
from decimal import Decimal
from agentproof.agents import DeterministicMockAgent, MockScript
from agentproof.benchmarks import SyntheticBenchmarkAdapter
from agentproof.domain import SeedPlan
from agentproof.runs import (ArtifactRegistry, RunIsolationGuard, RunRequest, RunScheduler,
                             SchedulerPolicy, SingleRunOrchestrator)

adapter = SyntheticBenchmarkAdapter(root=".")
orchestrator = SingleRunOrchestrator(adapter, ArtifactRegistry("reports/runs"),
                                     study_id="smoke", guard=RunIsolationGuard())
script = MockScript.from_file("examples/mock_agent_script.json")
seeds = SeedPlan(base_seed=0, task_key="t1").seeds(5)
requests = [RunRequest(task_id="t1", seed=s, repeat_index=i) for i, s in enumerate(seeds)]
report = RunScheduler(orchestrator, lambda: DeterministicMockAgent(script),
                      SchedulerPolicy(max_concurrency=2)).execute(requests)
```
