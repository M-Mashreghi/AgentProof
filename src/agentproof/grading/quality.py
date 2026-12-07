"""Grader quality checks over labelled positive/negative/ambiguous fixtures.

``run_grader_quality_suite`` grades every fixture case several times and
reports, per case:

* ``label_ok`` — the outcome class equals the fixture's label;
* ``deterministic`` — every rerun produced an identical outcome;
* ``leaks`` — expected (gold) values that appear in the outcome's agent-visible
  text (reason / mismatched field names) without being in the agent's own
  output. Graders must explain failures without revealing the answer.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any, Literal

from pydantic import Field

from agentproof.domain.base import DomainModel, Identifier
from agentproof.domain.benchmark import HiddenGraderState, TaskRef
from agentproof.domain.grading import GraderOutcome, OutcomeClass
from agentproof.grading.base import Grader
from agentproof.grading.structured import StructuredGrader

FIXTURE_REF = TaskRef(
    benchmark_id="grader_quality", benchmark_version=1, task_id="case", task_version=1
)


class GraderQualityCase(DomainModel):
    case_id: Identifier
    mode: Literal["exact", "structured", "exact_or_structured"] = "structured"
    expected: dict[str, Any]
    output: Any = None
    grader_config: dict[str, Any] = {}
    expected_outcome: OutcomeClass


class CaseResult(DomainModel):
    case_id: Identifier
    outcome: OutcomeClass
    expected_outcome: OutcomeClass
    deterministic: bool
    leaks: tuple[str, ...] = ()

    @property
    def label_ok(self) -> bool:
        return self.outcome is self.expected_outcome

    @property
    def passed(self) -> bool:
        return self.label_ok and self.deterministic and not self.leaks


class GraderQualityReport(DomainModel):
    grader_fingerprints: dict[str, str]
    reruns: int = Field(ge=2)
    results: tuple[CaseResult, ...]

    @property
    def ok(self) -> bool:
        return all(r.passed for r in self.results)

    def coverage(self) -> dict[str, int]:
        counts = {o.value: 0 for o in OutcomeClass}
        for r in self.results:
            counts[r.expected_outcome.value] += 1
        return counts

    def failures(self) -> list[str]:
        return [
            f"{r.case_id}: got {r.outcome.value}, want {r.expected_outcome.value}, "
            f"deterministic={r.deterministic}, leaks={list(r.leaks)}"
            for r in self.results
            if not r.passed
        ]


def load_quality_cases(path: str | Path) -> list[GraderQualityCase]:
    data = json.loads(Path(path).read_text(encoding="utf-8"))
    return [GraderQualityCase.model_validate(c) for c in data["cases"]]


def _scalars(value: Any) -> list[str]:
    if isinstance(value, dict):
        return [s for v in value.values() for s in _scalars(v)]
    if isinstance(value, list):
        return [s for v in value for s in _scalars(v)]
    if value is None or isinstance(value, bool):
        return []
    return [str(value)]


def find_leaks(outcome: GraderOutcome, hidden: HiddenGraderState, output: Any) -> list[str]:
    """Gold values visible in the outcome text that the agent did not produce itself."""
    visible = " ".join([outcome.reason, *outcome.mismatched_fields])
    gold = set(_scalars(hidden.expected)) | {
        s for alt in hidden.grader_config.get("accept_any_of", []) for s in _scalars(alt)
    }
    own = set(_scalars(output))
    return sorted(v for v in gold - own if len(v) >= 2 and v in visible)


def run_grader_quality_suite(
    cases: list[GraderQualityCase],
    *,
    reruns: int = 3,
    grader_factory: Any = None,
) -> GraderQualityReport:
    factory = grader_factory or (lambda mode: StructuredGrader(mode))
    graders: dict[str, Grader] = {}
    results = []
    for case in cases:
        grader = graders.setdefault(case.mode, factory(case.mode))
        hidden = HiddenGraderState(
            ref=FIXTURE_REF, expected=case.expected, grader_config=case.grader_config
        )
        outcomes = [
            grader.grade(task_id=case.case_id, run_id="quality", hidden=hidden, output=case.output)
            for _ in range(reruns)
        ]
        first = outcomes[0]
        results.append(
            CaseResult(
                case_id=case.case_id,
                outcome=first.outcome,
                expected_outcome=case.expected_outcome,
                deterministic=all(o == first for o in outcomes),
                leaks=tuple(find_leaks(first, hidden, case.output)),
            )
        )
    return GraderQualityReport(
        grader_fingerprints={mode: g.fingerprint() for mode, g in sorted(graders.items())},
        reruns=reruns,
        results=tuple(results),
    )
