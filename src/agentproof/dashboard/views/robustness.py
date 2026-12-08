"""Robustness view (Task 8.5).

Matched baseline-vs-arm comparisons (same task, repeat index and seed) for
prompt/structural perturbations and controlled faults, a task × arm
degradation heatmap, and provenance per arm read from the stored run
artifacts: perturbation family, generator@version, semantic class and seeds;
fault kind, target, trigger and seed. Semantics-preserving and
semantics-changing arms are labelled and never pooled; there is no overall
robustness score.
"""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Sequence
from typing import Any

from agentproof.dashboard.store import EvaluationStore
from agentproof.domain.base import DomainModel
from agentproof.domain.conditions import FaultCondition, PerturbationCondition, SemanticClass
from agentproof.reliability.observations import RunObservation
from agentproof.reliability.robustness import FORMULA, ArmInfo, compare_arm

Row = dict[str, Any]
BASELINE_ARM = "baseline"


class ArmProvenance(DomainModel):
    arm: str
    kind: str  # baseline | perturbation | fault | mixed
    semantic_class: SemanticClass | None
    generators: tuple[str, ...]
    families: tuple[str, ...]
    perturbation_seeds: tuple[int, ...]
    faults: tuple[str, ...]  # kind->target@trigger seed
    n_runs: int


class RobustnessView(DomainModel):
    formula: str
    arms: tuple[Row, ...]
    heatmap: tuple[Row, ...]  # one row per task, one column per arm
    provenance: tuple[ArmProvenance, ...]
    notes: tuple[str, ...]


def _arm_name(pert: PerturbationCondition | None, faults: Sequence[FaultCondition]) -> str:
    parts = []
    if pert is not None:
        parts.append(f"{pert.family.value}/{pert.generator}@{pert.generator_version}")
    parts += [f"fault:{f.kind.value}->{f.target}" for f in faults]
    return " + ".join(parts) or BASELINE_ARM


def assign_arms(
    store: EvaluationStore, evaluation_key: str
) -> tuple[dict[str, str], list[ArmProvenance]]:
    """run_id -> arm name, plus provenance per arm, from stored perturbation/request artifacts."""
    arm_of: dict[str, str] = {}
    info: dict[str, dict[str, Any]] = defaultdict(
        lambda: {"pert": [], "faults": set(), "classes": set(), "kinds": set(), "n": 0}
    )
    for run in store.runs(evaluation_key):
        data = store.artifacts(run)
        raw = data.get("perturbation", {})
        pert = (
            PerturbationCondition.model_validate(raw)
            if raw and raw.get("perturbation_id", "") != "baseline" and "generator" in raw
            else None
        )
        faults = [FaultCondition.model_validate(f) for f in data["request"].get("faults", [])]
        name = _arm_name(pert, faults)
        arm_of[run.run_id] = name
        slot = info[name]
        slot["n"] += 1
        if pert is not None:
            slot["pert"].append(pert)
            slot["classes"].add(pert.semantic_class)
            slot["kinds"].add("perturbation")
        for f in faults:
            slot["faults"].add(f"{f.kind.value}->{f.target}@call{f.trigger.on_call} seed={f.seed}")
            slot["kinds"].add("fault")
    provenance = []
    for name, slot in sorted(info.items()):
        kinds = slot["kinds"]
        classes = slot["classes"]
        provenance.append(
            ArmProvenance(
                arm=name,
                kind=BASELINE_ARM if not kinds else kinds.pop() if len(kinds) == 1 else "mixed",
                semantic_class=next(iter(classes)) if len(classes) == 1 else None,
                generators=tuple(
                    sorted({f"{p.generator}@{p.generator_version}" for p in slot["pert"]})
                ),
                families=tuple(sorted({p.family.value for p in slot["pert"]})),
                perturbation_seeds=tuple(sorted({p.seed for p in slot["pert"]})),
                faults=tuple(sorted(slot["faults"])),
                n_runs=slot["n"],
            )
        )
    return arm_of, provenance


def robustness_view(
    observations: Sequence[RunObservation],
    arm_of: dict[str, str],
    provenance: Sequence[ArmProvenance],
) -> RobustnessView:
    groups: dict[str, list[RunObservation]] = defaultdict(list)
    for o in observations:
        groups[arm_of[o.run_id]].append(o)
    if BASELINE_ARM not in groups:
        raise ValueError("no baseline runs: robustness needs a matched baseline arm")
    prov = {p.arm: p for p in provenance}
    rows: list[Row] = []
    heat: dict[str, dict[str, float]] = defaultdict(dict)
    for name in sorted(a for a in groups if a != BASELINE_ARM):
        p = prov[name]
        cmp = compare_arm(
            groups[BASELINE_ARM],
            groups[name],
            ArmInfo(name=name, kind=p.kind, semantic_class=p.semantic_class),
        )
        rows.append(
            {
                "arm": name,
                "kind": p.kind,
                "semantic_class": p.semantic_class.value if p.semantic_class else None,
                "pairs": cmp.n_pairs,
                "excluded_pairs": cmp.excluded_pairs,
                "baseline_success": cmp.baseline_success,
                "arm_success": cmp.arm_success,
                "degradation": cmp.degradation,
                "relative_degradation": cmp.relative_degradation,
                "baseline_only": cmp.baseline_only,
                "arm_only": cmp.arm_only,
                "token_overhead": cmp.mean_token_overhead,
                "cost_overhead_usd": None
                if cmp.mean_cost_overhead_usd is None
                else str(cmp.mean_cost_overhead_usd),
            }
        )
        for task, d in cmp.per_task_degradation.items():
            heat[task][name] = round(d, 4)
    heatmap = tuple({"task_id": t, **cols} for t, cols in sorted(heat.items()))
    notes = []
    if any(r["semantic_class"] == SemanticClass.CHANGING.value for r in rows):
        notes.append(
            "semantics-changing arms change the task and its gold; they are not robustness "
            "degradations of the same task and are never pooled with preserving arms"
        )
    return RobustnessView(
        formula=FORMULA,
        arms=tuple(rows),
        heatmap=heatmap,
        provenance=tuple(provenance),
        notes=tuple(notes),
    )
