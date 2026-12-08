from datetime import date
from decimal import Decimal
from pathlib import Path

import pytest

from agentproof.agents import DeterministicMockAgent, MockScript
from agentproof.benchmarks import SyntheticBenchmarkAdapter
from agentproof.costs.calculator import CostCalculator, model_cost
from agentproof.costs.pricing import PricingTable
from agentproof.domain import CostStatus, TokenUsage
from agentproof.domain.conditions import FaultKind
from agentproof.faults.transport import transport_fault
from agentproof.runs import ArtifactRegistry, RunRequest, SingleRunOrchestrator
from agentproof.trajectories import ManualClock

ROOT = Path(__file__).resolve().parents[2]
TABLE = PricingTable.from_yaml(ROOT / "examples/pricing_table_example.yaml")
D2025, D2026 = date(2025, 6, 1), date(2026, 6, 1)
OLD = TABLE.lookup("mock", "synthetic_mock_v1", D2025)
NEW = TABLE.lookup("mock", "synthetic_mock_v1", D2026)
PARTIAL = TABLE.lookup("example", "partial-model", D2026)


def test_model_cost_arithmetic():
    u = TokenUsage(input_tokens=1_000_000, output_tokens=500_000)
    assert model_cost(u, OLD).amount == Decimal("3.00")
    cached = TokenUsage(input_tokens=1_000_000, output_tokens=0, cached_input_tokens=500_000)
    assert model_cost(cached, NEW).amount == Decimal("0.44")  # 0.5*0.80 + 0.5*0.08
    assert model_cost(cached, OLD).amount == Decimal("1.00")  # cached same as input
    reasoning = TokenUsage(input_tokens=0, output_tokens=10, reasoning_tokens=5)
    assert model_cost(reasoning, NEW).amount == Decimal("0.000032")  # included in output


def test_unknowns_are_explicit():
    assert model_cost(TokenUsage(input_tokens=1), None).missing == ("price_entry",)
    line = model_cost(TokenUsage(input_tokens=10, output_tokens=10), PARTIAL)
    assert line.amount is None and line.missing == ("output_tokens",)
    line = model_cost(TokenUsage(input_tokens=10, cached_input_tokens=5), PARTIAL)
    assert "cached_input_semantics" in line.missing
    line = model_cost(TokenUsage(input_tokens=10, reasoning_tokens=3), PARTIAL)
    assert "reasoning_billing_convention" in line.missing
    with pytest.raises(ValueError, match="exceed"):
        model_cost(TokenUsage(input_tokens=1, cached_input_tokens=2), NEW)


def run_with(calc, tmp_path, faults=()):
    adapter = SyntheticBenchmarkAdapter(root=ROOT)
    orch = SingleRunOrchestrator(
        adapter,
        ArtifactRegistry(tmp_path),
        study_id="cost",
        clock_factory=ManualClock,
        model_cost_fn=calc.model_cost_fn("mock", "synthetic_mock_v1", D2026),
        tool_costs=calc.tool_prices,
        pricing_table_id=calc.pricing_table_id,
        runtime_cost_usd=Decimal("0"),
    )
    script = MockScript.from_file(ROOT / "examples/mock_agent_script.json")
    return orch.run(DeterministicMockAgent(script), RunRequest(task_id="t1", seed=1, faults=faults))


def test_breakdown_matches_run_cost(tmp_path):
    calc = CostCalculator(
        TABLE, tool_prices={"calculator": Decimal("0.001")}, runtime_usd_per_s=Decimal("0.0001")
    )
    fault = transport_fault(FaultKind.HTTP_500)
    record = run_with(calc, tmp_path, (fault,))
    assert record.cost.status is CostStatus.KNOWN
    b = calc.breakdown(record.cost, record.trajectory, D2026)
    assert b.total_usd == record.cost.total_cost_usd
    assert b.pricing_table_id == "example_pricing_v1"
    assert b.retried_tool_calls == record.cost.retries
    assert b.retry_tool_cost_usd == Decimal("0.001") * b.retried_tool_calls
    with_runtime = CostCalculator(
        TABLE,
        tool_prices=calc.tool_prices,
        runtime_usd_per_s=Decimal("0.0001"),
        include_runtime=True,
    ).breakdown(record.cost, record.trajectory, D2026)
    assert with_runtime.total_usd >= b.total_usd


def test_missing_tool_price_makes_total_unknown(tmp_path):
    calc = CostCalculator(TABLE)
    record = run_with(calc, tmp_path)
    b = calc.breakdown(record.cost, record.trajectory, D2026)
    assert b.total_usd is None and "tool:calculator" in b.unknown_components
    assert b.known_subtotal_usd > 0  # model cost still known
    assert record.cost.total_cost_usd is None
    late = CostCalculator(TABLE).breakdown(record.cost, record.trajectory, date(2024, 1, 1))
    assert "model:mock/synthetic_mock_v1" in late.unknown_components
