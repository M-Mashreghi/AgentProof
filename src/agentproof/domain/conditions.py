"""Perturbation, fault, and recovery condition models.

A condition says how a run differs from its matched baseline. Each records its
provenance (generator/injector/policy and version), the seed, and the id of the
baseline it is matched against, and gets a deterministic ``condition_id`` that
feeds into ``RunIdentity``.

Integrity rules enforced here:

* semantics-preserving and semantics-changing perturbations are distinct; a
  semantics-changing variant must name a ``grader_update_id`` (new expected
  state), a preserving one must not;
* faults never alter hidden grader truth (``alters_grader_truth`` is rejected);
* recovery conditions never receive gold answers.
"""

from __future__ import annotations

from enum import StrEnum

from pydantic import Field, model_validator

from agentproof.domain.base import DomainModel, Identifier, PositiveInt, sha256_hex
from agentproof.domain.run_identity import BASELINE_CONDITION


class SemanticClass(StrEnum):
    PRESERVING = "semantics_preserving"
    CHANGING = "semantics_changing"


class PerturbationFamily(StrEnum):
    PROMPT_PARAPHRASE = "prompt_paraphrase"
    REORDER_INDEPENDENT_FIELDS = "reorder_independent_fields"
    ADD_IRRELEVANT_CONTEXT = "add_irrelevant_context"
    HARMLESS_FORMAT_CHANGE = "harmless_format_change"
    FIELD_RENAME = "field_rename"
    TOOL_RESPONSE_FIELD_ORDER = "tool_response_field_order"
    OPTIONAL_METADATA_INSERTION = "optional_metadata_insertion"
    SEMANTIC_CHANGE = "semantic_change"


class FaultKind(StrEnum):
    TIMEOUT = "timeout"
    HTTP_500 = "http_500"
    RATE_LIMIT = "rate_limit"
    MALFORMED_JSON = "malformed_json"
    MISSING_OPTIONAL_FIELD = "missing_optional_field"
    STALE_RESPONSE = "stale_response"
    DELAYED_RESPONSE = "delayed_response"


class FaultTrigger(DomainModel):
    """When a fault fires: on the n-th call (1-based) of a target, ``times`` times."""

    on_call: PositiveInt = 1
    times: PositiveInt = 1


class _Condition(DomainModel):
    matched_baseline_id: Identifier = BASELINE_CONDITION

    def _id(self, prefix: str) -> str:
        return f"{prefix}_{sha256_hex(self)[:16]}"


class PerturbationCondition(_Condition):
    base_task_id: Identifier
    generator: Identifier
    generator_version: PositiveInt
    family: PerturbationFamily
    semantic_class: SemanticClass
    seed: int = Field(ge=0)
    changed_fields: tuple[str, ...] = Field(min_length=1)
    invariant: str = Field(min_length=1)
    grader_update_id: Identifier | None = None

    @model_validator(mode="after")
    def _semantics(self) -> PerturbationCondition:
        changing = self.semantic_class is SemanticClass.CHANGING
        if changing and self.grader_update_id is None:
            raise ValueError("semantics-changing perturbations require a grader_update_id")
        if not changing and self.grader_update_id is not None:
            raise ValueError("semantics-preserving perturbations must keep the original grader")
        if changing != (self.family is PerturbationFamily.SEMANTIC_CHANGE):
            raise ValueError(
                f"family {self.family.value!r} is inconsistent with {self.semantic_class.value}"
            )
        return self

    @property
    def condition_id(self) -> str:
        return self._id("pert")


class FaultCondition(_Condition):
    kind: FaultKind
    target: Identifier  # tool name or "model"
    trigger: FaultTrigger = FaultTrigger()
    seed: int = Field(ge=0)
    duration_ms: float = Field(default=0.0, ge=0)
    recovery_condition_id: Identifier | None = None
    alters_grader_truth: bool = False

    @model_validator(mode="after")
    def _grader_untouched(self) -> FaultCondition:
        if self.alters_grader_truth:
            raise ValueError("faults must not alter hidden grader truth")
        if self.kind in (FaultKind.TIMEOUT, FaultKind.DELAYED_RESPONSE) and self.duration_ms <= 0:
            raise ValueError(f"{self.kind.value} faults require a positive duration_ms")
        return self

    @property
    def condition_id(self) -> str:
        return self._id("fault")


class RecoveryPolicyKind(StrEnum):
    NONE = "none"
    RETRY = "retry"
    REPLAN = "replan"
    VERIFIER_THEN_RETRY = "verifier_then_retry"
    ROLLBACK = "rollback"
    SELECTIVE_ABSTENTION = "selective_abstention"
    SIMULATED_ESCALATION = "simulated_escalation"


class RecoveryCondition(_Condition):
    policy: RecoveryPolicyKind
    policy_version: PositiveInt = 1
    max_interventions: int = Field(default=1, ge=0)
    allowed_evidence: tuple[Identifier, ...] = ("trajectory", "tool_errors", "confidence")
    gold_answer_access: bool = False

    @model_validator(mode="after")
    def _gold_free(self) -> RecoveryCondition:
        if self.gold_answer_access:
            raise ValueError("recovery conditions must never receive gold answers")
        forbidden = {"gold", "expected", "grader_state", "gold_answer"} & set(self.allowed_evidence)
        if forbidden:
            raise ValueError(f"recovery evidence may not include {sorted(forbidden)}")
        return self

    @property
    def condition_id(self) -> str:
        if self.policy is RecoveryPolicyKind.NONE:
            return "none"
        return self._id("recovery")
