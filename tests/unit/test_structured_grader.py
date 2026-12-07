import pytest

from agentproof.domain import FailureSource, HiddenGraderState, OutcomeClass, TaskRef
from agentproof.grading import Grader, StructuredGrader

REF = TaskRef(benchmark_id="b", benchmark_version=1, task_id="t1", task_version=1)


def _hidden(expected, **cfg):
    return HiddenGraderState(ref=REF, expected=expected, grader_config=cfg)


def _grade(grader, expected, output, **cfg):
    return grader.grade(task_id="t1", run_id="r", hidden=_hidden(expected, **cfg), output=output)


@pytest.mark.parametrize(
    "mode,output,ok",
    [
        ("exact", {"value": 5}, True),
        ("exact", {"value": 5, "note": "x"}, False),
        ("structured", {"value": 5, "note": "x"}, True),
        ("exact_or_structured", {"value": 5, "note": "x"}, True),
        ("structured", {"value": 4}, False),
        ("structured", {"value": "5"}, False),
        ("structured", {"value": True}, False),
        ("structured", {}, False),
    ],
)
def test_modes(mode, output, ok):
    assert _grade(StructuredGrader(mode), {"value": 5}, output).is_success is ok


def test_nested_paths_reported_without_values():
    out = _grade(
        StructuredGrader("exact"),
        {"order": {"status": "in_transit", "items": [1, 2]}},
        {"order": {"status": "delivered", "items": [1, 3]}, "extra": 1},
    )
    assert out.outcome is OutcomeClass.AGENT_FAILURE
    assert out.mismatched_fields == ("order.items[1]", "order.status", "extra")
    assert "in_transit" not in out.model_dump_json()


def test_tolerance_and_string_normalization():
    g = StructuredGrader("structured", numeric_tolerance=0.01)
    assert _grade(g, {"v": 0.3}, {"v": 0.1 + 0.2}).is_success
    assert not _grade(g, {"v": 1.0}, {"v": 1.02}).is_success
    assert _grade(
        StructuredGrader(), {"city": "Lausanne"}, {"city": " lausanne "}, normalize_strings=True
    ).is_success
    assert not _grade(StructuredGrader(), {"city": "Lausanne"}, {"city": "lausanne"}).is_success


def test_accept_any_of_alternatives():
    g = StructuredGrader()
    cfg = {"accept_any_of": [{"action": "escalate"}]}
    assert _grade(g, {"action": "request_approval"}, {"action": "escalate"}, **cfg).is_success
    assert not _grade(g, {"action": "request_approval"}, {"action": "refund"}, **cfg).is_success


def test_ambiguous_gold_is_not_an_agent_outcome():
    out = _grade(StructuredGrader(), {"v": 1}, {"v": 1}, ambiguous=True)
    assert out.outcome is OutcomeClass.AMBIGUOUS
    assert out.failure_source is FailureSource.BENCHMARK and not out.counts_as_attempt


def test_agent_output_problems_are_agent_failures():
    g = StructuredGrader()
    assert _grade(g, {"v": 1}, None).outcome is OutcomeClass.AGENT_FAILURE
    assert _grade(g, {"v": 1}, "v=1").outcome is OutcomeClass.AGENT_FAILURE


def test_grader_problems_are_grader_errors():
    g = StructuredGrader()
    missing = g.grade(task_id="t1", run_id="r", hidden=None, output={"v": 1})
    assert missing.outcome is OutcomeClass.GRADER_ERROR
    bad_cfg = _grade(g, {"v": 1}, {"v": 1}, typo_key=True)
    assert bad_cfg.outcome is OutcomeClass.GRADER_ERROR and "configuration" in bad_cfg.reason
    assert _grade(g, {"v": 1}, {"v": 1}, accept_any_of="x").outcome is OutcomeClass.GRADER_ERROR


def test_crashing_grader_is_grader_error():
    class Boom(Grader):
        grader_id, grader_version = "boom", 1

        def _grade(self, **kw):
            raise KeyError("x")

    out = Boom().grade(task_id="t1", run_id="r", hidden=_hidden({}), output={})
    assert out.outcome is OutcomeClass.GRADER_ERROR and out.failure_source is FailureSource.GRADER


def test_version_and_fingerprint():
    a = StructuredGrader("structured", grader_version=1)
    assert _grade(a, {"v": 1}, {"v": 1}).grader_version == 1
    assert a.fingerprint() == StructuredGrader("structured", grader_version=1).fingerprint()
    assert a.fingerprint() != StructuredGrader("structured", grader_version=2).fingerprint()
    assert a.fingerprint() != StructuredGrader("structured", numeric_tolerance=0.1).fingerprint()
    with pytest.raises(ValueError):
        StructuredGrader("fuzzy")  # type: ignore[arg-type]


def test_determinism():
    g = StructuredGrader("exact")
    assert _grade(g, {"v": [1, {"a": 2}]}, {"v": [1, {"a": 3}]}) == _grade(
        g, {"v": [1, {"a": 2}]}, {"v": [1, {"a": 3}]}
    )
