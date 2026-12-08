# Fault Injection

Fault families:
- timeout
- connection error / HTTP500
- rate limit
- malformed JSON
- missing optional field
- stale response
- delayed response

Every fault records target, trigger, seed, duration, and recovery condition.

Fault must not alter hidden grader truth unless explicitly testing graceful failure.

## Implementation (Task 2.6)

`agentproof.trajectories.tools`:

- `InstrumentedToolbox` wraps an environment as the agent's `ToolInvoker`. Each call logs
  `tool_call`/`tool_result` events with argument/result hashes, latency, error type, and
  retry index (a repeat of the same tool + arguments right after a failure), and
  accumulates per-tool calls, errors, and cost (tools missing from the cost table have
  unknown cost). Optional `max_calls` caps tool calls per run.
- `FaultInjector` fires `FaultCondition`s by per-target call count (`on_call`, `times`;
  target `any_tool` counts all calls) and seed, logging a `fault_injected` event.
  Timeouts/HTTP 500/rate limits return typed errors (timeouts advance the clock),
  delayed responses add latency, malformed JSON returns a `malformed_json` error,
  missing-optional-field drops a seeded field from `optional_output_fields`, stale
  responses replay the previous successful output.
- `fault_conditions_from_config` maps `configs/faults/*.yaml` names to conditions.
- Faults change only what the agent observes; hidden grader state is never touched.
  `EnvironmentFailure` is logged and re-raised so the run is an environment error.

## Transport faults (Task 4.11)

`agentproof.faults.transport`:

- `transport_fault(kind, target=, on_call=, times=, seed=, duration_ms=)` builds timeout /
  HTTP 500 / rate-limit `FaultCondition`s (timeouts default to 1000 ms);
  `transport_arms(...)` returns a matched baseline plus one `StudyCondition` per kind with
  identical target/trigger/seed, for use with `RepeatedRunStudy` (shared tasks and seeds).
- `fault_trace(trajectory)` pairs each `fault_injected` event with the tool result the agent
  observed (typed error, latency). `check_fault_observability(record, faults)` reports
  unrequested faults, wrong kinds, untyped errors, and timeouts shorter than their duration.
- `check_fault_reproducibility(first, second)` requires identical fault traces, outcomes, and
  final outputs for identical requests across executions.
- `GraderSnapshot.take(grader, refs, gold_for)` fingerprints the grader and every gold state;
  `verify_grader_integrity(before, after, records)` raises `FaultIntegrityError` if gold or
  grader changed or fault runs were graded by different graders. Faults remain agent-observed
  conditions; they never become grader or environment errors.

## Payload/delay faults and robustness report (Task 4.12)

- `agentproof.faults.payload`: `payload_fault` / `payload_arms` for malformed JSON (typed
  `malformed_json` error), missing optional field (seeded field dropped), stale response
  (previous successful output replayed), and delayed response (real output after
  `duration_ms`, default 500 ms). `check_fault_observability` also checks malformed-JSON
  typing and delay latency.
- `agentproof.reliability.robustness`: `robustness_report(observations, arm_of, arms)`
  compares every arm with the baseline on matched pairs (task, repeat index, seed). Pairs
  with a grader/environment error on either side are excluded and counted; unmatched runs
  are counted. Per arm: baseline/arm success, `degradation` (uniform mean over tasks of the
  per-task success-rate drop; formula in `RobustnessReport.formula`), relative degradation,
  paired outcome counts, and token/wall-time/cost overhead (cost `None` if any is unknown).
  Arms carry kind and semantic class and are never pooled into one score.
