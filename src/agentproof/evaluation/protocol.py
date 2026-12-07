"""Research protocol registry.

A ``ResearchProtocol`` freezes what a study will measure *before* any run:
hypotheses, metrics, runs per task, budget, perturbation/fault/recovery
conditions, the comparisons planned, and whether the study is exploratory or
confirmatory. ``ProtocolRegistry`` stores protocols write-once as canonical JSON
under ``<root>/<study_id>/v<version>.json``:

* registering identical content again is a no-op that returns the stored entry;
* registering different content under an existing version is an error;
* changes are made with ``amend``, which writes version ``n+1`` linked to its
  predecessor and records the reason, so the change history is auditable.

Confirmatory studies must state at least one hypothesis with a primary metric
and a significance level, and their analysis may only use registered metrics.
"""

from __future__ import annotations

import json
import os
from enum import StrEnum
from pathlib import Path

from pydantic import Field, model_validator

from agentproof.config.loader import ResearchStudy
from agentproof.domain.base import DomainModel, Identifier, PositiveInt, canonical_json, sha256_hex


class StudyStatus(StrEnum):
    EXPLORATORY = "exploratory"
    CONFIRMATORY = "confirmatory"


# Metric names from docs/RELIABILITY_METRICS.md, grouped by dimension.
KNOWN_METRICS = frozenset(
    {
        "success_rate", "pass_at_1", "pass_at_k", "completion_time",
        "all_k", "outcome_agreement", "resource_variance", "trajectory_similarity",
        "brier", "ece", "auroc", "risk_coverage",
        "robustness_delta", "fault_success_delta",
        "recovered_success", "intervention_precision", "recovery_cost_overhead",
        "safety_violation_rate",
        "cost_per_task", "cost_per_success", "tool_calls", "tokens", "wall_time",
    }
)  # fmt: skip


class ProtocolError(ValueError):
    """A protocol is invalid or conflicts with a frozen registration."""


class Hypothesis(DomainModel):
    hypothesis_id: Identifier
    statement: str = Field(min_length=1)
    primary_metric: Identifier
    direction: Identifier = "two_sided"  # greater | less | two_sided
    alpha: float | None = Field(default=None, gt=0, lt=1)


class ProtocolBudget(DomainModel):
    max_cost_usd: float = Field(ge=0)
    max_wall_minutes: float = Field(gt=0)
    max_runs: PositiveInt | None = None


class ResearchProtocol(DomainModel):
    study_id: Identifier
    version: PositiveInt = 1
    status: StudyStatus
    hypotheses: tuple[Hypothesis, ...] = ()
    metrics: tuple[Identifier, ...] = Field(min_length=1)
    runs_per_task: PositiveInt
    budget: ProtocolBudget
    benchmark_comparability_key: str | None = None
    perturbation_ids: tuple[Identifier, ...] = ()
    fault_ids: tuple[Identifier, ...] = ()
    recovery_ids: tuple[Identifier, ...] = ()
    planned_comparisons: tuple[str, ...] = ()
    config_hashes: dict[str, str] = {}
    previous_version_hash: str | None = None
    amendment_reason: str | None = None

    @model_validator(mode="after")
    def _shape(self) -> ResearchProtocol:
        unknown = sorted(set(self.metrics) - KNOWN_METRICS)
        if unknown:
            raise ValueError(f"unknown metrics {unknown}")
        if len(set(self.metrics)) != len(self.metrics):
            raise ValueError("duplicate metrics")
        for h in self.hypotheses:
            if h.primary_metric not in self.metrics:
                raise ValueError(
                    f"hypothesis {h.hypothesis_id} uses unregistered metric {h.primary_metric}"
                )
            if h.direction not in ("greater", "less", "two_sided"):
                raise ValueError(f"hypothesis {h.hypothesis_id} has invalid direction")
        if self.status is StudyStatus.CONFIRMATORY:
            if not self.hypotheses:
                raise ValueError("confirmatory studies require at least one hypothesis")
            if any(h.alpha is None for h in self.hypotheses):
                raise ValueError("confirmatory hypotheses must pre-register alpha")
        if self.version > 1 and (self.previous_version_hash is None or not self.amendment_reason):
            raise ValueError("amended protocols must link the previous version and give a reason")
        return self

    def protocol_hash(self) -> str:
        return sha256_hex(self)

    def check_analysis_metrics(self, metrics: list[str]) -> list[str]:
        """Metrics an analysis wants that were not registered (confirmatory must be empty)."""
        extra = sorted(set(metrics) - set(self.metrics))
        if extra and self.status is StudyStatus.CONFIRMATORY:
            raise ProtocolError(f"confirmatory analysis uses unregistered metrics {extra}")
        return extra

    @classmethod
    def from_research_study(
        cls,
        study: ResearchStudy,
        *,
        status: StudyStatus,
        metrics: tuple[str, ...],
        hypotheses: tuple[Hypothesis, ...] = (),
        default_runs_per_task: int = 1,
    ) -> ResearchProtocol:
        cfg = study.study.config
        budget = (
            ProtocolBudget(
                max_cost_usd=cfg.budget.max_cost_usd, max_wall_minutes=cfg.budget.max_wall_minutes
            )
            if cfg.budget is not None
            else ProtocolBudget(max_cost_usd=0, max_wall_minutes=60)
        )
        perturbations: tuple[str, ...] = ()
        if study.perturbation is not None:
            p = study.perturbation.config
            perturbations = tuple([*p.semantics_preserving, *p.structural])
        faults = tuple(study.fault.config.faults) if study.fault is not None else ()
        recoveries = tuple(study.recovery.config.policies) if study.recovery is not None else ()
        return cls(
            study_id=cfg.name,
            status=status,
            hypotheses=hypotheses,
            metrics=metrics,
            runs_per_task=study.runs_per_task or default_runs_per_task,
            budget=budget,
            perturbation_ids=perturbations,
            fault_ids=faults,
            recovery_ids=recoveries,
            config_hashes={
                name: prov.canonical_sha256 for name, prov in sorted(study.provenance().items())
            },
        )


class ProtocolRegistry:
    """Write-once, versioned store of frozen research protocols."""

    def __init__(self, root: str | Path) -> None:
        self.root = Path(root)

    def _path(self, study_id: str, version: int) -> Path:
        return self.root / study_id / f"v{version}.json"

    def versions(self, study_id: str) -> list[int]:
        folder = self.root / study_id
        if not folder.is_dir():
            return []
        return sorted(int(p.stem[1:]) for p in folder.glob("v*.json") if p.stem[1:].isdigit())

    def get(self, study_id: str, version: int | None = None) -> ResearchProtocol:
        versions = self.versions(study_id)
        if not versions:
            raise ProtocolError(f"no protocol registered for {study_id!r}")
        chosen = versions[-1] if version is None else version
        path = self._path(study_id, chosen)
        if not path.exists():
            raise ProtocolError(f"{study_id!r} has no version {chosen}")
        stored = json.loads(path.read_text(encoding="utf-8"))
        protocol = ResearchProtocol.model_validate(stored["protocol"])
        if protocol.protocol_hash() != stored["protocol_hash"]:
            raise ProtocolError(f"stored protocol {path} was modified after registration")
        return protocol

    def register(self, protocol: ResearchProtocol) -> ResearchProtocol:
        path = self._path(protocol.study_id, protocol.version)
        if path.exists():
            existing = self.get(protocol.study_id, protocol.version)
            if existing.protocol_hash() != protocol.protocol_hash():
                raise ProtocolError(
                    f"{protocol.study_id} v{protocol.version} is frozen; use amend() to change it"
                )
            return existing
        if protocol.version > 1:
            previous = self.get(protocol.study_id, protocol.version - 1)
            if protocol.previous_version_hash != previous.protocol_hash():
                raise ProtocolError("previous_version_hash does not match the stored predecessor")
        elif self.versions(protocol.study_id):
            raise ProtocolError(f"{protocol.study_id} already registered; use amend()")
        path.parent.mkdir(parents=True, exist_ok=True)
        payload = {
            "protocol": protocol.model_dump(mode="json"),
            "protocol_hash": protocol.protocol_hash(),
        }
        tmp = path.with_suffix(".tmp")
        tmp.write_text(canonical_json(payload) + "\n", encoding="utf-8")
        os.replace(tmp, path)
        return protocol

    def amend(self, study_id: str, reason: str, **changes: object) -> ResearchProtocol:
        current = self.get(study_id)
        data = current.model_dump()
        data.update(changes)
        data.update(
            version=current.version + 1,
            previous_version_hash=current.protocol_hash(),
            amendment_reason=reason,
        )
        return self.register(ResearchProtocol.model_validate(data))
