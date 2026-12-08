"""Provider-neutral release-gate report (Task 9.11).

:func:`build_release_report` turns a :class:`~agentproof.gates.policy.GateDecision`
(plus, when available, the :class:`~agentproof.gates.diff.PairedDiff`, an SLO report
and an MCP contract report) into a machine-readable record and a decision-oriented
Markdown summary (``docs/PR_REPORT_SPEC.md``): header, per-dimension table with
baseline / candidate / delta / rule / status, explicit blocking reasons, regressed
and critical tasks, and paths to detailed artifacts.

Exit-code policy (:func:`exit_code`) distinguishes outcomes:

* ``0`` — ``PASS`` or ``WARN``;
* ``2`` — ``BLOCK``: a configured blocking rule says the candidate regressed;
* ``3`` — evaluation/infrastructure could not establish safety (``NOT_EVALUABLE``,
  incompatible comparison, or an evaluation error) when
  ``fail_on_not_evaluable`` is set (default), otherwise ``0`` with a warning.

Hosting adapters (e.g. :mod:`agentproof.reporting.github`) only format this record;
they never re-decide the gate.
"""

from __future__ import annotations

import json
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any

from agentproof.domain.base import DomainModel
from agentproof.gates.diff import PairedDiff
from agentproof.gates.policy import GateDecision, GateStatus

EXIT_OK = 0
EXIT_BLOCK = 2
EXIT_EVALUATION_FAILURE = 3

_LABELS = {
    "task_coverage": "Task coverage",
    "success_rate_delta_pp": "Success",
    "all_k_delta_pp": "All-k",
    "robustness_delta_pp": "Robustness",
    "recovery_delta_pp": "Recovery",
    "new_critical_safety_violations": "Safety (new critical)",
    "infra_error_rate_delta_pp": "Grader/env errors",
    "cost_per_success_relative_change": "Cost/success",
    "p95_latency_relative_change": "p95 latency",
    "critical_task_regressions": "Critical tasks",
}
_DIFF_METRIC = {
    "success_rate_delta_pp": "success_rate",
    "all_k_delta_pp": "all_k",
    "robustness_delta_pp": "robustness",
    "recovery_delta_pp": "recovery",
    "infra_error_rate_delta_pp": "infra_error_rate",
    "new_critical_safety_violations": "new_critical_safety_violations",
    "cost_per_success_relative_change": "cost_per_success",
    "p95_latency_relative_change": "p95_latency",
}


class ReleaseReport(DomainModel):
    schema_version: int = 1
    status: GateStatus
    candidate: str
    baseline: str
    suite: str
    gate_id: str
    gate_version: int
    policy_hash: str
    compatible: bool
    evaluation_error: str | None = None
    rows: tuple[dict[str, Any], ...]
    blocking_reasons: tuple[str, ...]
    warnings: tuple[str, ...]
    not_evaluable: tuple[str, ...]
    regressed_tasks: tuple[str, ...] = ()
    critical_tasks: tuple[str, ...] = ()
    coverage: dict[str, Any] | None = None
    slo: dict[str, Any] | None = None
    mcp: dict[str, Any] | None = None
    artifacts: dict[str, str] = {}

    @property
    def is_regression(self) -> bool:
        return self.status is GateStatus.BLOCK

    @property
    def is_evaluation_failure(self) -> bool:
        return self.evaluation_error is not None or self.status is GateStatus.NOT_EVALUABLE


def _fmt(value: float | None, unit: str) -> str:
    if value is None:
        return "n/a"
    if unit == "relative":
        return f"{value:+.1%}"
    if unit == "pp":
        return f"{value:+.1f} pp"
    return f"{value:g}"


def build_release_report(
    decision: GateDecision,
    *,
    candidate: str,
    baseline: str,
    suite: str,
    diff: PairedDiff | None = None,
    critical_task_ids: Sequence[str] = (),
    slo: Mapping[str, Any] | None = None,
    mcp: Mapping[str, Any] | None = None,
    artifacts: Mapping[str, str] | None = None,
) -> ReleaseReport:
    rows = []
    for r in decision.results:
        metric = diff.metrics.get(_DIFF_METRIC.get(r.metric, "")) if diff else None
        unit = (
            "relative"
            if r.metric.endswith("relative_change")
            else "pp"
            if r.metric.endswith("_pp")
            else "count"
        )
        rows.append(
            {
                "dimension": _LABELS.get(r.metric, r.metric),
                "metric": r.metric,
                "baseline": None if metric is None else metric.baseline,
                "candidate": None if metric is None else metric.candidate,
                "delta": r.value,
                "delta_display": _fmt(r.value, unit),
                "ci": None if r.ci_low is None else [r.ci_low, r.ci_high],
                "rule": f"{r.severity}: {r.threshold}",
                "status": r.status.value,
                "reason": r.reason,
            }
        )
    return ReleaseReport(
        status=decision.status,
        candidate=candidate,
        baseline=baseline,
        suite=suite,
        gate_id=decision.gate_id,
        gate_version=decision.gate_version,
        policy_hash=decision.policy_hash,
        compatible=decision.compatible,
        rows=tuple(rows),
        blocking_reasons=decision.blocking_reasons,
        warnings=decision.warnings,
        not_evaluable=decision.not_evaluable,
        regressed_tasks=diff.regressed_tasks if diff else (),
        critical_tasks=tuple(critical_task_ids),
        coverage=None
        if diff is None
        else {
            "fraction": diff.coverage.fraction,
            "matched": len(diff.coverage.matched_tasks),
            "baseline_only": list(diff.coverage.baseline_only),
            "candidate_only": list(diff.coverage.candidate_only),
        },
        slo=dict(slo) if slo else None,
        mcp=dict(mcp) if mcp else None,
        artifacts=dict(artifacts or {}),
    )


def evaluation_failure_report(
    error: str,
    *,
    candidate: str,
    baseline: str,
    suite: str,
    gate_id: str = "unknown",
    gate_version: int = 0,
) -> ReleaseReport:
    """The evaluation itself failed (infra/config) — not a candidate regression."""
    return ReleaseReport(
        status=GateStatus.NOT_EVALUABLE,
        candidate=candidate,
        baseline=baseline,
        suite=suite,
        gate_id=gate_id,
        gate_version=gate_version,
        policy_hash="",
        compatible=False,
        evaluation_error=error,
        rows=(),
        blocking_reasons=(),
        warnings=(),
        not_evaluable=(f"evaluation failed: {error}",),
    )


def exit_code(report: ReleaseReport, *, fail_on_not_evaluable: bool = True) -> int:
    if report.status is GateStatus.BLOCK:
        return EXIT_BLOCK
    if report.is_evaluation_failure:
        return EXIT_EVALUATION_FAILURE if fail_on_not_evaluable else EXIT_OK
    return EXIT_OK


def to_markdown(report: ReleaseReport) -> str:
    lines = [
        f"## AgentProof Gate: {report.status.value}",
        "",
        "```text",
        f"Candidate: {report.candidate}",
        f"Baseline:  {report.baseline}",
        f"Suite:     {report.suite}",
        f"Policy:    {report.gate_id} v{report.gate_version} ({report.policy_hash[:12]})",
        "```",
        "",
    ]
    if report.evaluation_error:
        lines += [
            f"**Evaluation failure (not a candidate regression):** {report.evaluation_error}",
            "",
        ]
    elif report.status is GateStatus.NOT_EVALUABLE:
        lines += [
            "**Not evaluable:** the evaluation could not establish that the candidate "
            "is safe to release. This is an evaluation gap, not a measured regression.",
            "",
        ]
    if report.rows:
        lines += [
            "| Dimension | Baseline | Candidate | Delta | Rule | Status |",
            "|---|---:|---:|---:|---|---|",
        ]
        for row in report.rows:
            b = "n/a" if row["baseline"] is None else f"{row['baseline']:.4g}"
            c = "n/a" if row["candidate"] is None else f"{row['candidate']:.4g}"
            lines.append(
                f"| {row['dimension']} | {b} | {c} | {row['delta_display']} | "
                f"{row['rule']} | {row['status']} |"
            )
        lines.append("")
    for title, items, prefix in (
        ("Blocking reasons", report.blocking_reasons, "BLOCK"),
        ("Not evaluable", report.not_evaluable, "NOT_EVALUABLE"),
        ("Warnings", report.warnings, "WARN"),
    ):
        if items:
            lines += [f"### {title}", ""] + [f"- {prefix}: {item}" for item in items] + [""]
    if report.regressed_tasks:
        crit = set(report.critical_tasks)
        lines += (
            ["### Regressed tasks", ""]
            + [f"- `{t}`" + (" (critical)" if t in crit else "") for t in report.regressed_tasks]
            + [""]
        )
    if report.coverage:
        cov = report.coverage
        lines += [
            f"Coverage: {cov['matched']} matched tasks ({cov['fraction']:.0%}); "
            f"baseline-only {len(cov['baseline_only'])}, candidate-only "
            f"{len(cov['candidate_only'])}.",
            "",
        ]
    if report.slo:
        lines += [
            f"SLO report: {report.slo.get('status')} (policy {report.slo.get('policy_id')}).",
            "",
        ]
    if report.mcp:
        lines += [
            f"MCP contracts: {report.mcp.get('mcp_contract_blocking_failures', 0):g} "
            "blocking failure(s).",
            "",
        ]
    if report.artifacts:
        lines += (
            ["### Artifacts", ""]
            + [f"- {k}: `{v}`" for k, v in sorted(report.artifacts.items())]
            + [""]
        )
    lines.append("_No single aggregate score: each dimension is gated separately._")
    return "\n".join(lines) + "\n"


def write_release_report(report: ReleaseReport, out_dir: Path) -> tuple[Path, Path]:
    out_dir.mkdir(parents=True, exist_ok=True)
    js = out_dir / "release_gate.json"
    md = out_dir / "release_gate.md"
    js.write_text(json.dumps(report.model_dump(mode="json"), indent=2, sort_keys=True) + "\n")
    md.write_text(to_markdown(report), encoding="utf-8")
    return js, md
