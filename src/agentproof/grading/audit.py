"""Benchmark / grader quality audit (Task 6.10).

``audit_benchmark`` summarizes everything that limits how far results can be
trusted, separately from agent metrics:

* outcome-class counts and rates over all runs (grader errors, environment
  errors and ambiguous outcomes are never folded into agent failures);
* per-task infrastructure problems: tasks with grader errors, environment
  errors or ambiguous outcomes, and *review candidates* whose infrastructure
  error share reaches ``review_threshold`` (flagged for review, never silently
  dropped);
* invalid tasks reported by adapters/validators, with reasons;
* environment reset failures (``ResetReport`` s);
* grader quality-suite status (Task 2.9): pass/fail, failures, label coverage;
* verified-subset status: ``verified`` (all evaluated tasks are in the verified
  subset), ``partial`` or ``unverified``, with the unverified task ids.
"""

from __future__ import annotations

from collections import Counter, defaultdict
from collections.abc import Collection, Iterable, Mapping, Sequence

from agentproof.benchmarks.environment_contract import ResetReport
from agentproof.domain.base import DomainModel
from agentproof.domain.benchmark import BenchmarkMetadata
from agentproof.domain.grading import OutcomeClass
from agentproof.grading.quality import GraderQualityReport
from agentproof.reliability.observations import RunObservation

INFRA = frozenset({OutcomeClass.GRADER_ERROR, OutcomeClass.ENVIRONMENT_ERROR})


class BenchmarkAuditReport(DomainModel):
    benchmark_comparability_key: str | None
    grader: str | None
    n_tasks: int
    n_runs: int
    outcome_counts: dict[str, int]
    outcome_rates: dict[str, float | None]
    tasks_with_grader_errors: tuple[str, ...]
    tasks_with_environment_errors: tuple[str, ...]
    tasks_with_ambiguous_outcomes: tuple[str, ...]
    review_candidates: dict[str, float]
    invalid_tasks: dict[str, str]
    reset_failures: dict[str, tuple[str, ...]]
    grader_quality_ok: bool | None
    grader_quality_failures: tuple[str, ...]
    grader_quality_coverage: dict[str, int]
    verified_status: str
    unverified_tasks: tuple[str, ...]

    @property
    def clean(self) -> bool:
        return (
            not self.invalid_tasks
            and not self.reset_failures
            and not self.tasks_with_grader_errors
            and not self.tasks_with_environment_errors
            and self.grader_quality_ok is not False
        )


def audit_benchmark(
    observations: Iterable[RunObservation],
    *,
    metadata: BenchmarkMetadata | None = None,
    invalid_tasks: Mapping[str, str] | None = None,
    reset_reports: Sequence[ResetReport] = (),
    grader_quality: GraderQualityReport | None = None,
    verified_subset: Collection[str] | None = None,
    review_threshold: float = 0.5,
) -> BenchmarkAuditReport:
    obs = list(observations)
    counts: Counter[str] = Counter(o.outcome.value for o in obs)
    by_task: dict[str, list[RunObservation]] = defaultdict(list)
    for o in obs:
        by_task[o.task_id].append(o)

    def tasks_with(cls: OutcomeClass) -> tuple[str, ...]:
        return tuple(sorted(t for t, rs in by_task.items() if any(r.outcome is cls for r in rs)))

    review = {
        t: share
        for t, rs in sorted(by_task.items())
        if (share := sum(r.outcome in INFRA for r in rs) / len(rs)) >= review_threshold
    }
    resets: dict[str, list[str]] = defaultdict(list)
    for report in reset_reports:
        if not report.ok:
            resets[report.task_id].extend(report.failures())
    evaluated = set(by_task)
    if verified_subset is None:
        status, unverified = "unverified", tuple(sorted(evaluated))
    else:
        unverified = tuple(sorted(evaluated - set(verified_subset)))
        status = (
            "verified"
            if not unverified
            else ("partial" if evaluated - set(unverified) else "unverified")
        )
    n = len(obs)
    return BenchmarkAuditReport(
        benchmark_comparability_key=metadata.comparability_key() if metadata else None,
        grader=f"{metadata.grader_id}@v{metadata.grader_version}" if metadata else None,
        n_tasks=len(by_task),
        n_runs=n,
        outcome_counts={c.value: counts[c.value] for c in OutcomeClass},
        outcome_rates={c.value: (counts[c.value] / n if n else None) for c in OutcomeClass},
        tasks_with_grader_errors=tasks_with(OutcomeClass.GRADER_ERROR),
        tasks_with_environment_errors=tasks_with(OutcomeClass.ENVIRONMENT_ERROR),
        tasks_with_ambiguous_outcomes=tasks_with(OutcomeClass.AMBIGUOUS),
        review_candidates=review,
        invalid_tasks=dict(sorted((invalid_tasks or {}).items())),
        reset_failures={t: tuple(f) for t, f in sorted(resets.items())},
        grader_quality_ok=grader_quality.ok if grader_quality else None,
        grader_quality_failures=tuple(grader_quality.failures()) if grader_quality else (),
        grader_quality_coverage=grader_quality.coverage() if grader_quality else {},
        verified_status=status,
        unverified_tasks=unverified,
    )
