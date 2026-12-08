"""Multiple-comparison / search registry (Task 6.8).

Every configuration that was tried while choosing a reported system is logged:
agents, models, scaffolds, prompts, thresholds, perturbation sets, recovery
policies, hyperparameters. The registry discloses how broad the search was so
a best-of-N result is not presented as a single pre-planned comparison.

* ``register`` appends an evaluation (candidate, config hash, split, metric,
  value) in order; entries are immutable;
* ``select`` marks the chosen candidate of a search kind. Selecting on the
  test split, or after any test-split evaluation of that kind was registered,
  is flagged as ``test_peeking``;
* ``disclosure`` reports, per kind, candidates, evaluations, splits used,
  selected ids, the peeking flag, and a Bonferroni per-comparison alpha;
* ``holm_adjust`` gives Holm–Bonferroni adjusted p-values for a family of
  comparisons;
* ``registry_hash`` fingerprints the full log for the research protocol.
"""

from __future__ import annotations

from collections.abc import Sequence
from enum import StrEnum

from agentproof.domain.base import DomainModel, Identifier, sha256_hex


class SearchKind(StrEnum):
    AGENT = "agent"
    MODEL = "model"
    SCAFFOLD = "scaffold"
    PROMPT = "prompt"
    THRESHOLD = "threshold"
    PERTURBATION = "perturbation"
    RECOVERY_POLICY = "recovery_policy"
    HYPERPARAMETER = "hyperparameter"


class Split(StrEnum):
    TRAIN = "train"
    VALIDATION = "validation"
    TEST = "test"


class SearchEntry(DomainModel):
    order: int
    kind: SearchKind
    candidate_id: Identifier
    config_hash: str
    split: Split
    metric: str
    value: float | None


class Selection(DomainModel):
    order: int
    kind: SearchKind
    candidate_id: Identifier
    selected_on: Split
    test_peeking: bool


class KindDisclosure(DomainModel):
    kind: SearchKind
    n_candidates: int
    n_evaluations: int
    splits: tuple[Split, ...]
    selected: tuple[str, ...]
    test_peeking: bool
    bonferroni_alpha: float | None


class SearchRegistry:
    def __init__(self, study_id: str, alpha: float = 0.05) -> None:
        self.study_id = study_id
        self.alpha = alpha
        self.entries: list[SearchEntry] = []
        self.selections: list[Selection] = []

    def _order(self) -> int:
        return len(self.entries) + len(self.selections)

    def register(
        self,
        kind: SearchKind,
        candidate_id: str,
        config: object,
        *,
        split: Split,
        metric: str,
        value: float | None,
    ) -> SearchEntry:
        entry = SearchEntry(
            order=self._order(),
            kind=kind,
            candidate_id=candidate_id,
            config_hash=sha256_hex(config),
            split=split,
            metric=metric,
            value=value,
        )
        self.entries.append(entry)
        return entry

    def select(self, kind: SearchKind, candidate_id: str, *, selected_on: Split) -> Selection:
        evaluated = [e for e in self.entries if e.kind is kind and e.candidate_id == candidate_id]
        if not evaluated:
            raise ValueError(f"{candidate_id} was never registered as a {kind.value} candidate")
        peeked = selected_on is Split.TEST or any(
            e.kind is kind and e.split is Split.TEST for e in self.entries
        )
        selection = Selection(
            order=self._order(),
            kind=kind,
            candidate_id=candidate_id,
            selected_on=selected_on,
            test_peeking=peeked,
        )
        self.selections.append(selection)
        return selection

    def disclosure(self) -> tuple[KindDisclosure, ...]:
        out = []
        for kind in SearchKind:
            entries = [e for e in self.entries if e.kind is kind]
            if not entries:
                continue
            candidates = {e.candidate_id for e in entries}
            chosen = [s for s in self.selections if s.kind is kind]
            out.append(
                KindDisclosure(
                    kind=kind,
                    n_candidates=len(candidates),
                    n_evaluations=len(entries),
                    splits=tuple(sorted({e.split for e in entries}, key=list(Split).index)),
                    selected=tuple(s.candidate_id for s in chosen),
                    test_peeking=any(s.test_peeking for s in chosen),
                    bonferroni_alpha=self.alpha / len(candidates),
                )
            )
        return tuple(out)

    def registry_hash(self) -> str:
        return sha256_hex(
            {
                "study_id": self.study_id,
                "entries": [e.model_dump(mode="json") for e in self.entries],
                "selections": [s.model_dump(mode="json") for s in self.selections],
            }
        )


def holm_adjust(p_values: Sequence[float]) -> list[float]:
    """Holm–Bonferroni adjusted p-values, in the input order."""
    if any(not 0 <= p <= 1 for p in p_values):
        raise ValueError("p-values must be in [0, 1]")
    m = len(p_values)
    order = sorted(range(m), key=lambda i: p_values[i])
    adjusted = [0.0] * m
    running = 0.0
    for rank, i in enumerate(order):
        running = max(running, min(1.0, (m - rank) * p_values[i]))
        adjusted[i] = running
    return adjusted
