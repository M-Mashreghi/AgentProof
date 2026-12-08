"""Model-vs-scaffold comparison with confounding labels (Task 6.11).

Agent evaluation units keep model, scaffold, system prompt, tools, memory,
reasoning settings, recovery policy and confidence channel separate. When two
units are compared:

* ``component_diff`` lists exactly which components changed;
* ``attribution_label`` is ``identical``, ``single:<component>`` (the only
  change, so a matched difference is descriptively attributable to it), or
  ``confounded:<a>+<b>...`` (several components changed together; the
  difference must not be credited to any one of them — e.g. a scaffold gain is
  not reported as a model gain);
* ``compare_units`` runs the matched paired comparison (Task 6.7) and attaches
  the label, the changed components, and provider-nondeterminism disclosure;
* ``single_component_pairs`` finds, among many units, the pairs that differ in
  exactly one component — the matched contrasts usable for model-only or
  scaffold-only descriptive comparisons.

These are descriptive matched comparisons, not causal effect estimates.
"""

from __future__ import annotations

from collections.abc import Iterable, Sequence
from itertools import combinations

from agentproof.domain.agent_unit import AgentEvaluationUnit
from agentproof.domain.base import DomainModel
from agentproof.reliability.observations import RunObservation
from agentproof.statistics.paired import PairedComparison, compare_paired

COMPONENTS: tuple[str, ...] = (
    "model",
    "scaffold",
    "system_prompt",
    "tools",
    "memory",
    "reasoning",
    "recovery_policy_id",
    "confidence_channel",
)


def component_diff(a: AgentEvaluationUnit, b: AgentEvaluationUnit) -> tuple[str, ...]:
    return tuple(c for c in COMPONENTS if getattr(a, c) != getattr(b, c))


def attribution_label(changed: Sequence[str]) -> str:
    if not changed:
        return "identical"
    if len(changed) == 1:
        return f"single:{changed[0]}"
    return "confounded:" + "+".join(changed)


class UnitComparison(DomainModel):
    unit_a: str
    unit_b: str
    changed_components: tuple[str, ...]
    attribution: str
    attributable_to: str | None
    provider_nondeterministic: bool
    comparison: PairedComparison
    note: str


def compare_units(
    unit_a: AgentEvaluationUnit,
    runs_a: Iterable[RunObservation],
    unit_b: AgentEvaluationUnit,
    runs_b: Iterable[RunObservation],
    comparability_key: str,
    *,
    n_boot: int = 2000,
    seed: int = 0,
) -> UnitComparison:
    changed = component_diff(unit_a, unit_b)
    label = attribution_label(changed)
    id_a = f"{unit_a.agent_id}@v{unit_a.agent_version}"
    id_b = f"{unit_b.agent_id}@v{unit_b.agent_version}"
    comparison = compare_paired(
        id_a, runs_a, comparability_key, id_b, runs_b, comparability_key, n_boot=n_boot, seed=seed
    )
    if len(changed) == 1:
        note = f"Matched descriptive difference; only the {changed[0]} changed."
    elif changed:
        note = (
            "Confounded: " + ", ".join(changed) + " changed together; the difference cannot be "
            "attributed to any single component."
        )
    else:
        note = "Units are identical; differences reflect run-to-run variability."
    return UnitComparison(
        unit_a=id_a,
        unit_b=id_b,
        changed_components=changed,
        attribution=label,
        attributable_to=changed[0] if len(changed) == 1 else None,
        provider_nondeterministic=(
            unit_a.model.provider_nondeterministic or unit_b.model.provider_nondeterministic
        ),
        comparison=comparison,
        note=note,
    )


class ComponentContrast(DomainModel):
    unit_a: str
    unit_b: str
    component: str


def single_component_pairs(units: Sequence[AgentEvaluationUnit]) -> list[ComponentContrast]:
    out = []
    for a, b in combinations(units, 2):
        changed = component_diff(a, b)
        if len(changed) == 1:
            out.append(
                ComponentContrast(
                    unit_a=f"{a.agent_id}@v{a.agent_version}",
                    unit_b=f"{b.agent_id}@v{b.agent_version}",
                    component=changed[0],
                )
            )
    return sorted(out, key=lambda c: (c.component, c.unit_a, c.unit_b))
