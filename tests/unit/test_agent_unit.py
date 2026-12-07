from pathlib import Path

import pytest
from pydantic import ValidationError

from agentproof.config import load_config
from agentproof.domain import AgentEvaluationUnit
from agentproof.domain.agent_unit import MemoryComponent

ROOT = Path(__file__).resolve().parents[2]


def _unit(**overrides):
    base = dict(
        agent_id="a",
        agent_version=1,
        model={"provider": "mock", "model_id": "m"},
        scaffold={"name": "s", "version": 1},
    )
    base.update(overrides)
    return AgentEvaluationUnit.model_validate(base)


def test_hash_is_canonical_and_order_independent():
    a = _unit(model={"provider": "mock", "model_id": "m"})
    b = AgentEvaluationUnit.model_validate(
        {"scaffold": {"version": 1, "name": "s"}, "model": {"model_id": "m", "provider": "mock"},
         "agent_version": 1, "agent_id": "a"}
    )
    assert a.unit_hash() == b.unit_hash()


@pytest.mark.parametrize(
    "overrides,component",
    [
        ({"model": {"provider": "mock", "model_id": "m2"}}, "model"),
        ({"scaffold": {"name": "s", "version": 2}}, "scaffold"),
        ({"system_prompt": {"prompt_id": "p", "version": 1}}, "system_prompt"),
        ({"tools": {"tool_names": ["calc"]}}, "tools"),
        ({"reasoning": {"effort": "high"}}, "reasoning"),
        ({"recovery_policy_id": "retry_once"}, "recovery_policy_id"),
    ],
)
def test_each_component_change_is_isolated(overrides, component):
    base, changed = _unit(), _unit(**overrides)
    assert base.unit_hash() != changed.unit_hash()
    assert base.diff(changed) == [component]


def test_cross_run_memory_rejected():
    with pytest.raises(ValidationError, match="independent"):
        MemoryComponent(cross_run_memory=True)


def test_from_agent_config_keeps_components_separate():
    loaded = load_config(ROOT / "configs/agents/example_agent.yaml", root=ROOT)
    unit = AgentEvaluationUnit.from_agent_config(
        loaded.config, tool_names=("calculator", "customer_lookup"), tool_schema_sha256="0" * 64
    )
    assert unit.model.provider == "mock"
    assert unit.model.provider_nondeterministic is False
    assert unit.scaffold.name == "basic_tool_agent"
    assert unit.tools.tool_names == ("calculator", "customer_lookup")
    assert unit.memory.cross_run_memory is False
    assert unit.confidence_channel == "self_reported"
    again = AgentEvaluationUnit.from_agent_config(
        loaded.config, tool_names=("calculator", "customer_lookup"), tool_schema_sha256="0" * 64
    )
    assert unit.unit_hash() == again.unit_hash()
