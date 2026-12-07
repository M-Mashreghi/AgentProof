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
- `isolation_state()` / `state_fingerprint()` / `reset_state()` — expose and drop any
  cross-run state for the run isolation guard (`docs/RUN_ARTIFACTS.md`).

`run_agent()` executes setup → run → confidence → teardown (teardown always runs) and
enforces the contract: confidence requires `self_confidence` and must use the channel
declared in the evaluation unit; abstaining requires `abstention`.

`TrajectoryRecorder` assigns contiguous indices and clock timestamps as events happen;
`ManualClock` makes timing deterministic in tests and fixtures, `SystemClock` is used
for live runs.

## Deterministic mock agent (Task 2.5)

`agentproof.agents.mock.DeterministicMockAgent` runs a JSON script
(`examples/mock_agent_script.json`, model `MockScript`):

- per task, `success`/`failure` branches and a `success_probability`; the branch is drawn
  with `random.Random(seed)`, so equal seeds reproduce runs and repeat seeds give
  independent draws;
- branches script tool calls, final output, self-reported confidence, and status
  (`completed`, `abstained`, `gave_up`); unknown tasks use the `default` branch;
- final outputs use `$step:N[.field]` placeholders resolved from tool results, so the
  script holds no gold answers;
- failed tool calls are retried up to `max_tool_retries` (retry events), then the agent
  gives up with `error_confidence`;
- no state survives between runs.
