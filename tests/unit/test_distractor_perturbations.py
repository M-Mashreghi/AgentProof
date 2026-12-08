from pathlib import Path

import pytest

from agentproof.benchmarks import SyntheticBenchmarkAdapter
from agentproof.perturbations import PerturbationError
from agentproof.perturbations.distractors import DISTRACTOR_BANK, DistractorContext
from agentproof.perturbations.paraphrase import protected_tokens

ROOT = Path(__file__).resolve().parents[2]
ADAPTER = SyntheticBenchmarkAdapter(root=ROOT)


@pytest.mark.parametrize("seed", range(5))
@pytest.mark.parametrize("task_id", ["t1", "t2"])
def test_instruction_distractors_keep_original_verbatim(seed, task_id):
    ctx = ADAPTER.task_context(task_id)
    p = DistractorContext(n=2).generate(ctx, seed)
    assert p.variant.instruction.startswith(ctx.instruction)
    assert protected_tokens(p.variant.instruction) == protected_tokens(ctx.instruction)
    assert p.condition.changed_fields == ("instruction",)


def test_inputs_placement():
    ctx = ADAPTER.task_context("t1")
    p = DistractorContext(n=3, placement="inputs").generate(ctx, 0)
    assert len(p.variant.inputs["context_notes"]) == 3
    assert p.condition.changed_fields == ("inputs.context_notes",)


def test_bank_is_fact_free_and_overlap_is_filtered():
    assert all(not protected_tokens(s) for s in DISTRACTOR_BANK)
    ctx = ADAPTER.task_context("t1").model_copy(update={"instruction": "Check the coffee machine."})
    assert all("coffee" not in s.lower() for s in DistractorContext().candidates(ctx))
    with pytest.raises(PerturbationError, match="not enough"):
        DistractorContext(n=len(DISTRACTOR_BANK)).generate(ctx, 0)


def test_deterministic():
    ctx = ADAPTER.task_context("t2")
    assert DistractorContext().generate(ctx, 4) == DistractorContext().generate(ctx, 4)
