import pytest

from agentproof.reliability.sequence_similarity import (
    edit_similarity,
    lcs_length,
    lcs_similarity,
    levenshtein,
    task_trajectory_similarity,
)

A = ["plan", "tool:calc", "final"]
B = ["plan", "tool:calc", "tool:calc", "final"]
C = ["final", "tool:calc", "plan"]


def test_sequence_metrics_hand_computed():
    assert levenshtein(A, B) == 1
    assert levenshtein(A, C) == 2
    assert lcs_length(A, C) == 1
    assert edit_similarity(A, B) == pytest.approx(0.75)
    assert lcs_similarity(A, B) == pytest.approx(6 / 7)
    assert edit_similarity([], []) == 1.0 == lcs_similarity([], [])
    assert edit_similarity(A, C) < 1.0  # order matters here


def test_task_similarity_pairs_and_degenerate():
    res = task_trajectory_similarity("t", [A, A, B])
    expected = (1.0 + 0.75 + 0.75) / 3
    assert res.edit_similarity == pytest.approx(expected)
    single = task_trajectory_similarity("t", [A])
    assert single.edit_similarity is None and single.action_distribution_similarity is None
