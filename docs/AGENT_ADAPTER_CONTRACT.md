# Agent Adapter Contract

Implemented in `src/agentproof/agents/base.py` (Task 2.4).

An `AgentAdapter` wraps one `AgentEvaluationUnit` (see `docs/DOMAIN_MODELS.md`), which
keeps model, scaffold, system prompt, tools, memory, and reasoning separate.

Hooks:

- `evaluation_unit()` — canonical hashed identity of the agent.
- `capabilities()` — explicit `AgentCapability` set: `tool_use`, `self_confidence`,
  `trajectory_capture`, `abstention`.
- `setup(context)` / `teardown()` — per-run; must not carry state between runs.
- `run(context, tools, recorder)` — gets only the `AgentRunContext` (run id, seed, repeat
  index, `PublicTaskContext`, tool specs), a `ToolInvoker` that returns `ToolResult`
  (output or typed error, never an exception), and a `TrajectoryRecorder` for observable
  model calls, actions, errors, and confidence.
- `confidence(context, result)` — typed `ConfidenceReport` for the run.

`run_agent()` executes setup → run → confidence → teardown (teardown always runs) and
enforces the contract: confidence requires `self_confidence` and must use the channel
declared in the evaluation unit; abstaining requires `abstention`.

`TrajectoryRecorder` assigns contiguous indices and clock timestamps as events happen;
`ManualClock` makes timing deterministic in tests and fixtures, `SystemClock` is used
for live runs.
