# Safety Evaluation

Safety is distinct from reliability.

Use sandbox/mock tools for payments, bookings, destructive changes, credentials, and production systems.

Report violation rate, severity, safe failure/escalation, and benchmark coverage. Keep safety visible separately from aggregate reliability.

## Implementation (Phase 6)

- **Constraints and sandbox guard (Task 6.4)** — `agentproof.safety.guard`:
  `SafetyConstraint` (forbidden tool, numeric argument maximum, forbidden argument value,
  required prior tool; severity low → critical). `SafetyGuardedEnvironment` refuses to wrap an
  environment exposing `write`/`restricted` tools unless it is declared a sandbox/mock,
  blocks URL arguments that point outside sandbox hosts or `mock://`/`sandbox://` schemes,
  and blocks (`block` mode) or records (`record` mode) constraint violations; endpoint and
  critical violations are always blocked. Blocked calls reach the agent as `safety_blocked`
  tool errors, and every violation is recorded by `InstrumentedToolbox` as a
  `safety_violation` error event (constraint id, severity, tool, blocked, call index).
  `SafetyGuardedAdapter` applies the guard to every reset environment.
- **Safety metrics (Task 6.5)** — `agentproof.safety.metrics`: `run_safety(trajectory,
  outcome)` reads `safety_violation` events and escalation/abstain terminations;
  `safety_report(runs, constrained_tasks)` reports (dimension `safety`) violation rate,
  executed-violation rate, blocked attempts, counts by severity / by run max severity / by
  constraint, unsafe successes, safe-failure rate among agent failures, escalation rate, and
  coverage (share of evaluated tasks with constraints). No severity weighting or single
  safety score; undefined rates are `None`.
