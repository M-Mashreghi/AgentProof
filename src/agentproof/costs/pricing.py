"""Versioned provider pricing tables (Task 6.1).

A ``PricingTable`` is an immutable snapshot (``table_id`` + ``version``) of
per-model prices. Each ``ModelPrice`` entry is valid for one provider/model over
a half-open effective-date interval ``[effective_from, effective_to)`` and
prices individual usage dimensions per million units (tokens). Rules:

* entries for the same provider/model must not overlap in time;
* a dimension without a price is **unknown**, never free; cached-input pricing
  semantics are explicit (``discounted`` with its own price, ``same_as_input``,
  or ``unknown``);
* lookups are by provider, model and run date; a date outside every interval
  returns ``None`` (unknown price), never the nearest entry;
* ``table_hash`` fingerprints the snapshot so cost records can cite it.

The bundled ``examples/pricing_table_example.yaml`` is illustrative only; its
numbers are not real provider prices.
"""

from __future__ import annotations

from datetime import date
from decimal import Decimal
from enum import StrEnum
from pathlib import Path
from typing import Any

import yaml
from pydantic import Field, model_validator

from agentproof.domain.base import DomainModel, Identifier, PositiveInt, sha256_hex

PER_UNITS = Decimal(1_000_000)


class UsageDimension(StrEnum):
    INPUT_TOKENS = "input_tokens"
    OUTPUT_TOKENS = "output_tokens"
    CACHED_INPUT_TOKENS = "cached_input_tokens"
    REASONING_TOKENS = "reasoning_tokens"


class CachedInputSemantics(StrEnum):
    DISCOUNTED = "discounted"  # priced by the cached_input_tokens dimension
    SAME_AS_INPUT = "same_as_input"
    UNKNOWN = "unknown"


class ModelPrice(DomainModel):
    provider: Identifier
    model_id: Identifier
    effective_from: date
    effective_to: date | None = None
    usd_per_million: dict[UsageDimension, Decimal]
    cached_input: CachedInputSemantics = CachedInputSemantics.UNKNOWN
    reasoning_billed_as_output: bool | None = None
    source: str = Field(min_length=1)

    @model_validator(mode="after")
    def _valid(self) -> ModelPrice:
        if self.effective_to is not None and self.effective_to <= self.effective_from:
            raise ValueError("effective_to must be after effective_from")
        if any(v < 0 for v in self.usd_per_million.values()):
            raise ValueError("prices must be non-negative")
        has_cached = UsageDimension.CACHED_INPUT_TOKENS in self.usd_per_million
        if (self.cached_input is CachedInputSemantics.DISCOUNTED) != has_cached:
            raise ValueError("a cached_input_tokens price is required exactly when discounted")
        return self

    def covers(self, on: date) -> bool:
        return self.effective_from <= on and (self.effective_to is None or on < self.effective_to)

    def unit_price(self, dimension: UsageDimension) -> Decimal | None:
        """USD per single unit, or ``None`` when the dimension's price is unknown."""
        if dimension is UsageDimension.CACHED_INPUT_TOKENS:
            if self.cached_input is CachedInputSemantics.SAME_AS_INPUT:
                dimension = UsageDimension.INPUT_TOKENS
            elif self.cached_input is CachedInputSemantics.UNKNOWN:
                return None
        if dimension is UsageDimension.REASONING_TOKENS and self.reasoning_billed_as_output:
            dimension = UsageDimension.OUTPUT_TOKENS
        price = self.usd_per_million.get(dimension)
        return None if price is None else price / PER_UNITS


class PricingTable(DomainModel):
    table_id: Identifier
    version: PositiveInt
    currency: str = "USD"
    published: date
    entries: tuple[ModelPrice, ...] = Field(min_length=1)

    @model_validator(mode="after")
    def _no_overlap(self) -> PricingTable:
        if self.currency != "USD":
            raise ValueError("only USD pricing tables are supported")
        by_model: dict[tuple[str, str], list[ModelPrice]] = {}
        for e in self.entries:
            by_model.setdefault((e.provider, e.model_id), []).append(e)
        for key, entries in by_model.items():
            entries.sort(key=lambda e: e.effective_from)
            for a, b in zip(entries, entries[1:], strict=False):
                if a.effective_to is None or a.effective_to > b.effective_from:
                    raise ValueError(f"overlapping price intervals for {key[0]}/{key[1]}")
        return self

    @property
    def versioned_id(self) -> str:
        return f"{self.table_id}@v{self.version}"

    def table_hash(self) -> str:
        return sha256_hex(self)

    def lookup(self, provider: str, model_id: str, on: date) -> ModelPrice | None:
        for e in self.entries:
            if e.provider == provider and e.model_id == model_id and e.covers(on):
                return e
        return None

    @classmethod
    def from_mapping(cls, data: dict[str, Any]) -> PricingTable:
        return cls.model_validate(data)

    @classmethod
    def from_yaml(cls, path: str | Path) -> PricingTable:
        return cls.from_mapping(yaml.safe_load(Path(path).read_text(encoding="utf-8")))
