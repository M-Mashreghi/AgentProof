from agentproof.domain.agent_unit import (
    AgentEvaluationUnit,
    ModelComponent,
    ReasoningComponent,
    ScaffoldComponent,
)
from agentproof.domain.grading import OutcomeClass
from agentproof.reliability.observations import RunObservation
from agentproof.statistics.attribution import (
    attribution_label,
    compare_units,
    component_diff,
    single_component_pairs,
)


def unit(agent, model="m1", scaffold="react", effort=None):
    return AgentEvaluationUnit(
        agent_id=agent,
        agent_version=1,
        model=ModelComponent(provider="mock", model_id=model, provider_nondeterministic=False),
        scaffold=ScaffoldComponent(name=scaffold, version=1),
        reasoning=ReasoningComponent(effort=effort),
    )


BASE = unit("base")
NEW_MODEL = unit("new_model", model="m2")
NEW_SCAFFOLD = unit("new_scaffold", scaffold="planner")
BOTH = unit("both", model="m2", scaffold="planner")


def runs(prefix, succ):
    return [
        RunObservation(
            run_id=f"r_{prefix}_{t}_{i}",
            task_id=t,
            condition_key="k",
            repeat_index=i,
            seed=i,
            outcome=OutcomeClass.AGENT_SUCCESS if i < succ[t] else OutcomeClass.AGENT_FAILURE,
        )
        for t in succ
        for i in range(4)
    ]


def test_diff_and_labels():
    assert component_diff(BASE, NEW_MODEL) == ("model",)
    assert attribution_label(component_diff(BASE, BOTH)) == "confounded:model+scaffold"
    assert attribution_label(()) == "identical"


def test_confounded_comparison_is_not_attributed():
    a = runs("a", {"t1": 1, "t2": 2})
    b = runs("b", {"t1": 3, "t2": 4})
    c = compare_units(BASE, a, BOTH, b, "bench@1", n_boot=100)
    assert c.attributable_to is None and c.attribution.startswith("confounded")
    assert "cannot be attributed" in c.note
    assert c.comparison.mean_difference == 0.5
    single = compare_units(BASE, a, NEW_SCAFFOLD, b, "bench@1", n_boot=100)
    assert single.attributable_to == "scaffold" and single.provider_nondeterministic is False


def test_single_component_contrasts():
    pairs = single_component_pairs([BASE, NEW_MODEL, NEW_SCAFFOLD, BOTH, unit("r", effort="high")])
    got = {(p.component, p.unit_a, p.unit_b) for p in pairs}
    assert ("model", "base@v1", "new_model@v1") in got
    assert ("scaffold", "base@v1", "new_scaffold@v1") in got
    assert ("model", "new_scaffold@v1", "both@v1") in got
    assert ("reasoning", "base@v1", "r@v1") in got
    assert not any(p.unit_a == "base@v1" and p.unit_b == "both@v1" for p in pairs)
