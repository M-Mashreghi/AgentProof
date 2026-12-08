import pytest

from agentproof.reliability.action_distribution import (
    distribution_similarity,
    jensen_shannon_divergence,
    mean_pairwise,
)

A = ["plan", "tool:calc", "final"]
B = ["plan", "tool:calc", "tool:calc", "final"]
C = ["final", "tool:calc", "plan"]


def test_jsd_bounds_and_hand_values():
    assert jensen_shannon_divergence(A, A) == 0.0
    assert jensen_shannon_divergence(["x"], ["y"]) == pytest.approx(1.0)
    assert jensen_shannon_divergence([], []) == 0.0
    assert jensen_shannon_divergence([], ["x"]) == 1.0
    # p=(1,0), q=(.5,.5): m=(.75,.25); JSD = .5*log2(1/.75) + .5*(.5log2(.5/.75)+.5log2(.5/.25))
    from math import log2

    expected = 0.5 * log2(1 / 0.75) + 0.5 * (0.5 * log2(0.5 / 0.75) + 0.5 * log2(2))
    assert jensen_shannon_divergence(["x", "x"], ["x", "y"]) == pytest.approx(expected)


def test_distribution_similarity_ignores_order():
    assert distribution_similarity(A, C) == 1.0
    assert distribution_similarity(A, B) < 1.0


def test_mean_pairwise_degenerate():
    assert mean_pairwise([A], distribution_similarity) is None
    assert mean_pairwise([A, C], distribution_similarity) == 1.0
