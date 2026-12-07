from collections.abc import Mapping
from typing import Any

import pytest

from agentproof.benchmarks import (
    AdapterError,
    BenchmarkAdapter,
    Capability,
    Environment,
    RunSubmission,
    ToolSpec,
    UnsupportedCapabilityError,
    check_declared_capabilities,
    create_adapter,
    register_adapter,
)
from agentproof.config.models import BenchmarkCapabilities, BenchmarkConfig
from agentproof.domain import BenchmarkMetadata, PublicTaskContext, TaskRef

REF = TaskRef(benchmark_id="toy", benchmark_version=1, task_id="t1", task_version=1)


class _Env(Environment):
    def tool_specs(self) -> tuple[ToolSpec, ...]:
        return ()

    def call_tool(self, name: str, args: Mapping[str, Any]) -> Any:
        raise ValueError(name)

    def state_snapshot(self) -> dict[str, Any]:
        return {}


class ToyAdapter(BenchmarkAdapter):
    adapter_id = "toy"
    adapter_version = 1
    supported_capabilities = frozenset({Capability.DETERMINISTIC_RESET})

    def __init__(self, config: BenchmarkConfig | None = None) -> None:
        self.config = config

    def benchmark_metadata(self) -> BenchmarkMetadata:
        return BenchmarkMetadata(
            benchmark_id="toy",
            benchmark_version=1,
            adapter_id="toy",
            adapter_version=1,
            grader_id="none",
            grader_version=1,
        )

    def list_tasks(self, split: str = "default") -> list[TaskRef]:
        return [REF]

    def load_task(self, task_id: str) -> TaskRef:
        return REF

    def task_context(self, task_id: str) -> PublicTaskContext:
        return PublicTaskContext(ref=REF, instruction="do it")

    def reset_environment(self, task_id: str, seed: int) -> Environment:
        return _Env()


register_adapter("toy_test")(ToyAdapter)


def _config(**caps: bool) -> BenchmarkConfig:
    return BenchmarkConfig(
        benchmark_id="toy",
        benchmark_version=1,
        adapter="toy_test",
        task_source="t.jsonl",
        capabilities=BenchmarkCapabilities(**caps),
    )


def test_capabilities_match_contract_list():
    assert {c.value for c in Capability} == set(BenchmarkCapabilities.model_fields)


def test_undeclared_capability_fails_clearly():
    adapter = ToyAdapter()
    assert adapter.supports(Capability.DETERMINISTIC_RESET)
    with pytest.raises(UnsupportedCapabilityError, match="exact_grader"):
        adapter.grade(RunSubmission(run_id="r", task=REF, final_output={}))
    with pytest.raises(UnsupportedCapabilityError):
        adapter.require(Capability.FAULT_INJECTION)


def test_config_cannot_claim_unsupported_capabilities():
    check_declared_capabilities(ToyAdapter(), _config(deterministic_reset=True))
    with pytest.raises(UnsupportedCapabilityError, match="fault_injection"):
        check_declared_capabilities(ToyAdapter(), _config(fault_injection=True))
    with pytest.raises(UnsupportedCapabilityError):
        create_adapter(_config(fault_injection=True))


def test_create_adapter_from_registry():
    adapter = create_adapter(_config(deterministic_reset=True))
    assert isinstance(adapter, ToyAdapter) and adapter.config is not None
    with pytest.raises(AdapterError, match="no adapter"):
        create_adapter(_config().model_copy(update={"adapter": "missing"}))


def test_duplicate_registration_rejected():
    class Other(ToyAdapter):
        pass

    with pytest.raises(AdapterError, match="already registered"):
        register_adapter("toy_test")(Other)


def test_environment_state_hash_and_cleanup_default():
    env = ToyAdapter().reset_environment("t1", 0)
    assert len(env.state_hash()) == 64
    ToyAdapter().cleanup()
