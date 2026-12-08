from pathlib import Path

import pytest

from agentproof.benchmarks import SyntheticBenchmarkAdapter
from agentproof.domain import PerturbationFamily, SemanticClass
from agentproof.perturbations.paraphrase import TemplateParaphrase, protected_tokens

ROOT = Path(__file__).resolve().parents[2]
ADAPTER = SyntheticBenchmarkAdapter(root=ROOT)


@pytest.mark.parametrize("task_id", ["t1", "t2"])
@pytest.mark.parametrize("seed", range(12))
def test_paraphrases_preserve_protected_tokens_and_change_text(task_id, seed):
    ctx = ADAPTER.task_context(task_id)
    p = TemplateParaphrase().generate(ctx, seed)
    assert p.variant.instruction != ctx.instruction
    assert protected_tokens(p.variant.instruction) == protected_tokens(ctx.instruction)
    assert p.condition.changed_fields == ("instruction",)
    assert p.condition.family is PerturbationFamily.PROMPT_PARAPHRASE
    assert p.condition.semantic_class is SemanticClass.PRESERVING
    assert p.variant.inputs == ctx.inputs


def test_deterministic_and_seed_varied():
    ctx = ADAPTER.task_context("t2")
    gen = TemplateParaphrase()
    assert gen.generate(ctx, 3) == gen.generate(ctx, 3)
    assert len({gen.paraphrase(ctx.instruction, s) for s in range(12)}) >= 3


def test_protected_tokens():
    assert protected_tokens('Find C-42 and "Lausanne" in 2 rows') == {
        "C-42": 1,
        '"Lausanne"': 1,
        "2": 1,
    }


def test_paraphrased_runs_keep_grading_outcome(tmp_path):
    """Invariance: the mock agent's outcome is identical on base and paraphrased tasks."""
    from agentproof.agents import DeterministicMockAgent, MockScript
    from agentproof.benchmarks import RunSubmission

    script = MockScript.from_file(ROOT / "examples/mock_agent_script.json")
    for task_id in ("t1", "t2"):
        ctx = ADAPTER.task_context(task_id)
        variant = TemplateParaphrase().generate(ctx, 1).variant
        agent = DeterministicMockAgent(script)
        from agentproof.agents import AgentRunContext

        branch_base = agent.choose_branch(AgentRunContext(run_id="r", seed=9, task=ctx))
        branch_var = agent.choose_branch(AgentRunContext(run_id="r", seed=9, task=variant))
        assert branch_base == branch_var
        sub = RunSubmission(run_id="r", task=variant.ref, final_output=None)
        assert ADAPTER.grade(sub).grader_version == 1
