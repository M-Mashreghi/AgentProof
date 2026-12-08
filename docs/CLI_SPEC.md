# CLI Specification

Target CLI surfaces:

```bash
# Run an evaluation suite
agentproof eval --suite supportops --agent configs/agents/example_agent.yaml --runs 5

# Compare candidate to baseline
agentproof compare --baseline runs/main --candidate runs/pr-184

# Apply release policy
agentproof gate --baseline runs/main --candidate runs/pr-184 --policy configs/gates/pr_gate.yaml

# Ingest external OTLP traces
agentproof trace ingest traces.otlp.json --profile configs/traces/otlp.yaml

# Validate MCP tool contracts against an owned/test server
agentproof mcp check --config configs/mcp/contract_test.yaml

# Turn a reviewed incident into a regression-case proposal
agentproof incident import incident.json

# Build dashboard/report artifacts
agentproof report --evaluation eval_2026_10_23
```

## Exit codes

- `0`: command/evaluation completed; gate did not block.
- `2`: release gate BLOCK.
- `3`: evaluation infrastructure / configuration failure.
- `4`: privacy/benchmark-integrity guard failure.

Exact codes are implementation contracts and must be tested.

## Implemented commands (Task 8.10) — `src/agentproof/cli.py`, `src/agentproof/pipeline.py`

All commands are API-free: they run the deterministic mock agent (an `--agent` config must use
provider `mock`) and write or read immutable artifacts that the dashboard opens directly.

```bash
agentproof eval --benchmark configs/benchmarks/synthetic.yaml --out data/runs --study-id eval \
  --runs 5 --fault http_500:calculator --fault malformed_json [--agent configs/agents/example_agent.yaml]
agentproof robustness --out data/runs --study-id robustness --runs 3   # format + distractor arms
agentproof recovery --out data/runs --study-id recovery --policy retry --policy abstain
agentproof reliability --out data/runs [--study-id eval]               # per-condition JSON
agentproof report --out data/runs --report-dir reports                 # report.json + report.md
agentproof demo --out data/demo --runs 3                               # all of the above
agentproof dashboard --out data/runs                                   # prints the streamlit command
```

- Faults are `kind[:target]` with transport kinds (`timeout`, `http_500`, `rate_limit`, …) or
  payload kinds (`malformed_json`, `missing_optional_field`, …).
- Recovery policies: `retry`, `replan`, `verifier`, `abstain`, each matched to no-recovery base
  runs under a persistent fault.
- Reports list every dimension separately (capability, consistency, economics, robustness,
  recovery, safety, cost) and never a single aggregate score.
- `demo` refuses a non-empty output directory, and also writes a drift-registry snapshot.
- Exit codes: `0` success; `3` configuration/infrastructure failure (unknown config, fault kind,
  policy, non-mock provider); `4` artifact-integrity failure (tampered or incomplete runs).
  `2` stays reserved for release-gate BLOCK (Phase 9).

## `agentproof release-audit` (Task 8.12)

`agentproof release-audit [--root .]` scans tracked files for credentials, hidden
answers, private data/traces, missing license, unlisted screenshots, unmarked
percentage claims, and version drift. Prints JSON (`passed`, `blocking`, `warnings`);
exit `0` when nothing blocks, `4` (integrity) otherwise. See `docs/RELEASE_CHECKLIST.md`.

## `agentproof gate` (Task 9.11)

```bash
# aggregate snapshot (no task-level evidence)
agentproof gate --aggregates examples/baseline_candidate_fixture.json \
  --policy configs/gates/pr_gate.yaml --report-dir reports/gate

# immutable artifact roots (paired task diff)
agentproof gate --baseline-artifacts data/runs/main --candidate-artifacts data/runs/pr \
  --study-id eval --critical-task support_2 \
  --baseline-safety safety_main.json --candidate-safety safety_pr.json \
  --candidate pr-184 --baseline main@abc123 --suite supportops-critical --github
```

Writes `release_gate.json` (machine-readable) and `release_gate.md` (PR summary).
Exit `0` PASS/WARN, `2` BLOCK (configured blocking rule → candidate regression),
`3` evaluation/infrastructure failure or NOT_EVALUABLE (use
`--allow-not-evaluable` to report it without failing). `--github` writes
`$GITHUB_STEP_SUMMARY`, `$GITHUB_OUTPUT` (`status`, `exit_code`, `blocking_count`,
`evaluation_failure`, `policy_hash`) and prints `::error`/`::warning` annotations; it
makes no API calls.
