# Confidence & Calibration

Channels:
- self-reported confidence
- external failure predictor
- heuristic confidence

Do not compare them as identical quantities.

Self-reported schema should be standardized, e.g. probability 0–1.

Metrics: Brier, reliability curve, ECE-style diagnostic, AUROC, risk-coverage.

Failure predictor features may include tool errors, repeated actions, plan changes, elapsed time, token/tool usage, and self-confidence. Use leakage-safe task splits.

## Implementation

- **Self-reported confidence protocol (Task 4.1)** — `agentproof.agents.confidence`
  (`self_confidence_v1`): versioned instruction text; `parse_confidence` accepts
  probabilities in [0, 1] or percentage strings and rejects booleans, NaN/inf, and
  out-of-range values without clamping; `extract_confidence` requires the confidence to
  be recorded once, on the expected typed channel, before the run terminates (so it can
  never be produced after grading). Missing confidence stays missing.
- **Brier & calibration (Task 4.2)** — `agentproof.reliability.calibration`: pairs from
  agent attempts on one typed channel (mixed channels are rejected; missing confidence is
  counted); Brier score, equal-width reliability bins (count, mean confidence, success
  rate), ECE-style weighted gap with its bin count, maximum gap, and overconfidence.
- **AUROC (Task 4.3)** — `agentproof.reliability.discrimination.auroc`: exact
  Mann–Whitney AUROC with ties as 1/2; degenerate samples (no samples / no successes /
  no failures) return `None` with an explicit status.
- **Risk–coverage (Task 4.4)** — `agentproof.reliability.selective`: risk–coverage curve,
  AURC, oracle AURC, and E-AURC; abstention thresholds are chosen on a task-disjoint
  validation split (`split_by_task`) for a target risk and evaluated on held-out test runs.
