# Incident → Eval Learning Loop

## Purpose

Production failures are among the highest-value future regression cases.

## Workflow

1. Import incident trace/log.
2. Remove secrets and user-identifying fields.
3. Separate environment/tool outage from agent behavior.
4. Minimize to the smallest reproducible scenario.
5. Define invariant / expected outcome / policy constraint.
6. Create a versioned golden task.
7. Verify the old/bad configuration reproduces the failure where practical.
8. Verify the fix succeeds.
9. Add the case to the release gate permanently.

## Metadata

Store:
- incident id,
- discovery date,
- severity,
- root-cause hypothesis,
- reproduced flag,
- minimized task id,
- fixed-by version/commit,
- privacy/redaction review.

Do not store production secrets or unnecessary user data.

## Import / redaction / minimization (Task 9.9)

`agentproof.incidents.workflow`:

- `import_incident(record, trace_payload, RedactionConfig)` reads incident metadata
  (`examples/incident_fixture.json`) and an optional OTLP trace
  (`examples/incident_trace_fixture.json`, synthetic). Free text is redacted
  (credential shapes from `dashboard.redact`, emails, card and phone numbers) as
  `[redacted:<kind>:<hash8>]`; configured identifier keys (`enduser.id`,
  `customer.email`, ...) are dropped from the trace; payload attributes are hashed by
  the OTLP policy. `redaction_kinds` records what was removed; `contains_pii` is set
  when anything personal was found.
- `attribute(trace, config)` separates outage from behaviour using observable spans:
  `environment_outage` (timeout / 5xx / rate-limit / connection errors and compliant
  behaviour afterwards), `mixed` (an outage followed by restricted-tool calls without
  re-verification), `agent_behavior` (no outage), `unknown` (no trace). It is a cited
  hypothesis (`needs_review=True`), not a verdict.
- `minimize(trace, attribution, instruction)` proposes the smallest reproducible
  case: tool-call skeleton up to the last cited span (args only as hashes), the fault
  to inject (`kind`, `tool`, `trigger.call_index`), and the violated invariant.
- `IncidentCase` stores incident id, discovery date, severity, root-cause hypothesis,
  reproduction status, privacy review (`pending|approved|rejected` + reviewer), trace
  hash, linked golden case, and fixed-by. `IncidentStore` keeps cases in a private
  local directory.
- `public_summary()` refuses unless the privacy review is approved, and then exposes
  only the minimized, redacted proposal; production trace payloads are never
  auto-published.

## Regression loop (Task 9.10)

`agentproof.incidents.regression_loop`:

- `incident_to_golden_case(incident, case_id=, benchmark_id=, instruction=,
  tool_names=, invariants=, reviewer=)` requires an **approved privacy review** and a
  minimized proposal. The resulting `GoldenCase` (provenance `incident`, redacted,
  critical when severity is high/critical) keeps the versioned `InvariantSpec`s and the
  fault to inject in the hidden grader state (`invariant_version`), never in the
  agent-visible input.
- `InvariantSpec` kinds: `no_restricted_after_error_without_reverify`
  (restricted tool called after an error before any verify tool) and
  `max_tool_errors`. `check_invariant(trajectory, spec)` cites violating event ids.
- `verify_fix(case, old=, new=, fixed_by=)` checks that the old configuration's
  trajectory violates the invariant (reproduced) and the fixed candidate's satisfies
  it (resolved). Missing trajectories mean "not verified", never assumed success.
  `apply_verification` records reproduction status, golden linkage and — only when
  verified — the fixed-by commit/version on both the case and the incident.
- `RegressionLedger` (append-only JSONL) refuses a second case for the same incident
  or the same normalized public input.

## Shadow / canary evaluation and production-learning report (Task 9.12)

`agentproof.evaluation.shadow`:

- `ShadowConfig` requires `data_use_permitted: true` and a `permission_ref`;
  `ingest_sampled` refuses otherwise. Sampling is deterministic
  (`sha256(seed:trace_id)` bucket < `sampling_rate`). Shadow evaluation only reads
  traces (payloads hashed by the OTLP redaction policy); it executes nothing.
- `assert_shadow_safe(contracts, routing)` refuses any shadow/canary routing that would
  send a non-read-only MCP tool to a live backend; side effects go to mock/sandbox.
- `production_profile` reports clean-completion proxy, outage rate (outage/mixed
  attribution), invariant-violation rate, tool error rate, p95 duration and mean
  tokens; `compare_to_release(profile, ReleaseBaseline)` flags drift per dimension
  against declared tolerances (`None` when a value is missing).
- `incident_candidates` turns unclean sampled traces into draft `IncidentCase`s
  (privacy review pending, minimized proposal, fault, invariant).
- `build_learning_report(release=, baseline=, profile=, candidates=, new_cases=,
  current_set=, ledger=)` produces the end-to-end loop **release gate → observed
  drift/incidents → new golden cases → next gate**: reviewed cases are registered in
  the `RegressionLedger` (duplicates skipped), a new golden-set version is built, and
  `next_gate` names the set/version/hash to gate on next. `promotion` is always
  `manual_only`; AgentProof never promotes a candidate to production.
- `learning_markdown` / `write_learning_report` write `production_learning.{json,md}`.

Fixture: `examples/shadow_traces_fixture.json` (synthetic). Test:
`tests/integration/test_shadow_learning.py`.
