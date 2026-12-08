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
