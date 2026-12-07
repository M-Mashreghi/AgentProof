"""Benchmark adapters."""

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

__all__ = [
    "AdapterError",
    "BenchmarkAdapter",
    "Capability",
    "Environment",
    "EnvironmentFailure",
    "RunSubmission",
    "ToolSpec",
    "UnsupportedCapabilityError",
    "check_declared_capabilities",
    "create_adapter",
    "register_adapter",
    "registered_adapters",
]
