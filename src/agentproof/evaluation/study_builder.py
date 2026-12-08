"""Build pre-specified studies from research configs (Task 7.2).

``build_study_plan(study, adapter)`` turns a loaded ``ResearchStudy`` into a
frozen plan:

* **task slice** — ``select_task_slice`` groups tasks by an agent-visible
  metadata field (e.g. GAIA ``level``), keeps the allowed values, and takes up
  to ``max_tasks_per_value`` per group ordered by a seeded hash of the task id.
  Selection never looks at results or gold;
* **repeated runs** — a ``RepeatedRunStudy`` over the slice with the configured
  runs per task and base seed;
* **perturbation policy** — each configured family maps to a generator and
  must be supported by the adapter's declared capabilities (instruction-level
  families need ``prompt_perturbation``; structural families need
  ``structural_perturbation``; families without a context-level generator are
  rejected rather than silently skipped); the generators feed a
  ``MatchedRobustnessStudy`` with invariant validation;
* **calibration** — the channel, bins, validation fraction and target risks
  are carried into the plan unchanged.

``StudyPlan.plan_hash`` fingerprints all of it so the plan can be frozen in the
research protocol registry before any run.
"""

from __future__ import annotations

from collections import defaultdict

from agentproof.benchmarks.base import BenchmarkAdapter, Capability
from agentproof.config.loader import ResearchStudy
from agentproof.config.models import CalibrationStudySpec, PerturbationConfig, TaskSliceSpec
from agentproof.domain.base import DomainModel, sha256_hex
from agentproof.evaluation.robustness import MatchedRobustnessStudy
from agentproof.evaluation.study import RepeatedRunStudy
from agentproof.perturbations.base import PerturbationGenerator
from agentproof.perturbations.distractors import DistractorContext
from agentproof.perturbations.paraphrase import TemplateParaphrase
from agentproof.perturbations.structural import (
    FormatChange,
    OptionalMetadataInsertion,
    ReorderInputFields,
)


class StudyPlanError(ValueError):
    pass


GENERATORS: dict[str, tuple[Capability, type[PerturbationGenerator]]] = {
    "prompt_paraphrase": (Capability.PROMPT_PERTURBATION, TemplateParaphrase),
    "add_irrelevant_context": (Capability.PROMPT_PERTURBATION, DistractorContext),
    "harmless_format_change": (Capability.PROMPT_PERTURBATION, FormatChange),
    "reorder_independent_fields": (Capability.STRUCTURAL_PERTURBATION, ReorderInputFields),
    "optional_metadata_insertion": (
        Capability.STRUCTURAL_PERTURBATION,
        OptionalMetadataInsertion,
    ),
}


def select_task_slice(adapter: BenchmarkAdapter, spec: TaskSliceSpec | None) -> list[str]:
    spec = spec or TaskSliceSpec()
    refs = adapter.list_tasks(spec.split)
    if spec.metadata_field is None:
        groups: dict[str, list[str]] = {"all": [r.task_id for r in refs]}
    else:
        groups = defaultdict(list)
        allowed = {str(v) for v in spec.allowed_values}
        for r in refs:
            value = adapter.task_context(r.task_id).metadata.get(spec.metadata_field)
            if value is None or (allowed and str(value) not in allowed):
                continue
            groups[str(value)].append(r.task_id)
    selected: list[str] = []
    for key in sorted(groups):
        ordered = sorted(groups[key], key=lambda t: sha256_hex([spec.selection_seed, t]))
        selected.extend(
            ordered[: spec.max_tasks_per_value] if spec.max_tasks_per_value else ordered
        )
    return sorted(selected)


def perturbation_arms(
    config: PerturbationConfig | None, adapter: BenchmarkAdapter
) -> dict[str, PerturbationGenerator]:
    if config is None:
        return {}
    if config.semantics_changing.enabled:
        raise StudyPlanError("semantics-changing variants need explicit gold; not built here")
    arms: dict[str, PerturbationGenerator] = {}
    for family in [*config.semantics_preserving, *config.structural]:
        if family not in GENERATORS:
            raise StudyPlanError(f"no context-level generator for {family!r}")
        capability, cls = GENERATORS[family]
        if not adapter.supports(capability):
            raise StudyPlanError(f"{adapter.adapter_id} does not support {family} ({capability})")
        arms[family] = cls()
    return arms


class StudyPlan(DomainModel):
    name: str
    task_ids: tuple[str, ...]
    repeated: RepeatedRunStudy
    perturbation_families: tuple[str, ...]
    perturbation_seed: int
    calibration: CalibrationStudySpec | None
    benchmark_comparability_key: str
    config_fingerprints: dict[str, str]

    def plan_hash(self) -> str:
        return sha256_hex(self)

    def robustness_study(self, adapter: BenchmarkAdapter) -> MatchedRobustnessStudy:
        arms = {f: GENERATORS[f][1]() for f in self.perturbation_families}
        return MatchedRobustnessStudy(
            study_id=f"{self.name}_robustness",
            task_ids=self.task_ids,
            runs_per_task=self.repeated.runs_per_task,
            arms=arms,
            base_seed=self.repeated.base_seed,
            perturbation_seed=self.perturbation_seed,
        )


def build_study_plan(study: ResearchStudy, adapter: BenchmarkAdapter) -> StudyPlan:
    cfg = study.study.config
    runs = study.runs_per_task
    if runs is None:
        raise StudyPlanError("runs_per_task must come from the study or reliability config")
    task_ids = select_task_slice(adapter, cfg.task_slice)
    if not task_ids:
        raise StudyPlanError("the task slice is empty")
    arms = perturbation_arms(study.perturbation.config if study.perturbation else None, adapter)
    if cfg.calibration is not None and not adapter.supports(Capability.TRAJECTORY_CAPTURE):
        raise StudyPlanError("calibration studies need trajectory capture for confidence")
    fingerprints = {
        name: loaded.provenance.canonical_sha256
        for name, loaded in (
            ("study", study.study),
            ("benchmark", study.benchmark),
            ("agent", study.agent),
            ("reliability", study.reliability),
            ("perturbation", study.perturbation),
        )
        if loaded is not None
    }
    return StudyPlan(
        name=cfg.name,
        task_ids=tuple(task_ids),
        repeated=RepeatedRunStudy(
            study_id=cfg.name, task_ids=tuple(task_ids), runs_per_task=runs, base_seed=cfg.base_seed
        ),
        perturbation_families=tuple(arms),
        perturbation_seed=cfg.base_seed,
        calibration=cfg.calibration,
        benchmark_comparability_key=adapter.benchmark_metadata().comparability_key(),
        config_fingerprints=fingerprints,
    )
