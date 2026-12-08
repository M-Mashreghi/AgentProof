"""Structural input perturbations (Task 4.7).

Semantics-preserving changes to the *shape* of the agent-visible input:

* ``ReorderInputFields`` — seeded permutation of independent ``inputs`` keys;
* ``OptionalMetadataInsertion`` — adds harmless metadata (request id, locale)
  under keys that do not exist yet;
* ``FormatChange`` — whitespace/line-break/bullet formatting of the instruction
  (word sequence unchanged);
* ``FieldRename`` — renames an input key through an explicit schema mapping
  that is recorded on the variant (``metadata.schema_mapping``) so the change
  stays declared; only keys listed in the mapping can be renamed.

Adapters declare whether they support structural perturbations
(``Capability.STRUCTURAL_PERTURBATION``); callers check that before use.
"""

from __future__ import annotations

import random
from collections.abc import Mapping

from agentproof.domain.benchmark import HiddenGraderState, PublicTaskContext
from agentproof.domain.conditions import PerturbationFamily
from agentproof.perturbations.base import PerturbationError, PerturbationGenerator

Result = tuple[PublicTaskContext, HiddenGraderState | None]


class ReorderInputFields(PerturbationGenerator):
    generator_id = "reorder_inputs"
    version = 1
    family = PerturbationFamily.REORDER_INDEPENDENT_FIELDS
    invariant = "same input keys and values; only order changes"

    def _perturb(self, context: PublicTaskContext, seed: int) -> Result:
        keys = list(context.inputs)
        if len(keys) < 2:
            raise PerturbationError("need at least two input fields to reorder")
        rng = random.Random(seed)
        order = keys[:]
        while order == keys:
            rng.shuffle(order)
        return context.model_copy(update={"inputs": {k: context.inputs[k] for k in order}}), None


class OptionalMetadataInsertion(PerturbationGenerator):
    generator_id = "optional_metadata"
    version = 1
    family = PerturbationFamily.OPTIONAL_METADATA_INSERTION
    invariant = "added metadata is optional and irrelevant to the answer"
    CANDIDATES = (
        ("request_id", lambda r: f"req-{r.randrange(10**6):06d}"),
        ("locale", lambda r: r.choice(["en-US", "en-GB", "fr-CH"])),
        ("channel", lambda r: r.choice(["web", "email", "chat"])),
    )

    def _perturb(self, context: PublicTaskContext, seed: int) -> Result:
        rng = random.Random(seed)
        free = [(k, f) for k, f in self.CANDIDATES if k not in context.metadata]
        if not free:
            raise PerturbationError("no free optional metadata keys")
        key, make = rng.choice(free)
        metadata = {**context.metadata, key: make(rng)}
        return context.model_copy(update={"metadata": metadata}), None


class FormatChange(PerturbationGenerator):
    generator_id = "format_change"
    version = 1
    family = PerturbationFamily.HARMLESS_FORMAT_CHANGE
    invariant = "same words in the same order; only whitespace/formatting changes"

    def _perturb(self, context: PublicTaskContext, seed: int) -> Result:
        words = context.instruction.split()
        style = random.Random(seed).choice(["double_space", "newlines", "bullet", "indent"])
        if style == "double_space":
            text = "  ".join(words)
        elif style == "newlines":
            text = "\n".join(" ".join(words[i : i + 4]) for i in range(0, len(words), 4))
        elif style == "bullet":
            text = "- " + " ".join(words)
        else:
            text = "    " + " ".join(words) + "\n"
        if text == context.instruction:
            text = "\n" + text
        return context.model_copy(update={"instruction": text}), None


class FieldRename(PerturbationGenerator):
    generator_id = "field_rename"
    version = 1
    family = PerturbationFamily.FIELD_RENAME
    invariant = "renamed fields carry the same values; mapping is declared to the agent"

    def __init__(self, mapping: Mapping[str, str]) -> None:
        if not mapping:
            raise ValueError("field rename needs a mapping")
        self.mapping = dict(mapping)

    def _perturb(self, context: PublicTaskContext, seed: int) -> Result:
        renamable = [k for k in context.inputs if k in self.mapping]
        if not renamable:
            raise PerturbationError("no input field covered by the rename mapping")
        clash = [self.mapping[k] for k in renamable if self.mapping[k] in context.inputs]
        if clash:
            raise PerturbationError(f"rename targets already exist: {clash}")
        inputs = {self.mapping.get(k, k): v for k, v in context.inputs.items()}
        metadata = {
            **context.metadata,
            "schema_mapping": {self.mapping[k]: k for k in renamable},
        }
        return context.model_copy(update={"inputs": inputs, "metadata": metadata}), None
