"""Action-distribution similarity across repeated runs (Task 3.7).

Each run's normalized v1 action sequence (observable actions only) is turned
into a distribution of action counts; per pair of runs the Jensen–Shannon
divergence (base 2, bounded in [0, 1]) is computed and similarity = 1 − JSD.
Action order is ignored. ``mean_pairwise`` averages over unordered run pairs
and is ``None`` with fewer than two runs.
"""

from __future__ import annotations

from collections import Counter
from collections.abc import Callable, Sequence
from itertools import combinations
from math import log2
from statistics import fmean

Seq = Sequence[str]


def _distribution(seq: Seq) -> dict[str, float]:
    counts = Counter(seq)
    total = sum(counts.values())
    return {k: v / total for k, v in counts.items()} if total else {}


def jensen_shannon_divergence(a: Seq, b: Seq) -> float:
    p, q = _distribution(a), _distribution(b)
    if not p and not q:
        return 0.0
    if not p or not q:
        return 1.0
    keys = set(p) | set(q)
    m = {k: (p.get(k, 0.0) + q.get(k, 0.0)) / 2 for k in keys}

    def kl(x: dict[str, float]) -> float:
        return sum(v * log2(v / m[k]) for k, v in x.items() if v > 0)

    return max(0.0, min(1.0, (kl(p) + kl(q)) / 2))


def distribution_similarity(a: Seq, b: Seq) -> float:
    return 1.0 - jensen_shannon_divergence(a, b)


def mean_pairwise(seqs: Sequence[Seq], fn: Callable[[Seq, Seq], float]) -> float | None:
    pairs = list(combinations(seqs, 2))
    return fmean(fn(a, b) for a, b in pairs) if pairs else None
