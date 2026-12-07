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

Each adapter declares support for reset, exact grading, perturbations, faults, cost, trajectories, safety, and environment snapshots.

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
