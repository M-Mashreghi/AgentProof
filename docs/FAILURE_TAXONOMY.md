# Failure Taxonomy

Categories:
- planning
- incorrect tool selection
- tool argument error
- tool/environment execution error
- state tracking
- grounding/retrieval
- reasoning
- verification
- constraint violation
- premature termination
- excessive looping
- hallucinated success
- grader/environment failure
- ambiguous/unknown

Classification cites trajectory event ids. LLM-assisted classification is optional and reviewable.

## Implementation (Phase 5)

- **Failure evidence model (Task 5.1)** — `agentproof.domain.failures` (taxonomy v1):
  `FailureCategory` (the 14 categories above), `CategoryEvidence` (category + cited
  trajectory event ids + short rationale; only `ambiguous_unknown` may cite nothing),
  and `FailureLabel` with a primary category, contributing causes, `LabelSource`
  (rule / LLM-assisted / human, id + version), optional classifier confidence, and
  `ReviewStatus`. Labels carry the full `RunIdentity` plus grader id/version and outcome.
  Grader/environment/ambiguous outcomes may only use `grader_environment_failure` or
  `ambiguous_unknown`; agent categories only explain `agent_failure`; successful runs get
  no label; human labels must carry a review decision. `check_evidence(trajectory)` rejects
  citations of events that do not exist.
- **Rule-based diagnostics (Task 5.2)** — `agentproof.failures.rules` (rules v1):
  `find_patterns(trajectory)` returns cited `RuleFinding`s for tool errors (execution /
  argument / unknown tool), timeouts, repeated failed actions, loops (Task 3.9 flags), and
  premature finalization (no output, agent crash/contract violation, or finalizing right
  after a failed tool result). `label_failure(identity, trajectory, outcome)` builds a
  rule-sourced `FailureLabel`: primary category by fixed priority (looping, premature
  termination, argument error, tool selection, execution error), the rest as contributing
  causes. Grader/environment/ambiguous outcomes get non-agent categories; an agent failure
  with no matching rule becomes `ambiguous_unknown` with `needs_review`. Rules never read
  gold state.
- **Optional LLM-assisted classifier (Task 5.3)** — `agentproof.failures.assisted`
  (prompt v1). Backends implement `complete(prompt) -> str`; no networked backend ships
  (`ScriptedBackend` is deterministic for tests). `redact_trajectory` keeps only event
  index/type/tool/action/error type/retry index/latency and final-output keys (no values,
  hashes, attributes, or gold). Responses must name taxonomy categories and cite existing
  event ids; invalid responses become `ambiguous_unknown` + `needs_review`. Labels are
  `needs_review` when confidence < `min_confidence` (0.7), the category is high-impact
  (hallucinated success, constraint violation, grader/environment), or the rule label
  disagrees. Prompt and response hashes are recorded; `review_queue` orders flagged cases
  high-impact first, then lowest confidence.
- **Human review / adjudication (Task 5.4)** — `agentproof.failures.review` (schema v1).
  `ReviewLedger` keeps automatic suggestions (rule / LLM labels) separate from human
  `ReviewerDecision`s; human results are new `source=human` labels and never overwrite the
  automatic record or the automatic grader outcome. Items cover failure labels and
  ambiguous/contested grading outcomes. `blinded_view` shows only the task id and redacted
  trajectory (no condition ids, agent-unit hash, or suggestions); the ledger can require
  blinded decisions (default) and a minimum number of independent reviewers (default 2).
  Unanimous decisions become `confirmed`; disagreement requires an adjudicator who is not one
  of the reviewers (`adjudicated`). Agreement rate and all decisions are recorded.
- **Partial-trajectory features (Task 5.5)** — `agentproof.prediction.features` (v1).
  `checkpoint_features(trajectory, checkpoint)` truncates the trajectory at an observable
  checkpoint (first N events, N-th tool result, or events strictly before T seconds) and
  computes error/repeat/retry/loop/elapsed/token/confidence features from visible events
  only; final output, final confidence, end time, and total length are never used.
  Confidence features record their channel. `feature_row` adds run/task/condition ids and
  the `eventual_failure` label (`None` for grader/environment errors).
- **Offline failure predictor (Task 5.6)** — `agentproof.prediction.model`
  (`logistic_irls` v1): deterministic L2 logistic regression (pure-Python Newton/IRLS) on
  the causal feature set. `grouped_split` keeps all runs of a task on one side; standardisation
  uses training rows only; `LeakageError` blocks task overlap, mixed checkpoints, mixed
  confidence channels, unknown/non-causal features, and unsupported feature versions;
  unlabelled (non-attempt) rows are dropped. The `FailurePredictor` card records
  checkpoint, train/test tasks, coefficients, and test base rate / AUROC (risk vs. failure) /
  Brier, which stay `None` when undefined.
- **Checkpointed risk (Task 5.7)** — `agentproof.prediction.risk`: `risk_track` scores a run
  at each reached checkpoint with that checkpoint's predictor, from the truncated
  trajectory only (appending future events never changes earlier points).
  `warning_report(tracks, threshold)` gives detection rate, false-alarm rate, and warning
  lead time (seconds and events from the first warning to the run end, mean/median);
  `select_warning_threshold(validation, max_false_alarm)` picks the threshold on validation
  tracks only. Undefined rates are `None`.
