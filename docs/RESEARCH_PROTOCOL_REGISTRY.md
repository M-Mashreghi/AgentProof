# Research Protocol Registry

Implemented in `src/agentproof/evaluation/protocol.py` (Task 1.11).

A `ResearchProtocol` freezes a study before any run: hypotheses (statement, primary
metric, direction, alpha), registered metrics (from `KNOWN_METRICS`, see
`docs/RELIABILITY_METRICS.md`), runs per task, budget, perturbation/fault/recovery
condition ids, planned comparisons, config canonical hashes, and status
(`exploratory` or `confirmatory`).

Rules:

- Confirmatory studies need at least one hypothesis, each with a registered primary
  metric and pre-registered alpha; their analyses may not use unregistered metrics
  (`check_analysis_metrics`). Exploratory analyses may, but extras are reported.
- `ProtocolRegistry(root)` stores `<root>/<study_id>/v<n>.json` with the protocol hash.
  Re-registering identical content is a no-op; different content under a frozen
  version is rejected; hand-edited files fail the hash check on load.
- `amend(study_id, reason, **changes)` writes version `n+1` linked to the previous
  version's hash, so every protocol change is recorded with its reason.
- `ResearchProtocol.from_research_study` builds a protocol from a typed research
  config (`docs/CONFIGURATION.md`), copying conditions and config hashes.
