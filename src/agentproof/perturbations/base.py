"""PerturbationGenerator interface (Task 4.5).

A generator turns a base ``PublicTaskContext`` into a variant plus a fully
specified ``PerturbationCondition`` (base task, generator + version, family,
semantic class, seed, changed fields, invariant, grader update id).

Contract enforced by ``PerturbationGenerator.generate``:

* the variant keeps the same task reference (it is the same task);
* the declared ``changed_fields`` equal the fields that actually changed;
* semantics-preserving generators never return a grader update; semantics-
  changing generators must return new hidden grader state for the variant;
* generation is a pure function of (context, seed).
"""

from __future__ import annotations

from abc import ABC, abstractmethod
from typing import Any, ClassVar

from agentproof.domain.base import DomainModel
from agentproof.domain.benchmark import HiddenGraderState, PublicTaskContext
from agentproof.domain.conditions import PerturbationCondition, PerturbationFamily, SemanticClass

TOP_LEVEL_FIELDS = ("instruction", "inputs", "tool_names", "metadata")


class PerturbationError(ValueError):
    """A generator violated the perturbation contract."""


def _key_order(value: Any) -> Any:
    if isinstance(value, dict):
        return [(k, _key_order(v)) for k, v in value.items()]
    if isinstance(value, list | tuple):
        return [_key_order(v) for v in value]
    return value


def changed_fields(base: PublicTaskContext, variant: PublicTaskContext) -> tuple[str, ...]:
    """Dotted fields that differ, including key-order-only changes of mappings."""
    out: list[str] = []
    for name in TOP_LEVEL_FIELDS:
        a, b = getattr(base, name), getattr(variant, name)
        if isinstance(a, dict) and isinstance(b, dict):
            for key in sorted(set(a) | set(b)):
                if key not in a or key not in b or _key_order(a[key]) != _key_order(b[key]):
                    out.append(f"{name}.{key}")
            if not any(f.startswith(f"{name}.") for f in out) and list(a) != list(b):
                out.append(f"{name}.<order>")
        elif a != b:
            out.append(name)
    return tuple(out)


class PerturbedTask(DomainModel):
    base: PublicTaskContext
    variant: PublicTaskContext
    condition: PerturbationCondition
    grader_update: HiddenGraderState | None = None

    @property
    def perturbation_id(self) -> str:
        return self.condition.condition_id


class PerturbationGenerator(ABC):
    generator_id: ClassVar[str]
    version: ClassVar[int]
    family: ClassVar[PerturbationFamily]
    semantic_class: ClassVar[SemanticClass] = SemanticClass.PRESERVING
    invariant: ClassVar[str] = "expected output and grader state unchanged"

    @abstractmethod
    def _perturb(
        self, context: PublicTaskContext, seed: int
    ) -> tuple[PublicTaskContext, HiddenGraderState | None]:
        """Return the variant context and, for semantics-changing generators, new gold."""

    def generate(self, context: PublicTaskContext, seed: int) -> PerturbedTask:
        variant, grader_update = self._perturb(context, seed)
        if variant.ref != context.ref:
            raise PerturbationError("a variant must keep the base task reference")
        changed = changed_fields(context, variant)
        if not changed:
            raise PerturbationError(f"{self.generator_id} produced no change (seed={seed})")
        preserving = self.semantic_class is SemanticClass.PRESERVING
        if preserving and grader_update is not None:
            raise PerturbationError("semantics-preserving variants must keep the original grader")
        if not preserving and grader_update is None:
            raise PerturbationError("semantics-changing variants need new grader state")
        if grader_update is not None and grader_update.ref != context.ref:
            raise PerturbationError("grader update must reference the same task")
        condition = PerturbationCondition(
            base_task_id=context.ref.task_id,
            generator=self.generator_id,
            generator_version=self.version,
            family=self.family,
            semantic_class=self.semantic_class,
            seed=seed,
            changed_fields=changed,
            invariant=self.invariant,
            grader_update_id=(
                f"gold_{grader_update.content_hash()[:16]}" if grader_update else None
            ),
        )
        return PerturbedTask(
            base=context, variant=variant, condition=condition, grader_update=grader_update
        )
