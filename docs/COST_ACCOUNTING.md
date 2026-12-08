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
