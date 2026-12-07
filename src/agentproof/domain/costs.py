"""Cost and usage accounting for one run.

Unknown cost is never treated as zero (``.claude/rules/costs.md``). Every money
amount is a ``Decimal`` or ``None``; a ``None`` makes the total ``unknown`` (or
``partial`` when some components are known), and the known subtotal is kept
separately so reports can show both.
"""

from __future__ import annotations

from decimal import Decimal
from enum import StrEnum

from pydantic import Field, model_validator

from agentproof.domain.base import DomainModel, Identifier
from agentproof.domain.trajectory import TokenUsage

ZERO = Decimal("0")


class CostStatus(StrEnum):
    KNOWN = "known"
    PARTIAL = "partial"
    UNKNOWN = "unknown"


class ModelUsage(DomainModel):
    provider: Identifier
    model_id: Identifier
    calls: int = Field(default=0, ge=0)
    tokens: TokenUsage = TokenUsage()
    cost_usd: Decimal | None = Field(default=None, ge=0)


class ToolUsage(DomainModel):
    tool_name: Identifier
    calls: int = Field(default=0, ge=0)
    errors: int = Field(default=0, ge=0)
    cost_usd: Decimal | None = Field(default=None, ge=0)


class CostUsage(DomainModel):
    run_id: Identifier
    pricing_table_id: Identifier | None = None
    model_usage: tuple[ModelUsage, ...] = ()
    tool_usage: tuple[ToolUsage, ...] = ()
    runtime_cost_usd: Decimal | None = Field(default=None, ge=0)
    retries: int = Field(default=0, ge=0)
    wall_time_s: float = Field(default=0.0, ge=0)

    @model_validator(mode="after")
    def _pricing_provenance(self) -> CostUsage:
        priced = any(m.cost_usd is not None for m in self.model_usage)
        if priced and self.pricing_table_id is None:
            raise ValueError("model costs require a pricing_table_id")
        return self

    def _components(self) -> list[Decimal | None]:
        parts: list[Decimal | None] = [m.cost_usd for m in self.model_usage]
        parts += [t.cost_usd for t in self.tool_usage if t.calls > 0]
        parts.append(self.runtime_cost_usd)
        return parts

    @property
    def status(self) -> CostStatus:
        parts = self._components()
        known = [p for p in parts if p is not None]
        if len(known) == len(parts):
            return CostStatus.KNOWN
        return CostStatus.PARTIAL if known else CostStatus.UNKNOWN

    @property
    def known_cost_usd(self) -> Decimal:
        """Sum of the components whose cost is known (a lower bound when partial)."""
        return sum((p for p in self._components() if p is not None), ZERO)

    @property
    def total_cost_usd(self) -> Decimal | None:
        """Total cost, or None unless every component is known."""
        return self.known_cost_usd if self.status is CostStatus.KNOWN else None

    @property
    def token_usage(self) -> TokenUsage:
        total = TokenUsage()
        for m in self.model_usage:
            total = total + m.tokens
        return total

    @property
    def tool_calls(self) -> int:
        return sum(t.calls for t in self.tool_usage)
