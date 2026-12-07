"""Deterministic run identities and seeds.

A run id is derived only from what defines the run: the task version, the
environment hash, the agent evaluation unit hash, the seed, the repeat index,
and the perturbation/fault/recovery condition ids. The same inputs always give
the same id; changing any one of them gives a different id.

Seeds for repeated runs are derived from a study base seed with
``derive_seed`` so that repeats are reproducible yet independent: repeat ``k``
never reuses repeat ``j``'s seed and does not depend on the outcome of any
other run.
"""

from __future__ import annotations

import hashlib

from pydantic import Field

from agentproof.domain.base import DomainModel, Identifier, Sha256Hex, sha256_hex
from agentproof.domain.benchmark import TaskRef

SEED_BITS = 63
BASELINE_CONDITION = "baseline"
NO_RECOVERY = "none"


def derive_seed(base_seed: int, *parts: str | int) -> int:
    """Derive a reproducible 63-bit seed from a base seed and labelled parts."""
    if base_seed < 0:
        raise ValueError("base_seed must be non-negative")
    material = "\x1f".join([str(base_seed), *(str(p) for p in parts)])
    digest = hashlib.sha256(material.encode("utf-8")).digest()
    return int.from_bytes(digest[:8], "big") & ((1 << SEED_BITS) - 1)


class SeedPlan(DomainModel):
    """Seeds for K repeated runs of one task condition."""

    base_seed: int = Field(ge=0)
    task_key: str
    condition_key: str = BASELINE_CONDITION

    def seed_for(self, repeat_index: int) -> int:
        if repeat_index < 0:
            raise ValueError("repeat_index must be non-negative")
        return derive_seed(self.base_seed, self.task_key, self.condition_key, repeat_index)

    def seeds(self, k: int) -> list[int]:
        return [self.seed_for(i) for i in range(k)]


class RunIdentity(DomainModel):
    task: TaskRef
    environment_hash: Sha256Hex
    agent_unit_hash: Sha256Hex
    seed: int = Field(ge=0)
    repeat_index: int = Field(default=0, ge=0)
    perturbation_id: Identifier = BASELINE_CONDITION
    fault_id: Identifier = BASELINE_CONDITION
    recovery_id: Identifier = NO_RECOVERY

    @property
    def condition_key(self) -> str:
        return f"p={self.perturbation_id};f={self.fault_id};r={self.recovery_id}"

    @property
    def is_baseline(self) -> bool:
        return (
            self.perturbation_id == BASELINE_CONDITION
            and self.fault_id == BASELINE_CONDITION
            and self.recovery_id == NO_RECOVERY
        )

    @property
    def run_id(self) -> str:
        return "run_" + sha256_hex(self)[:24]

    def matched_baseline(self) -> RunIdentity:
        """Identity of the baseline run this condition is compared against."""
        return self.model_copy(
            update={
                "perturbation_id": BASELINE_CONDITION,
                "fault_id": BASELINE_CONDITION,
                "recovery_id": NO_RECOVERY,
            }
        )
