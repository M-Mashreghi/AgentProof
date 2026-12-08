"""Template-based prompt paraphrases (Task 4.6).

Deterministic, versioned, API-free paraphrasing of the instruction. Each rule
rewrites wording only; the seed selects which applicable rules are applied.
``protected_tokens`` (numbers, ids such as ``C-42``/``O-100``, quoted strings)
must survive unchanged — a variant that drops or alters one is rejected, which
keeps the expected outcome invariant.
"""

from __future__ import annotations

import random
import re
from collections import Counter
from collections.abc import Callable

from agentproof.domain.benchmark import HiddenGraderState, PublicTaskContext
from agentproof.domain.conditions import PerturbationFamily
from agentproof.perturbations.base import PerturbationError, PerturbationGenerator

PROTECTED_RE = re.compile(r'"[^"]*"|\'[^\']*\'|\b[A-Z]{1,4}-\d+\b|-?\d+(?:\.\d+)?')

# (old phrase, new phrase) — whole-word, case-sensitive, meaning-preserving.
SYNONYMS: tuple[tuple[str, str], ...] = (
    ("Find", "Look up"),
    ("find", "look up"),
    ("return", "report"),
    ("Return", "Report"),
    ("using", "with"),
    ("Look up", "Retrieve"),
    ("report", "give"),
    ("Check", "Verify"),
    ("request", "ask for"),
)


def protected_tokens(text: str) -> Counter[str]:
    return Counter(PROTECTED_RE.findall(text))


def _lower_first(text: str) -> str:
    return text[:1].lower() + text[1:] if text[:2] != text[:2].upper() else text


def _please(text: str) -> str:
    return text if text.lower().startswith("please") else f"Please {_lower_first(text)}"


def _could_you(text: str) -> str:
    body = text.rstrip(".")
    if body.endswith("?") or body.lower().startswith("could you"):
        return text
    return f"Could you {_lower_first(body)}?"


def _task_prefix(text: str) -> str:
    return text if text.startswith("Task:") else f"Task: {text}"


def _synonyms(rng: random.Random) -> Callable[[str], str]:
    def apply(text: str) -> str:
        options = [(a, b) for a, b in SYNONYMS if re.search(rf"\b{re.escape(a)}\b", text)]
        if not options:
            return text
        a, b = rng.choice(options)
        return re.sub(rf"\b{re.escape(a)}\b", b, text, count=1)

    return apply


class TemplateParaphrase(PerturbationGenerator):
    generator_id = "template_paraphrase"
    version = 1
    family = PerturbationFamily.PROMPT_PARAPHRASE
    invariant = "instruction meaning, numbers, ids and quoted strings unchanged"

    def paraphrase(self, text: str, seed: int) -> str:
        rng = random.Random(seed)
        frames = [_please, _could_you, _task_prefix]
        steps: list[Callable[[str], str]] = [_synonyms(rng)]
        if rng.random() < 0.5:
            steps.append(_synonyms(rng))
        steps.append(rng.choice(frames))
        out = text
        for step in steps:
            out = step(out)
        if out == text:
            out = _task_prefix(text)
        return out

    def _perturb(
        self, context: PublicTaskContext, seed: int
    ) -> tuple[PublicTaskContext, HiddenGraderState | None]:
        new = self.paraphrase(context.instruction, seed)
        if protected_tokens(new) != protected_tokens(context.instruction):
            raise PerturbationError("paraphrase altered protected numbers/ids/quotes")
        return context.model_copy(update={"instruction": new}), None
