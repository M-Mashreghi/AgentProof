"""Core domain models shared across AgentProof."""

from agentproof.domain.agent_unit import AgentEvaluationUnit
from agentproof.domain.base import DomainModel, canonical_json, sha256_hex
from agentproof.domain.benchmark import (
    GOLD_KEYS,
    BenchmarkMetadata,
    BenchmarkTask,
    HiddenGraderState,
    HiddenStateLeakError,
    PublicTaskContext,
    TaskRef,
    find_gold_keys,
)

__all__ = [
    "AgentEvaluationUnit",
    "GOLD_KEYS",
    "BenchmarkMetadata",
    "BenchmarkTask",
    "DomainModel",
    "HiddenGraderState",
    "HiddenStateLeakError",
    "PublicTaskContext",
    "TaskRef",
    "canonical_json",
    "find_gold_keys",
    "sha256_hex",
]
