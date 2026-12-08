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
- **Retry / replan (Task 5.9)** — `agentproof.recovery.retry`: `RetryPolicy` (fresh retry)
  and `ReplanPolicy` (fresh attempt with guidance) share `RetryTriggers` (incomplete attempt,
  listed tool error types, listed rule-diagnostic categories, optional typed-confidence or
  risk thresholds). Replan guidance summarises only tool names, error types, diagnostic
  categories, and incomplete-attempt counts — never earlier outputs or gold.
  `agentproof.recovery.runner.RecoveryRunner` runs the first attempt like the base condition,
  then fresh attempts (new agent, derived seed) while the policy asks for them, capped by
  `max_interventions`. Faults are transient by default (first attempt only;
  `faults_on_retry=True` keeps them). Attempts are graded as usual but grades never reach the
  policy; the episode outcome is the accepted attempt's grade. `RecoveryEpisode` records each
  decision, total tokens/latency/tool calls/cost (`None` if any cost unknown) and overhead
  vs. the first attempt. Orchestrator attempts write a `recovery` artifact (attempt index,
  policy, guidance, whether faults were injected); guidance reaches the agent as
  `metadata.recovery_guidance`.
- **Verifier-then-retry (Task 5.10)** — `agentproof.recovery.verifier`: `Verifier.verify`
  runs the gold-free guard and checks allowed evidence only. `RuleVerifier` (v1) rejects
  attempts without a completed final output, missing agent-visible `metadata.output_keys`,
  finalizing after an unresolved tool error, or (optionally) low typed confidence.
  `VerifierThenRetryPolicy` accepts verified attempts and retries rejected ones (capped);
  decisions record `verifier_id` / `verifier_passed`. `verifier_quality(episodes, outcomes)`
  is an offline audit after grading (never fed back): true accepts/rejects, false alarms
  (rejected successes), missed failures (accepted failures), false-alarm rate, miss rate, and
  reject precision; grader/environment errors are excluded and undefined rates are `None`.
- **Selective abstention / escalation (Task 5.11)** — `agentproof.recovery.abstention`:
  `SelectiveAbstentionPolicy` withholds an attempt (`abstain`) and `SimulatedEscalationPolicy`
  routes it to a simulated queue (`escalate`; nobody real is contacted and no answer is
  produced) when a gold-free acceptance score — `1 - risk` from a causal predictor, or typed
  confidence of one channel — is below the threshold. `from_validation` freezes the threshold
  from validation runs via `select_threshold` (lowest threshold with validation risk ≤
  target). Attempts without the signal are accepted and counted `unscored`.
  `selective_report` gives coverage, selective risk, no-abstention risk, abstained/escalated
  counts, and simulated escalation cost (`None` without a unit cost); grader/environment
  errors are excluded.
- **Matched recovery experiment (Task 5.12)** — `agentproof.recovery.experiment`:
  `run_matched_recovery` runs each request once without recovery and once per policy on the
  same task, seed, repeat, perturbation, and faults (the first recovery attempt matches the
  base run). `recovery_metrics` pairs them and reports base/recovery success, recovery
  coverage (withheld answers are not successes), recovered and broken counts, net gain,
  intervention rate, intervention precision (offline, from grades) and unnecessary
  interventions, and mean token/latency/cost overhead vs. base (cost `None` when unknown).
  Non-attempt pairs are excluded and unmatched runs counted.

## Stored episodes (Task 8.7)

`RecoveryRunner(persist_episodes=True)` (default) writes every episode as an immutable artifact
(`episode_<sha256(task, base seed, repeat, recovery id)[:24]>` with key `recovery_episode`) next
to the attempt runs. Episodes contain decisions and guidance produced from allowed evidence only;
they never contain gold answers.
