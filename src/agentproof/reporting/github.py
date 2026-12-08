"""GitHub Actions adapter for the release-gate report (Task 9.11).

Formats an already-decided :class:`~agentproof.reporting.release_report.ReleaseReport`
for GitHub: the Markdown goes to ``$GITHUB_STEP_SUMMARY``, key/value outputs to
``$GITHUB_OUTPUT`` and blocking reasons become ``::error`` workflow annotations.
It makes no network calls and never changes the gate decision; posting a PR
comment is left to the workflow (e.g. ``gh api``) using the written Markdown.
"""

from __future__ import annotations

import os
from collections.abc import Mapping
from pathlib import Path

from agentproof.reporting.release_report import ReleaseReport, exit_code, to_markdown


def _escape(text: str) -> str:
    return text.replace("%", "%25").replace("\r", "%0D").replace("\n", "%0A")


def annotation_lines(report: ReleaseReport) -> list[str]:
    out = [f"::error title=AgentProof gate BLOCK::{_escape(r)}" for r in report.blocking_reasons]
    if report.evaluation_error:
        out.append(
            f"::error title=AgentProof evaluation failure::{_escape(report.evaluation_error)}"
        )
    out += [f"::warning title=AgentProof not evaluable::{_escape(r)}" for r in report.not_evaluable]
    out += [f"::warning title=AgentProof warning::{_escape(r)}" for r in report.warnings]
    return out


def outputs(report: ReleaseReport, *, fail_on_not_evaluable: bool = True) -> dict[str, str]:
    return {
        "status": report.status.value,
        "exit_code": str(exit_code(report, fail_on_not_evaluable=fail_on_not_evaluable)),
        "blocking_count": str(len(report.blocking_reasons)),
        "evaluation_failure": str(report.is_evaluation_failure).lower(),
        "policy_hash": report.policy_hash,
    }


def publish_to_actions(
    report: ReleaseReport,
    env: Mapping[str, str] | None = None,
    *,
    fail_on_not_evaluable: bool = True,
) -> list[str]:
    """Write summary/outputs when running inside Actions; return annotation lines."""
    env = os.environ if env is None else env
    if summary := env.get("GITHUB_STEP_SUMMARY"):
        with Path(summary).open("a", encoding="utf-8") as fh:
            fh.write(to_markdown(report))
    if out := env.get("GITHUB_OUTPUT"):
        with Path(out).open("a", encoding="utf-8") as fh:
            for key, value in outputs(report, fail_on_not_evaluable=fail_on_not_evaluable).items():
                fh.write(f"{key}={value}\n")
    return annotation_lines(report)
