"""Matched robustness study builder (Task 4.10).

``MatchedRobustnessStudy`` pairs a baseline arm with one arm per perturbation
generator on *matched tasks and matched seeds*:

* every arm runs the same K run seeds per task (seeds depend on task and repeat
  only, exactly like ``RepeatedRunStudy``), so arms differ only in the input;
* each (task, arm) variant uses a deterministic perturbation seed derived from
  ``perturbation_seed``, the task, and the arm name;
* every variant must pass the invariant validator (Task 4.9). If any arm cannot
  produce an admitted variant for a task, the task is excluded from **all**
  arms, including the baseline, and the reason is recorded — comparisons are
  never made on arm-specific task subsets (no selection bias);
* the plan carries benchmark metadata and the grader fingerprint so results
  stay tied to the benchmark/task/environment/agent/grader versions.

Gold states are only read to validate variants; plans and reports contain the
variant ids, conditions, and validator reports, never gold values. Semantics-
changing arms are allowed but are labelled and must never be pooled with
preserving arms when reporting robustness.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping, Sequence
from typing import Any

from pydantic import Field

from agentproof.domain.base import DomainModel, Identifier, PositiveInt, sha256_hex
from agentproof.domain.benchmark import BenchmarkMetadata, HiddenGraderState, TaskRef
from agentproof.domain.conditions import SemanticClass
from agentproof.domain.run_identity import BASELINE_CONDITION, derive_seed
from agentproof.evaluation.study import PlannedRun, RepeatedRunStudy
from agentproof.grading.base import Grader
from agentproof.perturbations.base import PerturbationError, PerturbationGenerator, PerturbedTask
from agentproof.perturbations.invariants import InvariantReport, validate_variant
from agentproof.runs.orchestrator import RunRequest

BASELINE_ARM = "baseline"

ContextFn = Callable[[str], Any]
GoldFn = Callable[[TaskRef], HiddenGraderState]


class ArmSpec(DomainModel):
    name: Identifier
    generator: Identifier | None = None
    generator_version: int | None = None
    semantic_class: SemanticClass | None = None


class ExcludedTask(DomainModel):
    task_id: Identifier
    arm: Identifier
    reason: str


class RobustnessPlan(DomainModel):
    study_id: Identifier
    task_ids: tuple[Identifier, ...]
    runs_per_task: PositiveInt
    base_seed: int
    perturbation_seed: int
    arms: tuple[ArmSpec, ...]
    variants: tuple[PerturbedTask, ...]
    reports: tuple[InvariantReport, ...]
    excluded: tuple[ExcludedTask, ...] = ()
    benchmark: BenchmarkMetadata | None = None
    grader_fingerprint: str | None = None
    planned: tuple[PlannedRun, ...] = Field(default=())

    def arm_of(self, perturbation_id: str) -> str:
        if perturbation_id == BASELINE_CONDITION:
            return BASELINE_ARM
        for planned in self.planned:
            if planned.request.perturbation_id == perturbation_id:
                return planned.condition
        raise KeyError(perturbation_id)

    def variant_map(self) -> dict[str, PerturbedTask]:
        """perturbation_id -> variant, for ``SingleRunOrchestrator(variants=...)``."""
        return {v.perturbation_id: v for v in self.variants}

    def requests(self) -> list[RunRequest]:
        return [p.request for p in self.planned]

    def plan_hash(self) -> str:
        return sha256_hex(
            {
                "planned": [p.model_dump(mode="json") for p in self.planned],
                "variants": [v.condition.model_dump(mode="json") for v in self.variants],
                "benchmark": self.benchmark.model_dump(mode="json") if self.benchmark else None,
                "grader": self.grader_fingerprint,
            }
        )


class MatchedRobustnessStudy:
    def __init__(
        self,
        *,
        study_id: str,
        task_ids: Sequence[str],
        runs_per_task: int,
        arms: Mapping[str, PerturbationGenerator],
        base_seed: int = 0,
        perturbation_seed: int = 0,
    ) -> None:
        if not arms:
            raise ValueError("at least one perturbation arm is required")
        if BASELINE_ARM in arms:
            raise ValueError("'baseline' is reserved for the unperturbed arm")
        self.study_id = study_id
        self.task_ids = tuple(task_ids)
        self.runs_per_task = runs_per_task
        self.arms = dict(arms)
        self.base_seed = base_seed
        self.perturbation_seed = perturbation_seed

    def variant_seed(self, task_id: str, arm: str) -> int:
        return derive_seed(self.perturbation_seed, task_id, arm, 0)

    def build(
        self,
        context_for: ContextFn,
        gold_for: GoldFn,
        *,
        grader: Grader | None = None,
        reference_output_for: Callable[[TaskRef], Any] | None = None,
        metadata: BenchmarkMetadata | None = None,
    ) -> RobustnessPlan:
        kept: list[str] = []
        excluded: list[ExcludedTask] = []
        variants: list[PerturbedTask] = []
        reports: list[InvariantReport] = []
        per_task: dict[str, dict[str, PerturbedTask]] = {}
        for task_id in self.task_ids:
            context = context_for(task_id)
            gold = gold_for(context.ref)
            reference = reference_output_for(context.ref) if reference_output_for else None
            task_variants: dict[str, PerturbedTask] = {}
            task_reports: list[InvariantReport] = []
            failed: list[ExcludedTask] = []
            for arm, generator in self.arms.items():
                try:
                    variant = generator.generate(context, self.variant_seed(task_id, arm))
                except PerturbationError as exc:
                    failed.append(ExcludedTask(task_id=task_id, arm=arm, reason=str(exc)))
                    continue
                report = validate_variant(
                    variant,
                    gold=gold,
                    grader=grader,
                    reference_output=reference,
                    metadata=metadata,
                    generator=generator,
                )
                if not report.admitted:
                    reason = "; ".join(f"{v.check}: {v.detail}" for v in report.violations)
                    failed.append(ExcludedTask(task_id=task_id, arm=arm, reason=reason))
                    continue
                task_variants[arm] = variant
                task_reports.append(report)
            if failed:
                excluded.extend(failed)
                continue
            kept.append(task_id)
            per_task[task_id] = task_variants
            variants.extend(task_variants.values())
            reports.extend(task_reports)

        planned: list[PlannedRun] = []
        if kept:
            seeds_source = RepeatedRunStudy(
                study_id=self.study_id,
                task_ids=tuple(kept),
                runs_per_task=self.runs_per_task,
                base_seed=self.base_seed,
            )
            for task_id in kept:
                seeds = seeds_source.seeds(task_id)
                arm_ids = [(BASELINE_ARM, BASELINE_CONDITION)] + [
                    (arm, per_task[task_id][arm].perturbation_id) for arm in self.arms
                ]
                for arm, perturbation_id in arm_ids:
                    for repeat, seed in enumerate(seeds):
                        planned.append(
                            PlannedRun(
                                condition=arm,
                                request=RunRequest(
                                    task_id=task_id,
                                    seed=seed,
                                    repeat_index=repeat,
                                    perturbation_id=perturbation_id,
                                ),
                            )
                        )

        arm_specs = [ArmSpec(name=BASELINE_ARM)] + [
            ArmSpec(
                name=arm,
                generator=gen.generator_id,
                generator_version=gen.version,
                semantic_class=gen.semantic_class,
            )
            for arm, gen in self.arms.items()
        ]
        return RobustnessPlan(
            study_id=self.study_id,
            task_ids=tuple(kept),
            runs_per_task=self.runs_per_task,
            base_seed=self.base_seed,
            perturbation_seed=self.perturbation_seed,
            arms=tuple(arm_specs),
            variants=tuple(variants),
            reports=tuple(reports),
            excluded=tuple(excluded),
            benchmark=metadata,
            grader_fingerprint=grader.fingerprint() if grader else None,
            planned=tuple(planned),
        )
