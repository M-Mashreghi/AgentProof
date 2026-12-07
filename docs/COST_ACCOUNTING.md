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
