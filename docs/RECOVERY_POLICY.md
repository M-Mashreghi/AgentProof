# Recovery Policy

Interventions:
- retry
- replan
- verifier
- rollback
- selective abstention
- simulated human escalation

Compare matched task conditions. Recovery systems receive no gold answers. Report success, false interventions, cost, and latency overhead.

## Implementation (Phase 5)

- **RecoveryPolicy interface (Task 5.8)** — `agentproof.recovery.base`. Policies see a
  `RecoveryEvidence`: the public task context, per-attempt `AttemptEvidence` built from the
  trajectory and the agent's own result (status, final output, typed confidence, tool
  errors, trajectory-only rule categories, optional causal risk, tokens, latency, cost) and
  the interventions used. The grader verdict is deliberately absent. `RecoveryPolicy.decide`
  runs `assert_gold_free` (rejects `HiddenGraderState`, `GraderOutcome`, `BenchmarkTask`
  anywhere and grader-only keys in the task context; raises `GoldAccessError`) and turns
  interventions beyond `max_interventions` into `accept`. Actions: accept, retry, replan,
  verify, rollback, abstain, escalate (simulated). `condition()` yields the typed
  `RecoveryCondition` (gold access always false); `NoRecovery` maps to the `none` condition.
  `attempts_cost` returns `None` when any attempt's cost is unknown.
