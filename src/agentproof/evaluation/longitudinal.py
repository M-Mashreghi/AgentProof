"""Longitudinal evaluation / drift registry (Task 7.11).

Re-evaluating the *same* frozen task slice over time shows whether an agent's
reliability or cost drifts — because the provider silently updated a model,
the scaffold changed, the environment image moved, or prices changed.

* ``StableSlice`` — a named, hashed, immutable task list on a pinned benchmark
  version; re-registering an id with different tasks is refused.
* ``DriftSnapshot`` — one dated evaluation of a slice: agent label and unit
  hash, model id/version, environment version/digest, grader id@version,
  pricing table, run counts, reliability dimensions (with CIs) and cost per
  success.
* ``DriftRegistry`` — append-only JSONL store (one line per slice or
  snapshot); loading re-validates every line and the slice hashes.
* ``drift_report`` — the time series for one slice/agent/metric with change
  events between consecutive snapshots: which components changed, whether the
  move exceeds the tolerance, and a classification — ``stable``,
  ``explained_drift`` (something recorded changed), ``unexplained_drift``
  (nothing recorded changed: provider nondeterminism or a silent update) or
  ``series_break`` (grader or slice definition changed: not comparable). Cost
  moves are attributed to pricing-table changes when the table changed.
"""

from __future__ import annotations

import json
from collections.abc import Iterable, Sequence
from datetime import date
from decimal import Decimal
from pathlib import Path
from typing import Any

from pydantic import Field, model_validator

from agentproof.domain.base import DomainModel, Identifier, canonical_json, sha256_hex
from agentproof.reliability.cross_benchmark import BenchmarkProfile, DimensionValue

COMPONENTS = (
    "agent_unit_hash",
    "model_version",
    "environment_version",
    "environment_digest",
    "pricing_table_id",
)
BREAKING = ("grader", "slice_hash")


class DriftRegistryError(ValueError):
    pass


class StableSlice(DomainModel):
    slice_id: Identifier
    benchmark_id: Identifier
    benchmark_version: int
    task_ids: tuple[str, ...]
    description: str = ""

    @model_validator(mode="after")
    def _tasks(self) -> StableSlice:
        if not self.task_ids or len(set(self.task_ids)) != len(self.task_ids):
            raise ValueError("a stable slice needs unique, non-empty task ids")
        if list(self.task_ids) != sorted(self.task_ids):
            raise ValueError("task ids must be sorted (canonical slice)")
        return self

    @property
    def slice_hash(self) -> str:
        return sha256_hex(
            {"b": self.benchmark_id, "v": self.benchmark_version, "t": list(self.task_ids)}
        )


class DriftSnapshot(DomainModel):
    snapshot_id: Identifier
    slice_id: Identifier
    slice_hash: str
    evaluated_on: date
    agent_label: Identifier
    agent_unit_hash: str
    model_id: str
    model_version: str | None
    environment_version: int
    environment_digest: str | None = None
    grader: str  # id@version
    pricing_table_id: str | None
    runs_per_task: int = Field(ge=1)
    dimensions: dict[str, DimensionValue]
    cost_per_success_usd: Decimal | None
    provider_nondeterministic: bool = True

    @classmethod
    def from_profile(
        cls,
        profile: BenchmarkProfile,
        stable: StableSlice,
        *,
        snapshot_id: str,
        evaluated_on: date,
        agent_unit_hash: str,
        model_id: str,
        model_version: str | None,
        environment_version: int,
        grader: str,
        pricing_table_id: str | None,
        environment_digest: str | None = None,
    ) -> DriftSnapshot:
        if (profile.benchmark_id, profile.benchmark_version) != (
            stable.benchmark_id,
            stable.benchmark_version,
        ):
            raise DriftRegistryError("profile benchmark does not match the slice")
        return cls(
            snapshot_id=snapshot_id,
            slice_id=stable.slice_id,
            slice_hash=stable.slice_hash,
            evaluated_on=evaluated_on,
            agent_label=profile.agent_id,
            agent_unit_hash=agent_unit_hash,
            model_id=model_id,
            model_version=model_version,
            environment_version=environment_version,
            environment_digest=environment_digest,
            grader=grader,
            pricing_table_id=pricing_table_id,
            runs_per_task=profile.runs_per_task,
            dimensions=profile.dimensions,
            cost_per_success_usd=profile.cost_per_success_usd,
        )


class DriftRegistry:
    """Append-only JSONL registry of stable slices and dated snapshots."""

    def __init__(self, path: Path) -> None:
        self.path = path
        self.slices: dict[str, StableSlice] = {}
        self.snapshots: list[DriftSnapshot] = []
        if path.exists():
            for lineno, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1):
                if line.strip():
                    self._apply(json.loads(line), lineno)

    def _apply(self, record: dict[str, Any], lineno: int = 0) -> None:
        kind = record.get("kind")
        if kind == "slice":
            self._add_slice(StableSlice.model_validate(record["slice"]))
        elif kind == "snapshot":
            self._add_snapshot(DriftSnapshot.model_validate(record["snapshot"]))
        else:
            raise DriftRegistryError(f"line {lineno}: unknown record kind {kind!r}")

    def _add_slice(self, stable: StableSlice) -> bool:
        existing = self.slices.get(stable.slice_id)
        if existing is not None:
            if existing != stable:
                raise DriftRegistryError(f"slice {stable.slice_id!r} is frozen; register a new id")
            return False
        self.slices[stable.slice_id] = stable
        return True

    def _add_snapshot(self, snap: DriftSnapshot) -> None:
        stable = self.slices.get(snap.slice_id)
        if stable is None:
            raise DriftRegistryError(f"unknown slice {snap.slice_id!r}")
        if snap.slice_hash != stable.slice_hash:
            raise DriftRegistryError("snapshot was evaluated on a different slice definition")
        if any(s.snapshot_id == snap.snapshot_id for s in self.snapshots):
            raise DriftRegistryError(f"duplicate snapshot {snap.snapshot_id!r}")
        self.snapshots.append(snap)

    def _append(self, record: dict[str, Any]) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with self.path.open("a", encoding="utf-8") as fh:
            fh.write(canonical_json(record) + "\n")

    def register_slice(self, stable: StableSlice) -> StableSlice:
        if self._add_slice(stable):
            self._append({"kind": "slice", "slice": stable.model_dump(mode="json")})
        return self.slices[stable.slice_id]

    def record(self, snap: DriftSnapshot) -> None:
        self._add_snapshot(snap)
        self._append({"kind": "snapshot", "snapshot": snap.model_dump(mode="json")})

    def series(self, slice_id: str, agent_label: str) -> list[DriftSnapshot]:
        return sorted(
            (s for s in self.snapshots if s.slice_id == slice_id and s.agent_label == agent_label),
            key=lambda s: (s.evaluated_on, s.snapshot_id),
        )


class DriftEvent(DomainModel):
    from_snapshot: str
    to_snapshot: str
    from_date: date
    to_date: date
    delta: float | None
    ci_overlap: bool | None
    changed: tuple[str, ...]
    classification: str  # stable | explained_drift | unexplained_drift | series_break


class DriftReport(DomainModel):
    slice_id: str
    agent_label: str
    metric: str
    tolerance: float
    points: tuple[tuple[date, float | None], ...]
    events: tuple[DriftEvent, ...]
    cost_points: tuple[tuple[date, Decimal | None], ...]
    cost_events: tuple[DriftEvent, ...]


def _changed(a: DriftSnapshot, b: DriftSnapshot, fields: Sequence[str]) -> tuple[str, ...]:
    return tuple(f for f in fields if getattr(a, f) != getattr(b, f))


def _classify(delta: float | None, tolerance: float, changed: Sequence[str], broken: bool) -> str:
    if broken:
        return "series_break"
    if delta is None or abs(delta) <= tolerance:
        return "stable"
    return "explained_drift" if changed else "unexplained_drift"


def drift_report(
    registry: DriftRegistry,
    slice_id: str,
    agent_label: str,
    metric: str = "capability",
    *,
    tolerance: float = 0.05,
    cost_tolerance: float = 0.10,
) -> DriftReport:
    series = registry.series(slice_id, agent_label)
    if not series:
        raise DriftRegistryError(f"no snapshots for {agent_label!r} on {slice_id!r}")
    events, cost_events = [], []
    for a, b in zip(series, series[1:], strict=False):
        va, vb = a.dimensions[metric], b.dimensions[metric]
        delta = None if va.estimate is None or vb.estimate is None else vb.estimate - va.estimate
        overlap = None
        if None not in (va.low, va.high, vb.low, vb.high):
            overlap = not ((va.high or 0) < (vb.low or 0) or (vb.high or 0) < (va.low or 0))
        changed = _changed(a, b, COMPONENTS)
        broken = bool(_changed(a, b, BREAKING))
        events.append(
            DriftEvent(
                from_snapshot=a.snapshot_id,
                to_snapshot=b.snapshot_id,
                from_date=a.evaluated_on,
                to_date=b.evaluated_on,
                delta=delta,
                ci_overlap=overlap,
                changed=changed + _changed(a, b, BREAKING),
                classification=_classify(delta, tolerance, changed, broken),
            )
        )
        ca, cb = a.cost_per_success_usd, b.cost_per_success_usd
        rel = None
        if ca is not None and cb is not None and ca > 0:
            rel = float((cb - ca) / ca)
        cost_events.append(
            DriftEvent(
                from_snapshot=a.snapshot_id,
                to_snapshot=b.snapshot_id,
                from_date=a.evaluated_on,
                to_date=b.evaluated_on,
                delta=rel,
                ci_overlap=None,
                changed=changed,
                classification=_classify(rel, cost_tolerance, changed, broken),
            )
        )
    return DriftReport(
        slice_id=slice_id,
        agent_label=agent_label,
        metric=metric,
        tolerance=tolerance,
        points=tuple((s.evaluated_on, s.dimensions[metric].estimate) for s in series),
        events=tuple(events),
        cost_points=tuple((s.evaluated_on, s.cost_per_success_usd) for s in series),
        cost_events=tuple(cost_events),
    )


def slice_from_tasks(
    slice_id: str, benchmark_id: str, benchmark_version: int, task_ids: Iterable[str]
) -> StableSlice:
    return StableSlice(
        slice_id=slice_id,
        benchmark_id=benchmark_id,
        benchmark_version=benchmark_version,
        task_ids=tuple(sorted(set(task_ids))),
    )
