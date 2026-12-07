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
