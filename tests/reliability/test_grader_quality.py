import json
from pathlib import Path

from agentproof.benchmarks import RunSubmission, SyntheticBenchmarkAdapter
from agentproof.domain import GraderOutcome, HiddenGraderState, OutcomeClass, TaskRef
from agentproof.grading import (
    Grader,
    StructuredGrader,
    load_quality_cases,
    run_grader_quality_suite,
)
from agentproof.grading.quality import find_leaks

ROOT = Path(__file__).resolve().parents[2]
CASES = load_quality_cases(ROOT / "examples/grader_quality_fixtures.json")


def test_fixture_suite_passes_with_full_coverage():
    report = run_grader_quality_suite(CASES, reruns=5)
    assert report.ok, report.failures()
    coverage = report.coverage()
    assert coverage["agent_success"] >= 3 and coverage["agent_failure"] >= 3
    assert coverage["ambiguous"] >= 1 and coverage["grader_error"] >= 1


def test_suite_is_deterministic_across_invocations():
    assert run_grader_quality_suite(CASES) == run_grader_quality_suite(CASES)


def test_legacy_positive_negative_fixture():
    data = json.loads((ROOT / "examples/grader_fixture.json").read_text())
    ref = TaskRef(benchmark_id="b", benchmark_version=1, task_id=data["task_id"], task_version=1)
    hidden = HiddenGraderState(ref=ref, expected=data["expected"])
    g = StructuredGrader("exact")
    pos = g.grade(task_id="t1", run_id="r", hidden=hidden, output=data["positive_output"])
    neg = g.grade(task_id="t1", run_id="r", hidden=hidden, output=data["negative_output"])
    assert pos.outcome is OutcomeClass.AGENT_SUCCESS
    assert neg.outcome is OutcomeClass.AGENT_FAILURE


def test_suite_catches_a_wrong_label():
    bad = [CASES[0].model_copy(update={"expected_outcome": OutcomeClass.AGENT_FAILURE})]
    assert not run_grader_quality_suite(bad).ok


class _LeakyGrader(Grader):
    grader_id, grader_version = "leaky", 1

    def _grade(self, *, task_id, run_id, hidden, output):
        return self.outcome(
            OutcomeClass.AGENT_FAILURE,
            task_id=task_id,
            run_id=run_id,
            reason=f"expected {hidden.expected}",
        )


class _FlakyGrader(Grader):
    grader_id, grader_version = "flaky", 1

    def __init__(self):
        self.n = 0

    def _grade(self, *, task_id, run_id, hidden, output):
        self.n += 1
        cls = OutcomeClass.AGENT_SUCCESS if self.n % 2 else OutcomeClass.AGENT_FAILURE
        return self.outcome(cls, task_id=task_id, run_id=run_id, reason="coin flip")


def test_suite_detects_gold_leakage():
    case = next(c for c in CASES if c.case_id == "neg_structured_wrong_city")
    report = run_grader_quality_suite([case], grader_factory=lambda mode: _LeakyGrader())
    assert report.results[0].leaks == ("Lausanne",)
    assert not report.ok


def test_suite_detects_nondeterminism():
    case = next(c for c in CASES if c.case_id == "pos_exact_value")
    report = run_grader_quality_suite([case], grader_factory=lambda mode: _FlakyGrader())
    assert not report.results[0].deterministic


def test_value_the_agent_produced_is_not_a_leak():
    ref = TaskRef(benchmark_id="b", benchmark_version=1, task_id="t", task_version=1)
    hidden = HiddenGraderState(ref=ref, expected={"city": "Lausanne", "zip": "1003"})
    outcome = GraderOutcome.build(
        OutcomeClass.AGENT_FAILURE,
        task_id="t",
        run_id="r",
        grader_id="g",
        grader_version=1,
        reason="city Lausanne ok, zip wrong",
    )
    assert find_leaks(outcome, hidden, {"city": "Lausanne", "zip": "9999"}) == []


def test_adapter_grading_never_leaks_gold():
    adapter = SyntheticBenchmarkAdapter(root=ROOT)
    for ref in adapter.list_tasks():
        out = adapter.grade(RunSubmission(run_id="r", task=ref, final_output={"value": -1}))
        hidden = adapter._hidden_state(ref)
        assert find_leaks(out, hidden, {"value": -1}) == []
