import pytest

from agentproof.statistics.search_registry import SearchKind, SearchRegistry, Split, holm_adjust


def test_disclosure_counts_breadth_and_alpha():
    reg = SearchRegistry("s1")
    for name, val in [("prompt_a", 0.6), ("prompt_b", 0.7), ("prompt_c", 0.65)]:
        reg.register(
            SearchKind.PROMPT,
            name,
            {"text": name},
            split=Split.VALIDATION,
            metric="success",
            value=val,
        )
    reg.register(
        SearchKind.THRESHOLD, "t_0.8", {"t": 0.8}, split=Split.VALIDATION, metric="risk", value=0.1
    )
    sel = reg.select(SearchKind.PROMPT, "prompt_b", selected_on=Split.VALIDATION)
    assert sel.test_peeking is False
    d = {x.kind: x for x in reg.disclosure()}
    assert d[SearchKind.PROMPT].n_candidates == 3
    assert d[SearchKind.PROMPT].bonferroni_alpha == pytest.approx(0.05 / 3)
    assert d[SearchKind.PROMPT].selected == ("prompt_b",)
    assert d[SearchKind.THRESHOLD].selected == ()


def test_test_peeking_is_flagged():
    reg = SearchRegistry("s2")
    reg.register(SearchKind.AGENT, "a", {}, split=Split.VALIDATION, metric="m", value=1)
    reg.register(SearchKind.AGENT, "b", {}, split=Split.TEST, metric="m", value=1)
    assert reg.select(SearchKind.AGENT, "a", selected_on=Split.VALIDATION).test_peeking
    assert reg.disclosure()[0].test_peeking
    with pytest.raises(ValueError, match="never registered"):
        reg.select(SearchKind.AGENT, "zzz", selected_on=Split.VALIDATION)


def test_hash_is_order_sensitive_and_deterministic():
    def build(order):
        reg = SearchRegistry("s3")
        for n in order:
            reg.register(
                SearchKind.MODEL, n, {"n": n}, split=Split.VALIDATION, metric="m", value=0.5
            )
        return reg.registry_hash()

    assert build(["x", "y"]) == build(["x", "y"]) != build(["y", "x"])


def test_holm():
    assert holm_adjust([0.01, 0.04, 0.03]) == pytest.approx([0.03, 0.06, 0.06])
    assert holm_adjust([]) == []
    with pytest.raises(ValueError):
        holm_adjust([1.2])
