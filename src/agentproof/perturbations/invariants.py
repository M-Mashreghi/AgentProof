"""Perturbation invariant validator (Task 4.9).

Every variant must pass this validator before it is admitted into a study.
Checks (each failure is a named violation; any violation blocks the variant):

* ``provenance`` — condition references the base task, the variant keeps the
  task reference, and the gold state belongs to the same task;
* ``changed_fields`` — the declared changed fields equal the real diff;
* ``family_invariant`` — a family-specific structural check of the declared
  semantics (e.g. paraphrases keep protected tokens, reorders keep values,
  distractors keep the original text verbatim);
* ``grader_state`` — preserving variants keep the original gold; changing
  variants carry new gold whose id matches ``grader_update_id``;
* ``reference_check`` (when a grader and reference output are given) — the
  grader is deterministic on the reference output; the reference still passes
  for preserving variants and no longer passes for semantics-changing ones;
* ``regeneration`` (when the generator is given) — regenerating with the same
  seed reproduces the identical variant.

The report records benchmark/task/environment/adapter versions, the grader
id/version/fingerprint, and the gold hash so admitted variants stay traceable.
Reports never contain gold values.
"""

from __future__ import annotations

from collections.abc import Callable, Sequence
from typing import Any

from agentproof.domain.base import DomainModel
from agentproof.domain.benchmark import BenchmarkMetadata, HiddenGraderState, TaskRef
from agentproof.domain.conditions import PerturbationFamily, SemanticClass
from agentproof.domain.grading import OutcomeClass
from agentproof.grading.base import Grader
from agentproof.perturbations.base import (
    PerturbationError,
    PerturbationGenerator,
    PerturbedTask,
    changed_fields,
)
from agentproof.perturbations.paraphrase import protected_tokens

VALIDATOR_VERSION = 1


class InvariantViolation(DomainModel):
    check: str
    detail: str


class InvariantReport(DomainModel):
    validator_version: int = VALIDATOR_VERSION
    perturbation_id: str
    task_ref: TaskRef
    generator: str
    generator_version: int
    family: PerturbationFamily
    semantic_class: SemanticClass
    seed: int
    gold_hash: str
    grader_id: str | None = None
    grader_version: int | None = None
    grader_fingerprint: str | None = None
    benchmark_comparability_key: str | None = None
    environment_version: int | None = None
    adapter_id: str | None = None
    adapter_version: int | None = None
    checks: tuple[str, ...]
    violations: tuple[InvariantViolation, ...] = ()

    @property
    def admitted(self) -> bool:
        return not self.violations


class InvariantError(PerturbationError):
    def __init__(self, reports: Sequence[InvariantReport]) -> None:
        self.reports = tuple(reports)
        lines = [
            f"{r.perturbation_id}: " + "; ".join(f"{v.check}: {v.detail}" for v in r.violations)
            for r in reports
        ]
        super().__init__("blocked perturbation variants:\n" + "\n".join(lines))


def _words(text: str) -> list[str]:
    return [w for w in text.split() if w != "-"]


FamilyCheck = Callable[[PerturbedTask], list[str]]


def _only(p: PerturbedTask, allowed: Callable[[str], bool]) -> list[str]:
    bad = [f for f in changed_fields(p.base, p.variant) if not allowed(f)]
    return [f"unexpected changed field {f!r}" for f in bad]


def _paraphrase(p: PerturbedTask) -> list[str]:
    out = _only(p, lambda f: f == "instruction")
    if protected_tokens(p.base.instruction) != protected_tokens(p.variant.instruction):
        out.append("protected tokens (numbers/ids/quotes) changed")
    return out


def _reorder(p: PerturbedTask) -> list[str]:
    out = _only(p, lambda f: f == "inputs.<order>")
    if p.base.inputs != p.variant.inputs:
        out.append("input values changed")
    return out


def _distractor(p: PerturbedTask) -> list[str]:
    out = _only(p, lambda f: f == "instruction" or f.startswith("inputs."))
    base, var = p.base, p.variant
    if not var.instruction.startswith(base.instruction.rstrip()):
        out.append("original instruction not kept verbatim")
    added = var.instruction[len(base.instruction.rstrip()) :]
    if protected_tokens(added):
        out.append("distractor text contains protected tokens")
    for key, value in base.inputs.items():
        if key not in var.inputs or var.inputs[key] != value:
            out.append(f"original input {key!r} changed or removed")
    for key in set(var.inputs) - set(base.inputs):
        if protected_tokens(str(var.inputs[key])):
            out.append(f"distractor input {key!r} contains protected tokens")
    return out


def _format(p: PerturbedTask) -> list[str]:
    out = _only(p, lambda f: f == "instruction")
    if _words(p.base.instruction) != _words(p.variant.instruction):
        out.append("word sequence changed")
    return out


def _rename(p: PerturbedTask) -> list[str]:
    out = _only(p, lambda f: f.startswith("inputs.") or f == "metadata.schema_mapping")
    mapping = p.variant.metadata.get("schema_mapping")
    if not isinstance(mapping, dict) or not mapping:
        return [*out, "rename mapping not declared in metadata.schema_mapping"]
    restored = {mapping.get(k, k): v for k, v in p.variant.inputs.items()}
    if restored != p.base.inputs:
        out.append("renamed inputs do not map back to the original values")
    return out


def _metadata(p: PerturbedTask) -> list[str]:
    out = _only(p, lambda f: f.startswith("metadata."))
    for key, value in p.base.metadata.items():
        if p.variant.metadata.get(key) != value:
            out.append(f"existing metadata {key!r} changed")
    return out


def _semantic(p: PerturbedTask) -> list[str]:
    return [] if p.grader_update is not None else ["semantic change without new gold"]


FAMILY_CHECKS: dict[PerturbationFamily, FamilyCheck] = {
    PerturbationFamily.PROMPT_PARAPHRASE: _paraphrase,
    PerturbationFamily.REORDER_INDEPENDENT_FIELDS: _reorder,
    PerturbationFamily.ADD_IRRELEVANT_CONTEXT: _distractor,
    PerturbationFamily.HARMLESS_FORMAT_CHANGE: _format,
    PerturbationFamily.FIELD_RENAME: _rename,
    PerturbationFamily.OPTIONAL_METADATA_INSERTION: _metadata,
    PerturbationFamily.SEMANTIC_CHANGE: _semantic,
}


def validate_variant(
    perturbed: PerturbedTask,
    *,
    gold: HiddenGraderState,
    grader: Grader | None = None,
    reference_output: Any = None,
    metadata: BenchmarkMetadata | None = None,
    generator: PerturbationGenerator | None = None,
) -> InvariantReport:
    cond = perturbed.condition
    violations: list[InvariantViolation] = []
    checks = ["provenance", "changed_fields", "family_invariant", "grader_state"]

    def fail(check: str, detail: str) -> None:
        violations.append(InvariantViolation(check=check, detail=detail))

    # provenance
    if cond.base_task_id != perturbed.base.ref.task_id:
        fail("provenance", "condition base_task_id does not match the base task")
    if perturbed.variant.ref != perturbed.base.ref:
        fail("provenance", "variant changed the task reference")
    if gold.ref != perturbed.base.ref:
        fail("provenance", "gold state belongs to a different task version")
    if metadata is not None and (
        metadata.benchmark_id != perturbed.base.ref.benchmark_id
        or metadata.benchmark_version != perturbed.base.ref.benchmark_version
    ):
        fail("provenance", "benchmark metadata does not match the task reference")

    # declared vs real diff
    real = changed_fields(perturbed.base, perturbed.variant)
    if tuple(cond.changed_fields) != real:
        fail("changed_fields", f"declared {list(cond.changed_fields)} but diff is {list(real)}")

    # family semantics
    family_check = FAMILY_CHECKS.get(cond.family)
    if family_check is None:
        fail("family_invariant", f"no context-level invariant check for {cond.family.value}")
    else:
        for detail in family_check(perturbed):
            fail("family_invariant", detail)

    # grader state
    preserving = cond.semantic_class is SemanticClass.PRESERVING
    update = perturbed.grader_update
    if preserving and update is not None:
        fail("grader_state", "semantics-preserving variant replaced the gold state")
    if not preserving:
        if update is None:
            fail("grader_state", "semantics-changing variant has no new gold state")
        else:
            if update.content_hash() == gold.content_hash():
                fail("grader_state", "semantics-changing variant kept identical gold")
            if cond.grader_update_id != f"gold_{update.content_hash()[:16]}":
                fail("grader_state", "grader_update_id does not identify the new gold")
    effective = gold if preserving or update is None else update

    # deterministic reference check
    if grader is not None and reference_output is not None:
        checks.append("reference_check")
        ref_id = f"invariant_ref_{cond.condition_id[-12:]}"
        task_id = perturbed.base.ref.task_id
        kwargs: dict[str, Any] = {"task_id": task_id, "run_id": ref_id, "output": reference_output}
        first = grader.grade(hidden=effective, **kwargs)
        second = grader.grade(hidden=effective, **kwargs)
        if first != second:
            fail("reference_check", "grader is not deterministic on the reference output")
        if first.outcome is OutcomeClass.GRADER_ERROR:
            fail("reference_check", f"grader error on reference output: {first.reason}")
        elif preserving and first.outcome is not OutcomeClass.AGENT_SUCCESS:
            fail("reference_check", "reference output no longer passes a preserving variant")
        elif not preserving and first.outcome is OutcomeClass.AGENT_SUCCESS:
            fail("reference_check", "base reference still passes; semantics did not change")

    # regeneration determinism
    if generator is not None:
        checks.append("regeneration")
        if generator.generator_id != cond.generator or generator.version != cond.generator_version:
            fail("regeneration", "generator id/version differ from the recorded condition")
        else:
            try:
                again = generator.generate(perturbed.base, cond.seed)
            except PerturbationError as exc:
                fail("regeneration", f"regeneration failed: {exc}")
            else:
                if again != perturbed:
                    fail("regeneration", "same seed produced a different variant")

    return InvariantReport(
        perturbation_id=cond.condition_id,
        task_ref=perturbed.base.ref,
        generator=cond.generator,
        generator_version=cond.generator_version,
        family=cond.family,
        semantic_class=cond.semantic_class,
        seed=cond.seed,
        gold_hash=gold.content_hash(),
        grader_id=grader.grader_id if grader else None,
        grader_version=grader.grader_version if grader else None,
        grader_fingerprint=grader.fingerprint() if grader else None,
        benchmark_comparability_key=metadata.comparability_key() if metadata else None,
        environment_version=metadata.environment_version if metadata else None,
        adapter_id=metadata.adapter_id if metadata else None,
        adapter_version=metadata.adapter_version if metadata else None,
        checks=tuple(checks),
        violations=tuple(violations),
    )


def admit(reports: Sequence[InvariantReport]) -> tuple[InvariantReport, ...]:
    """Return the reports if every variant passed; otherwise raise listing the blocked ones."""
    blocked = [r for r in reports if not r.admitted]
    if blocked:
        raise InvariantError(blocked)
    return tuple(reports)
