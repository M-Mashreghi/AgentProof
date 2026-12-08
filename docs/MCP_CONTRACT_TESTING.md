# MCP Tool Contract Testing

MCP tools are a critical agent dependency and should be tested like APIs.

## Contract checks

- server/tool discovery succeeds,
- expected tool names exist,
- input schema remains compatible,
- output content/schema remains parseable,
- side-effect classification is explicit,
- retry/idempotency policy is declared,
- timeout/error behavior is handled,
- permission/approval requirements are preserved.

## Fuzz/negative tests

Generate invalid or boundary arguments:
- missing required fields,
- wrong enum/type,
- extreme lengths/numbers,
- unknown fields,
- malformed nested objects.

The objective is not to attack third-party systems; tests run only against owned/test MCP servers or local fixtures.

## Release use

A tool-contract regression can block an agent release even if model benchmark accuracy is unchanged.

## Contract registry (Task 9.7)

`agentproof.mcp.contracts`:

- `ToolContract`: name, description, `input_schema` (JSON object schema),
  `output_schema`, `side_effect` (`none|reversible|restricted|irreversible|undeclared`),
  `RetryPolicy` (`idempotent`, `max_retries`, `retry_on`, `idempotency_key_field`;
  non-idempotent tools may only retry with an idempotency key that exists in the
  input schema), `requires_approval` (mandatory for restricted/irreversible tools),
  `permissions`, and the server's `annotations` hints.
- `ServerInfo`: name, version, protocol version, transport (`fixture|stdio|http`),
  `ownership` (`owned|test|third_party`; default `third_party`).
- `declared_registry` / `load_declared` read the team's policy
  (`examples/mcp_tool_contract_fixture.json`); `discovered_registry` /
  `load_discovered` read an MCP `tools/list` result
  (`examples/mcp_tools_list_fixture.json`). Annotation hints never become policy:
  only `readOnlyHint: true` maps to `none`; everything else stays `undeclared` and is
  reported.
- `reconcile(declared, discovered)` keeps discovered schemas with declared policy
  and reports `schema_drift`, `hint_conflict`, `missing_tool`, `undeclared_tool`,
  `side_effect_undeclared`, `retry_policy_undeclared`.
- `ContractRegistry.contract_hash()` (per-tool hashes + server name/version) and
  `write`/`load` snapshots (hash re-verified) support regression comparison.
- `require_active_testing(server)` refuses negative/fuzz testing unless the server is
  `owned` or `test`.

Configuration: `configs/mcp/contract_test.yaml`.

## Regression and safe fuzz tests (Task 9.8)

`agentproof.mcp.regression`:

- `compare_contracts(baseline, candidate)` → `ContractChange`s. **Block:** tool
  removed, new tool with undeclared side effect, new required field, property
  removed, type changed, enum narrowed, bound tightened, unknown fields newly
  rejected, side effect escalated (`none < reversible < restricted < irreversible <
  undeclared`), approval dropped, retry policy dropped, idempotency lost. **Warn:**
  required field relaxed, optional property added, enum widened, output schema
  changed, permissions expanded, server version changed, new declared tool.
- `negative_cases(tool)` derives deterministic calls from the input schema: minimal
  valid call, each required field missing, wrong type per property, value outside
  enum, at/over `maxLength`, 10k-character strings (must not crash), above
  `maximum` / below `minimum`, malformed nested objects, unknown field when
  `additionalProperties: false`.
- `run_contract_tests(registry, client, timeout_s=, baseline=)` first calls
  `require_active_testing` (owned/test servers only; nothing is sent otherwise),
  then checks discovery, valid-call output parseability and output schema, that
  invalid input is rejected with a parseable error (accepting invalid input blocks
  for side-effecting tools), timeout surfacing (blocking unless the declared retry
  policy is safe), and declared retry safety (a repeated call with the same
  idempotency key returns the same result).
- `FixtureMCPServer` is the in-process owned test server (schema validation,
  idempotency cache, simulated latency, regression knobs). `mcp.schema` is a small
  dependency-free JSON-Schema subset validator.
- `ContractTestReport.gate_values()` → `mcp_contract_blocking_failures`,
  `mcp_contract_warnings`; pass them to `evaluate_gate(..., extra_values=...)` with a
  rule such as `{metric: mcp_contract_blocking_failures, severity: block, max: 0}`.
