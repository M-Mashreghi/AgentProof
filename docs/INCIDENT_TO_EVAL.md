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
