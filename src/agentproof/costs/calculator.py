"""Model / tool / runtime cost calculator (Task 6.2).

``model_cost(usage, price)`` prices one ``TokenUsage`` with a ``ModelPrice``:

* uncached input = ``input_tokens - cached_input_tokens`` at the input price;
  cached input at the cached price (``same_as_input`` or ``discounted``); if
  cached tokens are reported but the cached semantics are unknown, the cost is
  unknown;
* output tokens at the output price;
* reasoning tokens: included in output when ``reasoning_billed_as_output`` is
  true; priced separately when false; unknown when the convention is unknown and
  reasoning tokens were reported.

Any needed dimension without a price makes the result unknown (``amount=None``)
and is listed in ``missing``. ``CostCalculator`` combines model prices from a
``PricingTable`` (looked up by provider, model and run date), a tool/API price
table (per call; a tool missing from the table is unknown), and an optional
runtime rate per wall-clock second. ``breakdown`` returns every component, the
cost of retried tool calls, the known subtotal and the total (``None`` unless
every component is known), with the pricing table's versioned id.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping
from datetime import date
from decimal import Decimal

from agentproof.costs.pricing import (
    CachedInputSemantics,
    ModelPrice,
    PricingTable,
    UsageDimension,
)
from agentproof.domain.base import DomainModel
from agentproof.domain.costs import CostUsage
from agentproof.domain.trajectory import EventType, RunTrajectory, TokenUsage

ZERO = Decimal(0)
CostLineFn = Callable[[TokenUsage], Decimal | None]


class CostLine(DomainModel):
    component: str
    amount: Decimal | None
    missing: tuple[str, ...] = ()


def model_cost(usage: TokenUsage, price: ModelPrice | None) -> CostLine:
    if price is None:
        return CostLine(component="model", amount=None, missing=("price_entry",))
    missing: list[str] = []
    total = ZERO

    def charge(tokens: int, dimension: UsageDimension) -> None:
        nonlocal total
        if tokens == 0:
            return
        unit = price.unit_price(dimension)
        if unit is None:
            missing.append(dimension.value)
        else:
            total += unit * tokens

    cached = usage.cached_input_tokens or 0
    if cached > usage.input_tokens:
        raise ValueError("cached_input_tokens exceed input_tokens")
    charge(usage.input_tokens - cached, UsageDimension.INPUT_TOKENS)
    if cached and price.cached_input is CachedInputSemantics.UNKNOWN:
        missing.append("cached_input_semantics")
    else:
        charge(cached, UsageDimension.CACHED_INPUT_TOKENS)
    charge(usage.output_tokens, UsageDimension.OUTPUT_TOKENS)
    reasoning = usage.reasoning_tokens or 0
    if reasoning:
        if price.reasoning_billed_as_output is None:
            missing.append("reasoning_billing_convention")
        elif price.reasoning_billed_as_output is False:
            charge(reasoning, UsageDimension.REASONING_TOKENS)
    return CostLine(component="model", amount=None if missing else total, missing=tuple(missing))


class CostBreakdown(DomainModel):
    run_id: str
    pricing_table_id: str | None
    lines: tuple[CostLine, ...]
    retry_tool_cost_usd: Decimal | None
    retried_tool_calls: int
    known_subtotal_usd: Decimal
    total_usd: Decimal | None

    @property
    def unknown_components(self) -> tuple[str, ...]:
        return tuple(line.component for line in self.lines if line.amount is None)


class CostCalculator:
    def __init__(
        self,
        pricing: PricingTable,
        *,
        tool_prices: Mapping[str, Decimal | None] | None = None,
        runtime_usd_per_s: Decimal | None = None,
        include_runtime: bool = False,
    ) -> None:
        self.pricing = pricing
        self.tool_prices = dict(tool_prices or {})
        self.runtime_usd_per_s = runtime_usd_per_s
        self.include_runtime = include_runtime

    @property
    def pricing_table_id(self) -> str:
        """Identifier-safe id for ``CostUsage.pricing_table_id``."""
        return f"{self.pricing.table_id}_v{self.pricing.version}"

    def model_cost_fn(self, provider: str, model_id: str, on: date) -> CostLineFn:
        price = self.pricing.lookup(provider, model_id, on)

        def fn(usage: TokenUsage) -> Decimal | None:
            return model_cost(usage, price).amount

        return fn

    def tool_cost(self, tool_name: str, calls: int) -> CostLine:
        if calls == 0:
            return CostLine(component=f"tool:{tool_name}", amount=ZERO)
        unit = self.tool_prices.get(tool_name)
        if unit is None:
            return CostLine(component=f"tool:{tool_name}", amount=None, missing=("tool_price",))
        return CostLine(component=f"tool:{tool_name}", amount=unit * calls)

    def runtime_cost(self, wall_time_s: float) -> CostLine:
        if self.runtime_usd_per_s is None:
            return CostLine(component="runtime", amount=None, missing=("runtime_rate",))
        return CostLine(
            component="runtime",
            amount=self.runtime_usd_per_s * Decimal(str(round(wall_time_s, 6))),
        )

    def breakdown(
        self, usage: CostUsage, trajectory: RunTrajectory | None, on: date
    ) -> CostBreakdown:
        lines: list[CostLine] = []
        for m in usage.model_usage:
            line = model_cost(m.tokens, self.pricing.lookup(m.provider, m.model_id, on))
            lines.append(line.model_copy(update={"component": f"model:{m.provider}/{m.model_id}"}))
        for t in usage.tool_usage:
            lines.append(self.tool_cost(t.tool_name, t.calls))
        if self.include_runtime:
            lines.append(self.runtime_cost(usage.wall_time_s))
        retried: dict[str, int] = {}
        if trajectory is not None:
            for e in trajectory.events:
                if e.event_type is EventType.TOOL_CALL and e.retry_index > 0 and e.tool_name:
                    retried[e.tool_name] = retried.get(e.tool_name, 0) + 1
        retry_lines = [self.tool_cost(name, n) for name, n in sorted(retried.items())]
        retry_cost = (
            sum((r.amount for r in retry_lines if r.amount is not None), ZERO)
            if all(r.amount is not None for r in retry_lines)
            else None
        )
        known = sum((line.amount for line in lines if line.amount is not None), ZERO)
        complete = all(line.amount is not None for line in lines)
        return CostBreakdown(
            run_id=usage.run_id,
            pricing_table_id=self.pricing_table_id,
            lines=tuple(lines),
            retry_tool_cost_usd=retry_cost,
            retried_tool_calls=sum(retried.values()),
            known_subtotal_usd=known,
            total_usd=known if complete else None,
        )
