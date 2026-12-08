# Trajectory Contract

RunTrajectory:
run_id, task_id, started_at, ended_at, agent_version, events[], final_output, confidence, grader_result, cost_summary.

Event:
event_index, timestamp, event_type, model_call_id, tool_name, args/result hashes, action_type, error_type, retry_index, token_usage, latency.

Normalize observable categories only; never expose hidden chain-of-thought.

## Normalized action vocabulary (Task 3.6)

`agentproof.trajectories.vocabulary` (version `v1`) maps observable events to actions:
`model`, `plan`, `tool:<name>`, `tool_error`, `retry`, `verify`, `replan`, `abstain`,
`escalate`, `final`, `error`, `fault` (successful tool results and confidence reports
are not actions). External framework span kinds map through versioned alias tables
(`otel_genai`, `openai_agents`); unknown kinds become `other` and are never guessed.
