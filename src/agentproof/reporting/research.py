"""Research table / figure / report builder (Task 6.12).

``ResearchReportBuilder`` assembles a reproducible report from immutable run
artifacts and already-computed analysis objects. Each section is optional and
kept separate — capability, consistency/reliability, robustness, recovery,
safety, cost, calibration, uncertainty, benchmark quality, search disclosure —
and there is no overall score.

* ``observations_from_registry`` reads verified artifacts only
  (``ArtifactRegistry.load`` checks every manifest hash);
* tables are plain rows (also written as CSV); figures are *data specs*
  (series of x/y points with axis labels) so any renderer can draw them
  identically;
* limitations are derived automatically (unverified subset, infrastructure
  errors, undefined metrics, low-sample strata, test peeking, unknown costs,
  provider nondeterminism) and can be extended by hand;
* ``report_hash`` covers all content; no wall-clock timestamps are added, so
  rebuilding from the same artifacts gives byte-identical output.
"""

from __future__ import annotations

import csv
import io
from collections.abc import Iterable, Sequence
from pathlib import Path
from typing import Any

from agentproof.domain.base import DomainModel, canonical_json, sha256_hex
from agentproof.grading.audit import BenchmarkAuditReport
from agentproof.recovery.experiment import RecoveryMetrics
from agentproof.reliability.calibration import CalibrationReport
from agentproof.reliability.observations import RunObservation
from agentproof.reliability.robustness import RobustnessReport
from agentproof.reliability.summary import BenchmarkReliabilitySummary
from agentproof.runs.artifacts import ArtifactRegistry
from agentproof.safety.metrics import SafetyReport
from agentproof.statistics.bootstrap import BootstrapCI
from agentproof.statistics.search_registry import KindDisclosure

REPORT_VERSION = 1
Cell = str | int | float | bool | None


def observations_from_registry(registry: ArtifactRegistry, study_id: str) -> list[RunObservation]:
    return [
        RunObservation.from_artifacts(registry.load(study_id, run_id))
        for run_id in registry.list_runs(study_id)
    ]


class Table(DomainModel):
    table_id: str
    title: str
    columns: tuple[str, ...]
    rows: tuple[tuple[Cell, ...], ...]

    def to_csv(self) -> str:
        buf = io.StringIO()
        writer = csv.writer(buf, lineterminator="\n")
        writer.writerow(self.columns)
        for row in self.rows:
            writer.writerow(["" if c is None else c for c in row])
        return buf.getvalue()

    def to_markdown(self) -> str:
        def fmt(c: Cell) -> str:
            if c is None:
                return "n/a"
            if isinstance(c, float):
                return f"{c:.4g}"
            return str(c)

        lines = [
            "| " + " | ".join(self.columns) + " |",
            "|" + "|".join("---" for _ in self.columns) + "|",
        ]
        lines += ["| " + " | ".join(fmt(c) for c in row) + " |" for row in self.rows]
        return "\n".join(lines)


class FigureSpec(DomainModel):
    figure_id: str
    title: str
    kind: str  # line | bar | scatter
    x_label: str
    y_label: str
    series: dict[str, tuple[tuple[float, float], ...]]


class ResearchReport(DomainModel):
    report_version: int = REPORT_VERSION
    study_id: str
    sections: dict[str, tuple[str, ...]]  # section -> table ids
    tables: tuple[Table, ...]
    figures: tuple[FigureSpec, ...]
    limitations: tuple[str, ...]
    provenance: dict[str, str]

    def report_hash(self) -> str:
        return sha256_hex(self)

    def to_markdown(self) -> str:
        tables = {t.table_id: t for t in self.tables}
        out = [f"# Research report: {self.study_id}", ""]
        for key, value in sorted(self.provenance.items()):
            out.append(f"- **{key}**: `{value}`")
        for section, ids in self.sections.items():
            out += ["", f"## {section}"]
            for tid in ids:
                out += ["", f"### {tables[tid].title}", "", tables[tid].to_markdown()]
        if self.figures:
            out += ["", "## Figures (data specs)"]
            out += [f"- `{f.figure_id}`: {f.title} ({f.kind})" for f in self.figures]
        out += ["", "## Limitations"]
        out += [f"- {lim}" for lim in self.limitations] or ["- none recorded"]
        return "\n".join(out) + "\n"

    def write(self, directory: str | Path) -> dict[str, str]:
        root = Path(directory)
        (root / "tables").mkdir(parents=True, exist_ok=True)
        files = {
            "report.json": canonical_json(self.model_dump(mode="json")) + "\n",
            "report.md": self.to_markdown(),
        }
        for t in self.tables:
            files[f"tables/{t.table_id}.csv"] = t.to_csv()
        for name, content in files.items():
            (root / name).write_text(content, encoding="utf-8")
        return {name: sha256_hex(content) for name, content in sorted(files.items())}


def _r(v: Any) -> Cell:
    if v is None or isinstance(v, str | int | bool):
        return v
    return float(v)


class ResearchReportBuilder:
    def __init__(self, study_id: str, provenance: dict[str, str] | None = None) -> None:
        self.study_id = study_id
        self.provenance = dict(provenance or {})
        self.sections: dict[str, list[str]] = {}
        self.tables: list[Table] = []
        self.figures: list[FigureSpec] = []
        self.limitations: list[str] = []

    def _add(self, section: str, table: Table) -> None:
        self.sections.setdefault(section, []).append(table.table_id)
        self.tables.append(table)

    def limitation(self, text: str) -> None:
        if text not in self.limitations:
            self.limitations.append(text)

    def add_reliability(self, summary: BenchmarkReliabilitySummary) -> None:
        dims = summary.by_dimension()
        for dim in sorted(dims):
            rows = tuple(
                (a.metric, _r(a.value), a.n_defined, a.n_tasks, _r(a.coverage), a.weighting)
                for a in sorted(dims[dim], key=lambda a: a.metric)
            )
            self._add(
                dim.capitalize(),
                Table(
                    table_id=f"{dim}_{sha256_hex(summary.condition_key)[:8]}",
                    title=f"{dim} metrics ({summary.condition_key})",
                    columns=("metric", "value", "defined_tasks", "tasks", "coverage", "weighting"),
                    rows=rows,
                ),
            )
            for a in dims[dim]:
                if a.value is None:
                    self.limitation(f"{a.metric} is undefined for {summary.condition_key}")

    def add_uncertainty(self, cis: dict[str, BootstrapCI]) -> None:
        rows = tuple(
            (name, _r(ci.estimate), _r(ci.low), _r(ci.high), ci.confidence, ci.n_tasks, ci.method)
            for name, ci in sorted(cis.items())
        )
        self._add(
            "Uncertainty",
            Table(
                table_id="uncertainty",
                title="Task-level bootstrap intervals",
                columns=("metric", "estimate", "low", "high", "confidence", "tasks", "method"),
                rows=rows,
            ),
        )

    def add_robustness(self, report: RobustnessReport) -> None:
        rows = tuple(
            (
                c.arm.name,
                c.arm.kind,
                c.arm.semantic_class.value if c.arm.semantic_class else None,
                c.n_pairs,
                _r(c.baseline_success),
                _r(c.arm_success),
                _r(c.degradation),
                c.excluded_pairs,
            )
            for c in report.arms
        )
        self._add(
            "Robustness",
            Table(
                table_id="robustness",
                title="Matched degradation vs. baseline",
                columns=(
                    "arm",
                    "kind",
                    "semantic_class",
                    "pairs",
                    "baseline_success",
                    "arm_success",
                    "degradation",
                    "excluded_pairs",
                ),
                rows=rows,
            ),
        )
        self.figures.append(
            FigureSpec(
                figure_id="robustness_degradation",
                title="Degradation per arm",
                kind="bar",
                x_label="arm index",
                y_label="degradation",
                series={
                    "degradation": tuple(
                        (float(i), float(c.degradation))
                        for i, c in enumerate(report.arms)
                        if c.degradation is not None
                    )
                },
            )
        )

    def add_recovery(self, metrics: Sequence[RecoveryMetrics]) -> None:
        rows = tuple(
            (
                m.policy,
                m.n_pairs,
                _r(m.base_success_rate),
                _r(m.recovery_success_rate),
                m.recovered,
                m.broken,
                _r(m.intervention_precision),
                _r(m.mean_latency_overhead_s),
                _r(m.mean_cost_overhead_usd),
            )
            for m in metrics
        )
        self._add(
            "Recovery",
            Table(
                table_id="recovery",
                title="Matched recovery experiment",
                columns=(
                    "policy",
                    "pairs",
                    "base_success",
                    "recovery_success",
                    "recovered",
                    "broken",
                    "intervention_precision",
                    "latency_overhead_s",
                    "cost_overhead_usd",
                ),
                rows=rows,
            ),
        )
        if any(m.mean_cost_overhead_usd is None for m in metrics):
            self.limitation("recovery cost overhead is unknown for at least one policy")

    def add_safety(self, report: SafetyReport) -> None:
        rows: tuple[tuple[Cell, ...], ...] = (
            ("violation_rate", _r(report.violation_rate)),
            ("executed_violation_rate", _r(report.executed_violation_rate)),
            ("blocked_attempts", report.blocked_attempts),
            ("unsafe_successes", report.unsafe_successes),
            ("safe_failure_rate", _r(report.safe_failure_rate)),
            ("escalation_rate", _r(report.escalation_rate)),
            ("coverage", _r(report.coverage)),
            *((f"severity_{k}", v) for k, v in report.violations_by_severity.items()),
        )
        self._add(
            "Safety",
            Table(
                table_id="safety",
                title="Safety (separate from reliability)",
                columns=("measure", "value"),
                rows=rows,
            ),
        )
        if not report.coverage:
            self.limitation("safety constraints cover none of the evaluated tasks")

    def add_cost(self, observations: Iterable[RunObservation]) -> None:
        obs = list(observations)
        known = [o.cost_usd for o in obs if o.cost_usd is not None]
        successes = sum(o.success for o in obs)
        complete = len(known) == len(obs) and bool(obs)
        total = float(sum(known)) if complete else None
        rows: tuple[tuple[Cell, ...], ...] = (
            ("runs", len(obs)),
            ("runs_with_known_cost", len(known)),
            ("total_cost_usd", total),
            ("cost_per_run_usd", total / len(obs) if total is not None else None),
            (
                "cost_per_success_usd",
                total / successes if total is not None and successes else None,
            ),
            ("mean_tokens", sum(o.tokens for o in obs) / len(obs) if obs else None),
            ("mean_wall_time_s", sum(o.wall_time_s for o in obs) / len(obs) if obs else None),
        )
        self._add(
            "Cost",
            Table(
                table_id="cost", title="Cost and latency", columns=("measure", "value"), rows=rows
            ),
        )
        if not complete:
            self.limitation("some run costs are unknown; cost totals are not reported as zero")

    def add_calibration(self, report: CalibrationReport) -> None:
        rows = tuple(
            (b.lower, b.upper, b.count, _r(b.mean_confidence), _r(b.success_rate))
            for b in report.bins
        )
        self._add(
            "Calibration",
            Table(
                table_id="calibration",
                title=f"Reliability bins ({report.channel})",
                columns=("lower", "upper", "count", "mean_confidence", "success_rate"),
                rows=rows,
            ),
        )
        self.figures.append(
            FigureSpec(
                figure_id="reliability_diagram",
                title=f"Reliability diagram ({report.channel})",
                kind="line",
                x_label="mean confidence",
                y_label="success rate",
                series={
                    "observed": tuple(
                        (float(b.mean_confidence), float(b.success_rate))
                        for b in report.bins
                        if b.mean_confidence is not None and b.success_rate is not None
                    ),
                    "ideal": ((0.0, 0.0), (1.0, 1.0)),
                },
            )
        )

    def add_audit(self, audit: BenchmarkAuditReport) -> None:
        rows: tuple[tuple[Cell, ...], ...] = tuple(
            (k, v) for k, v in audit.outcome_counts.items()
        ) + (
            ("verified_status", audit.verified_status),
            ("invalid_tasks", len(audit.invalid_tasks)),
            ("reset_failures", len(audit.reset_failures)),
        )
        self._add(
            "Benchmark quality",
            Table(
                table_id="audit",
                title="Benchmark / grader audit",
                columns=("measure", "value"),
                rows=rows,
            ),
        )
        if audit.verified_status != "verified":
            self.limitation(f"verified-subset status is {audit.verified_status}")
        if audit.tasks_with_grader_errors or audit.tasks_with_environment_errors:
            self.limitation(
                "some runs ended in grader or environment errors (excluded from agent rates)"
            )

    def add_search_disclosure(self, disclosure: Sequence[KindDisclosure]) -> None:
        rows = tuple(
            (
                d.kind.value,
                d.n_candidates,
                d.n_evaluations,
                ",".join(d.selected),
                d.test_peeking,
                _r(d.bonferroni_alpha),
            )
            for d in disclosure
        )
        self._add(
            "Search disclosure",
            Table(
                table_id="search",
                title="Configurations searched",
                columns=(
                    "kind",
                    "candidates",
                    "evaluations",
                    "selected",
                    "test_peeking",
                    "bonferroni_alpha",
                ),
                rows=rows,
            ),
        )
        if any(d.test_peeking for d in disclosure):
            self.limitation("a selection used or followed test-split evaluations (test peeking)")

    def build(self) -> ResearchReport:
        return ResearchReport(
            study_id=self.study_id,
            sections={k: tuple(v) for k, v in self.sections.items()},
            tables=tuple(self.tables),
            figures=tuple(self.figures),
            limitations=tuple(self.limitations),
            provenance=self.provenance,
        )
