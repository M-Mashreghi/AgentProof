"""Task difficulty / length stratification (Task 6.9).

Results can be broken down by **predeclared** task metadata only:

* a ``StratumSpec`` names an agent-visible task field (``metadata.<key>``,
  ``inputs.<key>`` or the derived ``instruction_words``) and either categorical
  labels or fixed numeric bin edges. The spec is fixed before results are seen
  and its hash is recorded; bins are never derived from outcomes;
* fields that would encode results or gold (success, pass rates, scores,
  grader-only keys) are refused;
* each stratum reports its task and run counts and is flagged ``low_sample``
  below ``min_tasks``; the stratum metric is the uniform mean over tasks of the
  per-task metric (attempts only), so strata stay comparable with the overall
  summary. Tasks missing the field go to ``unknown`` instead of being dropped.
"""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Callable, Iterable, Mapping, Sequence
from typing import Any, Literal

from pydantic import model_validator

from agentproof.domain.base import DomainModel, sha256_hex
from agentproof.domain.benchmark import GOLD_KEYS, PublicTaskContext
from agentproof.reliability.observations import RunObservation

FORBIDDEN_FIELD_WORDS = frozenset({"success", "pass", "score", "outcome", "accuracy", "result"})
UNKNOWN = "unknown"

TaskMetric = Callable[[Sequence[RunObservation]], float | None]


def attempt_success(runs: Sequence[RunObservation]) -> float | None:
    attempts = [r for r in runs if r.is_attempt]
    return sum(r.success for r in attempts) / len(attempts) if attempts else None


class StratumSpec(DomainModel):
    name: str
    field: str
    kind: Literal["categorical", "numeric"]
    categories: tuple[str, ...] = ()
    edges: tuple[float, ...] = ()

    @model_validator(mode="after")
    def _valid(self) -> StratumSpec:
        key = self.field.split(".")[-1].lower()
        if key in GOLD_KEYS or any(w in key for w in FORBIDDEN_FIELD_WORDS):
            raise ValueError(f"field {self.field!r} may encode results or gold")
        if not (
            self.field == "instruction_words"
            or self.field.startswith("metadata.")
            or self.field.startswith("inputs.")
        ):
            raise ValueError("field must be metadata.<key>, inputs.<key>, or instruction_words")
        if self.kind == "categorical" and not self.categories:
            raise ValueError("categorical strata need declared categories")
        if self.kind == "numeric" and (
            len(self.edges) < 1 or list(self.edges) != sorted(set(self.edges))
        ):
            raise ValueError("numeric strata need strictly increasing bin edges")
        return self

    def spec_hash(self) -> str:
        return sha256_hex(self)

    def labels(self) -> tuple[str, ...]:
        if self.kind == "categorical":
            return (*self.categories, UNKNOWN)
        e = self.edges
        bins = [f"<{e[0]:g}"] + [f"[{a:g},{b:g})" for a, b in zip(e, e[1:], strict=False)]
        return (*bins, f">={e[-1]:g}", UNKNOWN)

    def _value(self, ctx: PublicTaskContext) -> Any:
        if self.field == "instruction_words":
            return len(ctx.instruction.split())
        section, key = self.field.split(".", 1)
        return (ctx.metadata if section == "metadata" else ctx.inputs).get(key)

    def assign(self, ctx: PublicTaskContext) -> str:
        value = self._value(ctx)
        if self.kind == "categorical":
            return str(value) if str(value) in self.categories else UNKNOWN
        if not isinstance(value, int | float) or isinstance(value, bool):
            return UNKNOWN
        labels = self.labels()
        for i, edge in enumerate(self.edges):
            if value < edge:
                return labels[i]
        return labels[len(self.edges)]


class Stratum(DomainModel):
    label: str
    n_tasks: int
    n_runs: int
    metric: float | None
    low_sample: bool
    tasks: tuple[str, ...]


class StratifiedSummary(DomainModel):
    spec: StratumSpec
    spec_hash: str
    min_tasks: int
    strata: tuple[Stratum, ...]


def stratify(
    observations: Iterable[RunObservation],
    contexts: Mapping[str, PublicTaskContext],
    spec: StratumSpec,
    *,
    metric: TaskMetric = attempt_success,
    min_tasks: int = 3,
) -> StratifiedSummary:
    runs: dict[str, list[RunObservation]] = defaultdict(list)
    for o in observations:
        runs[o.task_id].append(o)
    missing = sorted(set(runs) - set(contexts))
    if missing:
        raise ValueError(f"no task context for {missing}")
    by_label: dict[str, list[str]] = defaultdict(list)
    for task in sorted(runs):
        by_label[spec.assign(contexts[task])].append(task)
    strata = []
    for label in spec.labels():
        tasks = by_label.get(label, [])
        values = [v for t in tasks if (v := metric(runs[t])) is not None]
        strata.append(
            Stratum(
                label=label,
                n_tasks=len(tasks),
                n_runs=sum(len(runs[t]) for t in tasks),
                metric=sum(values) / len(values) if values else None,
                low_sample=len(tasks) < min_tasks,
                tasks=tuple(tasks),
            )
        )
    return StratifiedSummary(
        spec=spec, spec_hash=spec.spec_hash(), min_tasks=min_tasks, strata=tuple(strata)
    )
