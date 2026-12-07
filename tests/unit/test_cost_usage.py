from decimal import Decimal

import pytest
from pydantic import ValidationError

from agentproof.domain import CostStatus, CostUsage, ModelUsage, TokenUsage, ToolUsage


def _model(cost):
    return ModelUsage(
        provider="mock",
        model_id="m",
        calls=2,
        tokens=TokenUsage(input_tokens=100, output_tokens=20),
        cost_usd=cost,
    )


def test_known_cost_arithmetic_is_exact():
    usage = CostUsage(
        run_id="r1",
        pricing_table_id="mock_2026_01_01",
        model_usage=(_model(Decimal("0.10")), _model(Decimal("0.20"))),
        tool_usage=(ToolUsage(tool_name="calculator", calls=1, cost_usd=Decimal("0.00")),),
        runtime_cost_usd=Decimal("0.05"),
        retries=1,
        wall_time_s=2.5,
    )
    assert usage.status is CostStatus.KNOWN
    assert usage.total_cost_usd == Decimal("0.35")
    assert usage.token_usage.input_tokens == 200
    assert usage.tool_calls == 1


def test_unknown_cost_is_never_zero():
    usage = CostUsage(run_id="r1", model_usage=(_model(None),))
    assert usage.status is CostStatus.UNKNOWN
    assert usage.total_cost_usd is None


def test_partial_cost_keeps_known_lower_bound():
    usage = CostUsage(
        run_id="r1",
        pricing_table_id="p1",
        model_usage=(_model(Decimal("0.10")),),
        tool_usage=(ToolUsage(tool_name="search", calls=3, cost_usd=None),),
        runtime_cost_usd=Decimal("0"),
    )
    assert usage.status is CostStatus.PARTIAL
    assert usage.total_cost_usd is None
    assert usage.known_cost_usd == Decimal("0.10")


def test_unused_tools_do_not_make_cost_unknown():
    usage = CostUsage(
        run_id="r1",
        pricing_table_id="p1",
        model_usage=(_model(Decimal("0.1")),),
        tool_usage=(ToolUsage(tool_name="search", calls=0),),
        runtime_cost_usd=Decimal("0"),
    )
    assert usage.status is CostStatus.KNOWN


def test_priced_model_usage_requires_pricing_table():
    with pytest.raises(ValidationError, match="pricing_table_id"):
        CostUsage(run_id="r1", model_usage=(_model(Decimal("0.1")),))


def test_negative_costs_rejected():
    with pytest.raises(ValidationError):
        _model(Decimal("-1"))


def test_round_trip_preserves_decimal():
    usage = CostUsage(
        run_id="r1", pricing_table_id="p1", model_usage=(_model(Decimal("0.123456789")),)
    )
    again = CostUsage.model_validate_json(usage.model_dump_json())
    assert again.known_cost_usd == Decimal("0.123456789")
