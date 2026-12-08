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
