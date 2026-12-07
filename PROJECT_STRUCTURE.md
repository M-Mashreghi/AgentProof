# AgentProof — Project Structure

```text
AgentProof/
├── README.md
├── CLAUDE.md
├── PROJECT_STRUCTURE.md
├── pyproject.toml
├── Makefile
├── .env.example
├── .gitignore
├── .claude/rules/
├── docs/
├── configs/
│   ├── benchmarks/
│   ├── agents/
│   ├── reliability/
│   ├── perturbations/
│   ├── faults/
│   ├── recovery/
│   └── research/
├── examples/
├── src/agentproof/
│   ├── config/          # typed YAML config loader + provenance
│   ├── domain/          # typed benchmark/task/run/trajectory/grading/cost models
│   ├── benchmarks/
│   ├── agents/
│   ├── runs/            # immutable run artifact registry
│   ├── trajectories/
│   ├── reliability/
│   ├── perturbations/
│   ├── faults/
│   ├── grading/         # versioned exact/structured graders + quality fixtures
│   ├── recovery/
│   ├── costs/
│   ├── evaluation/      # frozen research protocol registry
│   ├── reporting/
│   ├── dashboard/
│   └── workflow/        # per-task git workflow guards
├── tests/
├── reports/
├── scripts/
└── .github/workflows/
```

Release governance: `docs/RELEASE_CHECKLIST.md`.
## V2 Production-Oriented Additions

```text
configs/traces/        # OTLP/OpenAI trace profiles
configs/gates/         # release policies
configs/mcp/           # tool contract tests
configs/demo/          # reference sandbox

src/agentproof/trace_ingest/
src/agentproof/gates/
src/agentproof/mcp/
src/agentproof/incidents/
src/agentproof/golden_sets/

docs/FAST_TRACK_MVP.md
docs/TRACE_INGESTION.md
docs/RELEASE_GATING.md
docs/INCIDENT_TO_EVAL.md
docs/MCP_CONTRACT_TESTING.md
docs/SLO_AND_BUDGET_POLICY.md
docs/REFERENCE_DEMO.md
docs/CLI_SPEC.md
docs/CONFIGURATION.md
docs/DOMAIN_MODELS.md
docs/RESEARCH_PROTOCOL_REGISTRY.md
docs/RUN_ARTIFACTS.md
docs/AGENT_ADAPTER_CONTRACT.md
docs/GRADING.md
docs/PR_REPORT_SPEC.md
```
