"""Core domain models shared across AgentProof."""

from agentproof.config.models import ConfidenceChannel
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
from agentproof.domain.conditions import (
    FaultCondition,
    FaultKind,
    FaultTrigger,
    PerturbationCondition,
    PerturbationFamily,
    RecoveryCondition,
    RecoveryPolicyKind,
    SemanticClass,
)
from agentproof.domain.costs import CostStatus, CostUsage, ModelUsage, ToolUsage
from agentproof.domain.grading import (
    FailureSource,
    GraderOutcome,
    OutcomeClass,
    OutcomeTally,
)
from agentproof.domain.run_identity import RunIdentity, SeedPlan, derive_seed
from agentproof.domain.trajectory import (
    ActionType,
    ConfidenceReport,
    EventType,
    RunTrajectory,
    TokenUsage,
    TrajectoryEvent,
    hash_payload,
)

__all__ = [
    "FaultCondition",
    "FaultKind",
    "FaultTrigger",
    "PerturbationCondition",
    "PerturbationFamily",
    "RecoveryCondition",
    "RecoveryPolicyKind",
    "SemanticClass",
    "CostStatus",
    "CostUsage",
    "ModelUsage",
    "ToolUsage",
    "FailureSource",
    "GraderOutcome",
    "OutcomeClass",
    "OutcomeTally",
    "ActionType",
    "ConfidenceChannel",
    "ConfidenceReport",
    "EventType",
    "RunTrajectory",
    "TokenUsage",
    "TrajectoryEvent",
    "hash_payload",
    "AgentEvaluationUnit",
    "GOLD_KEYS",
    "BenchmarkMetadata",
    "BenchmarkTask",
    "DomainModel",
    "HiddenGraderState",
    "HiddenStateLeakError",
    "PublicTaskContext",
    "RunIdentity",
    "SeedPlan",
    "TaskRef",
    "canonical_json",
    "derive_seed",
    "find_gold_keys",
    "sha256_hex",
]
