import json
import sys
from pathlib import Path

import pytest
from typer.testing import CliRunner

from agentproof.cli import app
from agentproof.evaluation.study import BASELINE, StudyCondition
from agentproof.gates.diff import paired_diff
from agentproof.gates.policy import GatePolicy, GateStatus, evaluate_gate
from agentproof.gates.runner import run_gate
from agentproof.pipeline import parse_fault
from agentproof.reporting.github import annotation_lines, outputs, publish_to_actions
from agentproof.reporting.release_report import (
    EXIT_BLOCK,
    EXIT_EVALUATION_FAILURE,
    EXIT_OK,
    build_release_report,
    evaluation_failure_report,
    exit_code,
    to_markdown,
)

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "tests/gates"))
from gate_fixtures import F, S, side  # noqa: E402

from tests.conftest import run_synthetic_study  # noqa: E402

POLICY = ROOT / "configs/gates/pr_gate.yaml"
AGG = ROOT / "examples/baseline_candidate_fixture.json"
FAULT = StudyCondition(name="fault_0", faults=(parse_fault("timeout", seed=0),))


def test_aggregate_fixture_blocks_with_markdown_table():
    report = run_gate(POLICY, candidate="pr-1", baseline="main", suite="fixture", aggregates=AGG)
    assert report.status is GateStatus.BLOCK and exit_code(report) == EXIT_BLOCK
    md = to_markdown(report)
    assert md.startswith("## AgentProof Gate: BLOCK")
    assert "| Robustness |" in md and "BLOCK: robustness_delta_pp" in md
    assert "No single aggregate score" in md


def test_paired_report_lists_regressed_and_critical_tasks():
    base = side("b", {("t1", "clean"): [S, S], ("t2", "clean"): [S, S]})
    cand = side("c", {("t1", "clean"): [S, F], ("t2", "clean"): [S, S]})
    policy = GatePolicy.load(POLICY)
    diff = paired_diff(base, cand)
    report = build_release_report(
        evaluate_gate(policy, diff, critical_task_ids=["t1"]),
        candidate="c",
        baseline="b",
        suite="s",
        diff=diff,
        critical_task_ids=["t1"],
        artifacts={"run": "data/x"},
    )
    md = to_markdown(report)
    assert "`t1` (critical)" in md and "- run: `data/x`" in md
    row = next(r for r in report.rows if r["metric"] == "success_rate_delta_pp")
    assert row["baseline"] == 100.0 and row["candidate"] == 75.0
    assert report.coverage["fraction"] == 1.0


def test_exit_codes_distinguish_regression_from_evaluation_failure():
    failure = evaluation_failure_report(
        "artifact root missing", candidate="c", baseline="b", suite="s"
    )
    assert exit_code(failure) == EXIT_EVALUATION_FAILURE
    assert exit_code(failure, fail_on_not_evaluable=False) == EXIT_OK
    assert "not a candidate regression" in to_markdown(failure)
    assert not failure.is_regression


def test_missing_artifacts_are_evaluation_failures(tmp_path):
    report = run_gate(
        POLICY,
        candidate="c",
        baseline="b",
        suite="s",
        baseline_artifacts=tmp_path / "nope",
        candidate_artifacts=tmp_path / "nope",
    )
    assert report.evaluation_error and exit_code(report) == EXIT_EVALUATION_FAILURE
    bad = run_gate(
        tmp_path / "missing.yaml", candidate="c", baseline="b", suite="s", aggregates=AGG
    )
    assert "cannot load policy" in bad.evaluation_error


def test_github_adapter_formats_without_deciding(tmp_path):
    report = run_gate(POLICY, candidate="c", baseline="b", suite="s", aggregates=AGG)
    env = {
        "GITHUB_STEP_SUMMARY": str(tmp_path / "summary.md"),
        "GITHUB_OUTPUT": str(tmp_path / "out.txt"),
    }
    lines = publish_to_actions(report, env)
    assert any(line.startswith("::error title=AgentProof gate BLOCK::") for line in lines)
    assert "status=BLOCK" in (tmp_path / "out.txt").read_text()
    assert "exit_code=2" in (tmp_path / "out.txt").read_text()
    assert (tmp_path / "summary.md").read_text() == to_markdown(report)
    assert outputs(report)["evaluation_failure"] == "false"
    assert annotation_lines(report) == lines


def test_cli_gate_aggregates_exit_2(tmp_path):
    result = CliRunner().invoke(
        app,
        ["gate", "--aggregates", str(AGG), "--policy", str(POLICY), "--report-dir", str(tmp_path)],
    )
    assert result.exit_code == 2, result.output
    data = json.loads((tmp_path / "release_gate.json").read_text())
    assert data["status"] == "BLOCK" and data["blocking_reasons"]
    assert (tmp_path / "release_gate.md").exists()


@pytest.fixture(scope="module")
def artifact_roots(tmp_path_factory):
    roots = {}
    for name in ("baseline", "candidate"):
        root = tmp_path_factory.mktemp(name)
        run_synthetic_study(root, k=2, conditions=(BASELINE, FAULT), study_id="gate")
        roots[name] = root
    return roots


def test_cli_gate_on_real_artifacts(artifact_roots, tmp_path):
    safety = tmp_path / "safety.json"
    safety.write_text("{}")
    args = [
        "gate",
        "--policy",
        str(POLICY),
        "--report-dir",
        str(tmp_path / "r"),
        "--baseline-artifacts",
        str(artifact_roots["baseline"]),
        "--candidate-artifacts",
        str(artifact_roots["candidate"]),
    ]
    ok = CliRunner().invoke(
        app, args + ["--baseline-safety", str(safety), "--candidate-safety", str(safety)]
    )
    assert ok.exit_code == 0, ok.output
    assert json.loads((tmp_path / "r/release_gate.json").read_text())["status"] in ("PASS", "WARN")
    # without safety evidence the policy's on_missing=block rule blocks the release
    missing = CliRunner().invoke(app, args)
    assert missing.exit_code == 2
