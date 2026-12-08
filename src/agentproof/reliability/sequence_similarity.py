"""Action-sequence similarity across repeated runs (Task 3.8).

Over normalized v1 action sequences (observable actions only, never
chain-of-thought): ``edit_similarity`` = 1 − Levenshtein(a, b) / max(|a|, |b|)
and ``lcs_similarity`` = 2·LCS(a, b) / (|a| + |b|); two empty sequences have
similarity 1. Order matters. ``task_trajectory_similarity`` reports both
together with the order-free distribution similarity of Task 3.7.
"""

from __future__ import annotations

from collections.abc import Sequence

from agentproof.domain.base import DomainModel, Identifier
from agentproof.reliability.action_distribution import distribution_similarity, mean_pairwise

Seq = Sequence[str]


def levenshtein(a: Seq, b: Seq) -> int:
    prev = list(range(len(b) + 1))
    for i, x in enumerate(a, 1):
        cur = [i]
        for j, y in enumerate(b, 1):
            cur.append(min(prev[j] + 1, cur[j - 1] + 1, prev[j - 1] + (x != y)))
        prev = cur
    return prev[-1]


def lcs_length(a: Seq, b: Seq) -> int:
    prev = [0] * (len(b) + 1)
    for x in a:
        cur = [0]
        for j, y in enumerate(b, 1):
            cur.append(prev[j - 1] + 1 if x == y else max(prev[j], cur[j - 1]))
        prev = cur
    return prev[-1]


def edit_similarity(a: Seq, b: Seq) -> float:
    longest = max(len(a), len(b))
    return 1.0 if longest == 0 else 1.0 - levenshtein(a, b) / longest


def lcs_similarity(a: Seq, b: Seq) -> float:
    total = len(a) + len(b)
    return 1.0 if total == 0 else 2 * lcs_length(a, b) / total


class TaskTrajectorySimilarity(DomainModel):
    task_id: Identifier
    n_trajectories: int
    action_distribution_similarity: float | None
    edit_similarity: float | None
    lcs_similarity: float | None
    vocabulary_version: str = "v1"


def task_trajectory_similarity(task_id: str, sequences: Sequence[Seq]) -> TaskTrajectorySimilarity:
    return TaskTrajectorySimilarity(
        task_id=task_id,
        n_trajectories=len(sequences),
        action_distribution_similarity=mean_pairwise(sequences, distribution_similarity),
        edit_similarity=mean_pairwise(sequences, edit_similarity),
        lcs_similarity=mean_pairwise(sequences, lcs_similarity),
    )
