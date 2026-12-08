from datetime import date
from decimal import Decimal
from pathlib import Path

import pytest
from pydantic import ValidationError

from agentproof.costs.pricing import (
    CachedInputSemantics,
    ModelPrice,
    PricingTable,
    UsageDimension,
)

ROOT = Path(__file__).resolve().parents[2]
TABLE = PricingTable.from_yaml(ROOT / "examples/pricing_table_example.yaml")


def test_lookup_by_effective_date():
    old = TABLE.lookup("mock", "synthetic_mock_v1", date(2025, 6, 1))
    new = TABLE.lookup("mock", "synthetic_mock_v1", date(2026, 1, 1))
    assert old.unit_price(UsageDimension.INPUT_TOKENS) == Decimal("0.000001")
    assert new.unit_price(UsageDimension.INPUT_TOKENS) == Decimal("0.0000008")
    assert TABLE.lookup("mock", "synthetic_mock_v1", date(2024, 12, 31)) is None
    assert TABLE.lookup("mock", "other", date(2026, 1, 1)) is None
    assert TABLE.versioned_id == "example_pricing@v1"


def test_dimension_semantics_and_unknowns():
    old = TABLE.lookup("mock", "synthetic_mock_v1", date(2025, 6, 1))
    new = TABLE.lookup("mock", "synthetic_mock_v1", date(2026, 6, 1))
    partial = TABLE.lookup("example", "partial-model", date(2026, 6, 1))
    assert old.unit_price(UsageDimension.CACHED_INPUT_TOKENS) == old.unit_price(
        UsageDimension.INPUT_TOKENS
    )
    assert new.unit_price(UsageDimension.CACHED_INPUT_TOKENS) == Decimal("0.00000008")
    assert new.unit_price(UsageDimension.REASONING_TOKENS) == new.unit_price(
        UsageDimension.OUTPUT_TOKENS
    )
    assert partial.unit_price(UsageDimension.OUTPUT_TOKENS) is None
    assert partial.unit_price(UsageDimension.CACHED_INPUT_TOKENS) is None
    assert partial.unit_price(UsageDimension.REASONING_TOKENS) is None


def entry(start, end=None, **kw):
    return ModelPrice(
        provider="p",
        model_id="m",
        effective_from=start,
        effective_to=end,
        usd_per_million={UsageDimension.INPUT_TOKENS: Decimal(1)},
        source="t",
        **kw,
    )


def test_validation_rules():
    with pytest.raises(ValidationError, match="overlapping"):
        PricingTable(
            table_id="t",
            version=1,
            published=date(2026, 1, 1),
            entries=(entry(date(2025, 1, 1)), entry(date(2025, 6, 1))),
        )
    with pytest.raises(ValidationError, match="after effective_from"):
        entry(date(2025, 1, 1), date(2025, 1, 1))
    with pytest.raises(ValidationError, match="exactly when discounted"):
        entry(date(2025, 1, 1), cached_input=CachedInputSemantics.DISCOUNTED)
    ok = PricingTable(
        table_id="t",
        version=1,
        published=date(2026, 1, 1),
        entries=(entry(date(2025, 1, 1), date(2025, 6, 1)), entry(date(2025, 6, 1))),
    )
    assert ok.lookup("p", "m", date(2025, 6, 1)).effective_from == date(2025, 6, 1)


def test_hash_changes_with_version():
    bumped = TABLE.model_copy(update={"version": 2})
    assert TABLE.table_hash() != bumped.table_hash()
    assert (
        TABLE.table_hash()
        == PricingTable.from_yaml(ROOT / "examples/pricing_table_example.yaml").table_hash()
    )
