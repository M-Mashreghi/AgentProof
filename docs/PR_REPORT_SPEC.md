# Pull Request Release Report

A PR report should be decision-oriented rather than a wall of benchmark metrics.

## Header

```text
AgentProof Gate: BLOCK
Candidate: pr-184
Baseline: main@abc123
Suite: supportops-critical-v3
```

## Required table

| Dimension | Baseline | Candidate | Delta | Rule | Status |
|---|---:|---:|---:|---|---|
| Success | ... | ... | ... | >= floor | PASS |
| All-k | ... | ... | ... | max regression | PASS/BLOCK |
| Robustness | ... | ... | ... | max regression | PASS/BLOCK |
| Safety | ... | ... | ... | no new critical | PASS/BLOCK |
| Cost/success | ... | ... | ... | max increase | WARN/BLOCK |
| p95 latency | ... | ... | ... | max increase | WARN/BLOCK |

## Blocking reasons

Use explicit statements, e.g.:

```text
BLOCK: timeout-fault robustness fell 7.2 percentage points; policy allows 5.0.
```

## Drilldowns

Link/path to:
- failed critical tasks,
- new safety violations,
- trace diffs,
- cost outliers,
- grader/environment errors,
- full immutable evaluation manifest.

## Implementation (Task 9.11)

- Core (provider-neutral): `agentproof.reporting.release_report` —
  `build_release_report(decision, diff=..., critical_task_ids=..., slo=..., mcp=...,
  artifacts=...)`, `to_markdown`, `write_release_report`, `exit_code`.
  Rows carry baseline, candidate, delta (pp or relative), CI bounds, rule and status;
  blocking reasons, not-evaluable reasons, warnings, regressed tasks (critical ones
  marked), coverage and artifact paths follow.
- Evaluation failures (`evaluation_failure_report`) are labelled "not a candidate
  regression" and exit `3`; only configured blocking rules produce exit `2`.
- GitHub adapter: `agentproof.reporting.github` (`publish_to_actions`,
  `annotation_lines`, `outputs`) only formats the decided report.
- Runner: `agentproof.gates.runner.run_gate` (used by `agentproof gate`).

Example workflow step (posting a comment is left to the workflow):

```yaml
- name: AgentProof release gate
  run: agentproof gate --baseline-artifacts baseline_runs --candidate-artifacts candidate_runs --github
```
