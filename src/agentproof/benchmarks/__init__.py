"""Benchmark adapters."""

from agentproof.benchmarks.ale import ALEAdapter
from agentproof.benchmarks.base import (
    AdapterError,
    BenchmarkAdapter,
    Capability,
    Environment,
    EnvironmentFailure,
    RunSubmission,
    ToolSpec,
    UnsupportedCapabilityError,
    check_declared_capabilities,
    create_adapter,
    register_adapter,
    registered_adapters,
)
from agentproof.benchmarks.custom import CustomTaskAdapter, StaticEnvironment
from agentproof.benchmarks.environment_contract import (
    ResetReport,
    environment_hash,
    verify_environment_reset,
)
from agentproof.benchmarks.file_tasks import FileTaskAdapter
from agentproof.benchmarks.gaia import GaiaAdapter
from agentproof.benchmarks.osworld import OSWorldAdapter
from agentproof.benchmarks.swebench import SweBenchAdapter
from agentproof.benchmarks.synthetic import SyntheticBenchmarkAdapter, SyntheticEnvironment
from agentproof.benchmarks.terminal import TerminalBenchAdapter
from agentproof.benchmarks.tool_policy import ToolPolicyAdapter

__all__ = [
    "ALEAdapter",
    "GaiaAdapter",
    "OSWorldAdapter",
    "SweBenchAdapter",
    "TerminalBenchAdapter",
    "ToolPolicyAdapter",
    "CustomTaskAdapter",
    "FileTaskAdapter",
    "StaticEnvironment",
    "AdapterError",
    "BenchmarkAdapter",
    "Capability",
    "Environment",
    "EnvironmentFailure",
    "ResetReport",
    "RunSubmission",
    "SyntheticBenchmarkAdapter",
    "SyntheticEnvironment",
    "ToolSpec",
    "UnsupportedCapabilityError",
    "check_declared_capabilities",
    "create_adapter",
    "environment_hash",
    "register_adapter",
    "registered_adapters",
    "verify_environment_reset",
]
