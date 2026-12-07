from collections.abc import Mapping
from pathlib import Path
from typing import Any, ClassVar

import pytest

from agentproof.benchmarks import (
    BenchmarkAdapter,
    Capability,
    CustomTaskAdapter,
    Environment,
    SyntheticBenchmarkAdapter,
    ToolSpec,
    UnsupportedCapabilityError,
    environment_hash,
    verify_environment_reset,
)
from agentproof.config import load_config
from agentproof.domain import BenchmarkMetadata, PublicTaskContext, TaskRef

ROOT = Path(__file__).resolve().parents[2]
REF = TaskRef(benchmark_id="b", benchmark_version=1, task_id="t1", task_version=1)


def _exercise(env):
    env.call_tool("calculator", {"a": 1, "b": 2, "op": "add"})


def test_synthetic_environment_passes_contract():
    adapter = SyntheticBenchmarkAdapter(root=ROOT)
    for seed in (0, 1, 99):
        report = verify_environment_reset(adapter, "t1", seed, _exercise)
        assert report.ok, report.failures()
    assert environment_hash(adapter, "t1", 5) == environment_hash(adapter, "t1", 5)


def test_default_exercise_also_works():
    report = verify_environment_reset(SyntheticBenchmarkAdapter(root=ROOT), "t2", 3)
    assert report.ok, report.failures()


def test_custom_environment_passes_and_has_no_snapshot_capability():
    cfg = load_config(ROOT / "configs/benchmarks/custom_tasks.yaml", root=ROOT).config
    adapter = CustomTaskAdapter(cfg, root=ROOT)
    assert verify_environment_reset(adapter, "t1", 0).ok
    with pytest.raises(UnsupportedCapabilityError):
        environment_hash(adapter, "t1", 0)


class _LeakyEnv(Environment):
    shared_log: ClassVar[list[str]] = []  # bug: class-level state survives resets

    def tool_specs(self):
        return (ToolSpec(name="note"),)

    def call_tool(self, name: str, args: Mapping[str, Any]) -> Any:
        self.shared_log.append(name)

    def state_snapshot(self):
        return {"log": list(self.shared_log)}


class _GoldEnv(_LeakyEnv):
    def __init__(self):
        self.log: list[str] = []

    def call_tool(self, name, args):
        self.log.append(name)

    def state_snapshot(self):
        return {"log": list(self.log), "expected": {"value": 5}}


class _Adapter(BenchmarkAdapter):
    adapter_id = "leaky"
    adapter_version = 1
    supported_capabilities = frozenset({Capability.DETERMINISTIC_RESET})

    def __init__(self, env_cls, reuse=False):
        self.env_cls, self.reuse, self._env = env_cls, reuse, None

    def benchmark_metadata(self):
        return BenchmarkMetadata(
            benchmark_id="b",
            benchmark_version=1,
            adapter_id="leaky",
            adapter_version=1,
            grader_id="g",
            grader_version=1,
        )

    def list_tasks(self, split="default"):
        return [REF]

    def load_task(self, task_id):
        return REF

    def task_context(self, task_id):
        return PublicTaskContext(ref=REF, instruction="x")

    def reset_environment(self, task_id, seed):
        if self.reuse and self._env is not None:
            return self._env
        self._env = self.env_cls()
        return self._env


def test_shared_class_state_is_detected():
    _LeakyEnv.shared_log.clear()
    report = verify_environment_reset(_Adapter(_LeakyEnv), "t1", 0)
    failed = {c.name for c in report.checks if not c.passed}
    assert {"no_shared_state", "clean_after_use"} <= failed


def test_reused_instance_is_detected():
    report = verify_environment_reset(_Adapter(_GoldEnv, reuse=True), "t1", 0)
    failed = {c.name for c in report.checks if not c.passed}
    assert {"fresh_instance", "snapshot_has_no_gold"} <= failed
