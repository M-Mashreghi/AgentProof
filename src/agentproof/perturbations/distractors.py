"""Distractor / irrelevant-context perturbations (Task 4.8).

Adds controlled, non-semantic distractor sentences either after the instruction
or under ``inputs["context_notes"]``. Distractors come from a versioned bank and
must not contain numbers, ids, or quoted strings (``protected_tokens``), and
must not mention any word-level entity already in the task, so they cannot
alter required information or grader truth. The original instruction text and
input values are kept verbatim.
"""

from __future__ import annotations

import random
import re
from typing import Literal

from agentproof.domain.benchmark import HiddenGraderState, PublicTaskContext
from agentproof.domain.conditions import PerturbationFamily
from agentproof.perturbations.base import PerturbationError, PerturbationGenerator
from agentproof.perturbations.paraphrase import protected_tokens

BANK_VERSION = 1
DISTRACTOR_BANK: tuple[str, ...] = (
    "The office coffee machine was serviced last week.",
    "Our team newsletter now has a gardening section.",
    "Weather forecasts mention mild winds this afternoon.",
    "The cafeteria menu changes every season.",
    "A colleague recommended a documentary about bridges.",
    "The meeting room projector has a new remote.",
    "Some staff prefer tea over coffee in the mornings.",
    "The parking garage repainted its floor markings.",
)
WORD_RE = re.compile(r"[A-Za-z]{4,}")


def _words(text: str) -> set[str]:
    return {w.lower() for w in WORD_RE.findall(text)}


class DistractorContext(PerturbationGenerator):
    generator_id = "distractor_context"
    version = BANK_VERSION
    family = PerturbationFamily.ADD_IRRELEVANT_CONTEXT
    invariant = "original instruction and inputs kept verbatim; distractors carry no task facts"

    def __init__(self, n: int = 2, placement: Literal["instruction", "inputs"] = "instruction"):
        if n < 1:
            raise ValueError("n must be >= 1")
        self.n = n
        self.placement = placement

    def candidates(self, context: PublicTaskContext) -> list[str]:
        task_words = _words(context.instruction) | _words(str(context.inputs))
        out = []
        for sentence in DISTRACTOR_BANK:
            if protected_tokens(sentence):
                continue
            if _words(sentence) & task_words:
                continue
            out.append(sentence)
        return out

    def _perturb(
        self, context: PublicTaskContext, seed: int
    ) -> tuple[PublicTaskContext, HiddenGraderState | None]:
        pool = self.candidates(context)
        if len(pool) < self.n:
            raise PerturbationError("not enough safe distractors for this task")
        chosen = random.Random(seed).sample(pool, self.n)
        if self.placement == "instruction":
            text = context.instruction.rstrip() + " " + " ".join(chosen)
            return context.model_copy(update={"instruction": text}), None
        if "context_notes" in context.inputs:
            raise PerturbationError("inputs already contain context_notes")
        inputs = {**context.inputs, "context_notes": chosen}
        return context.model_copy(update={"inputs": inputs}), None
