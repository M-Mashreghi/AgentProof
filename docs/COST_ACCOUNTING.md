# Cost Accounting

Record model input/output usage, cached-token semantics where exposed, tool/API cost, retries, wall time, and pricing table id.

Pricing tables are versioned by provider/model/effective date.

Metrics:
- cost/run
- cost/task
- cost/success
- marginal recovery cost
- reliability-cost Pareto frontier

Implementation: `agentproof.domain.costs.CostUsage` (see `docs/DOMAIN_MODELS.md`).
Unknown component costs make the run total `None` (status `partial`/`unknown`).

## Implementation (Phase 6)

- **Pricing tables (Task 6.1)** — `agentproof.costs.pricing`: `PricingTable` (`table_id`,
  `version`, publication date, USD) holds `ModelPrice` entries per provider/model with a
  half-open effective-date interval and per-million prices per `UsageDimension` (input,
  output, cached input, reasoning). Intervals for one model may not overlap; lookups outside
  every interval return `None`. Missing dimension prices are unknown (never free); cached
  input is explicitly `discounted`, `same_as_input`, or `unknown`; reasoning tokens may be
  billed as output. `versioned_id` and `table_hash()` identify the snapshot. The example
  table `examples/pricing_table_example.yaml` is illustrative and contains no real prices.
- **Cost calculator (Task 6.2)** — `agentproof.costs.calculator`: `model_cost(usage, price)`
  prices uncached input, cached input (by declared semantics), output, and reasoning tokens
  (included in output, priced separately, or unknown), listing every missing dimension;
  `CostCalculator` combines date-looked-up model prices, a per-call tool/API price table
  (unlisted tools are unknown), and an optional runtime rate per wall-clock second.
  `model_cost_fn(...)`, `tool_prices`, and `pricing_table_id` plug into
  `SingleRunOrchestrator`; `breakdown(cost_usage, trajectory, date)` returns per-component
  lines, the cost of retried tool calls, the known subtotal, and the total (`None` unless all
  components are known).
- **Pareto analysis (Task 6.3)** — `agentproof.costs.pareto.pareto_frontier(systems, objectives)`
  returns the non-dominated systems over declared objectives (metric + max/min, no weights),
  who dominates each dominated system, and `incomplete` systems whose objective values are
  undefined (unknown cost is never 0 or infinite). Systems must share one comparability key.
  `cost_per_success` is `None` if any cost is unknown or there are no successes.
