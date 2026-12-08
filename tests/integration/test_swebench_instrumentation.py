from decimal import Decimal
from pathlib import Path

import pytest

from agentproof.agents.base import AgentAdapter, AgentResult
from agentproof.benchmarks.swebench import FixtureHarness, HarnessResult, SweBenchAdapter
from agentproof.benchmarks.swebench_instrumentation import (
    instrument_swebench_run,
    patch_stats,
    summarize_swebench,
)
from agentproof.config.loader import load_config
from agentproof.domain import find_gold_keys
from agentproof.domain.agent_unit import AgentEvaluationUnit
from agentproof.domain.grading import OutcomeClass
from agentproof.domain.trajectory import TokenUsage
from agentproof.runs import ArtifactRegistry, RunRequest, SingleRunOrchestrator
from agentproof.trajectories import ManualClock

ROOT = Path(__file__).resolve().parents[2]
CONFIG = load_config("configs/benchmarks/swebench_fixture.yaml", root=ROOT).config
pytestmark = pytest.mark.integration


class PatchAgent(AgentAdapter):
    """Scripted coding agent: rewrites one string in the first file and submits the diff."""

    def __init__(self, old, new, submit=True):
        self.old, self.new, self.submit = old, new, submit

    def evaluation_unit(self):
        return AgentEvaluationUnit.model_validate(
            {
                "agent_id": "patcher",
                "agent_version": 1,
                "model": {"provider": "mock", "model_id": "coder"},
                "scaffold": {"name": "mini_swe", "version": 2},
            }
        )

    def run(self, context, tools, recorder):
        recorder.model_call("m1", TokenUsage(input_tokens=100, output_tokens=20))
        path = tools("list_files", {}).output["files"][0]
        content = tools("read_file", {"path": path}).output["content"]
        tools("write_file", {"path": path, "content": content.replace(self.old, self.new)})
        recorder.model_call("m2", TokenUsage(input_tokens=150, output_tokens=40))
        patch = tools("diff", {}).output["patch"]
        return AgentResult(final_output={"patch": patch} if self.submit else {"note": "none"})


def run(tmp_path, agent, harness=None, task="fx__calc-1"):
    adapter = SweBenchAdapter(
        CONFIG,
        harness=harness or FixtureHarness(ROOT / "examples/swebench_fixture/repos"),
        root=ROOT,
    )
    orch = SingleRunOrchestrator(
        adapter,
        ArtifactRegistry(tmp_path),
        study_id="swe",
        clock_factory=ManualClock,
        tool_costs={"read_file": Decimal("0.001")},
    )
    record = orch.run(agent, RunRequest(task_id=task, seed=0))
    return record, orch.registry.load("swe", record.artifact_id)


def test_resolved_run_is_fully_instrumented(tmp_path):
    record, artifacts = run(tmp_path, PatchAgent("a - b", "a + b"))
    assert record.outcome.outcome is OutcomeClass.AGENT_SUCCESS
    report = instrument_swebench_run(artifacts)
    assert report.stage == "resolved" and report.agent_attributable
    assert report.fail_to_pass == (1, 1) and report.pass_to_pass == (1, 1)
    assert report.patch.files_changed == 1
    assert (report.patch.lines_added, report.patch.lines_removed) == (1, 1)
    assert report.model_calls == 2
    assert (report.tokens.input_tokens, report.tokens.output_tokens) == (250, 60)
    assert report.tool_calls == {"diff": 1, "list_files": 1, "read_file": 1, "write_file": 1}
    assert report.cost_usd is None and report.cost_status == "partial"  # model unpriced
    prov = report.provenance
    assert prov["grader"] == "swebench_fixture_harness@1"
    assert prov["harness"] == "fixture_harness@1" and prov["scaffold"] == "mini_swe@2"
    assert prov["benchmark_id"] == "swebench_fixture" and prov["task_version"] == 1
    # Grader diagnostics carry counts, never hidden test identifiers or gold.
    details = artifacts["grading_details"]
    assert "test_add" not in str(details) and not find_gold_keys(details)


def test_agent_failures_are_split_by_stage(tmp_path):
    unresolved = instrument_swebench_run(run(tmp_path / "a", PatchAgent("a * b", "a ** b"))[1])
    assert unresolved.stage == "unresolved" and unresolved.pass_to_pass == (0, 1)
    nopatch = instrument_swebench_run(run(tmp_path / "b", PatchAgent("x", "y", submit=False))[1])
    assert nopatch.stage == "no_patch" and not nopatch.patch.present
    assert nopatch.agent_attributable


class FixedHarness(FixtureHarness):
    def __init__(self, result):
        super().__init__(ROOT / "examples/swebench_fixture/repos")
        self.result = result

    def evaluate(self, instance_id, base_commit, patch, expected):
        return self.result


@pytest.mark.parametrize(
    ("result", "stage", "outcome"),
    [
        (
            HarnessResult(setup_ok=False, patch_applied=False, tests_ran=False),
            "setup_failed",
            OutcomeClass.ENVIRONMENT_ERROR,
        ),
        (
            HarnessResult(setup_ok=True, patch_applied=True, tests_ran=False),
            "tests_not_run",
            OutcomeClass.GRADER_ERROR,
        ),
    ],
)
def test_setup_and_test_infrastructure_failures_are_not_attributed(
    tmp_path, result, stage, outcome
):
    record, artifacts = run(tmp_path, PatchAgent("a - b", "a + b"), harness=FixedHarness(result))
    report = instrument_swebench_run(artifacts)
    assert (report.stage, report.outcome) == (stage, outcome)
    assert not report.agent_attributable


def test_summary_excludes_infrastructure_from_resolve_rate(tmp_path):
    reports = [
        instrument_swebench_run(run(tmp_path / "1", PatchAgent("a - b", "a + b"))[1]),
        instrument_swebench_run(run(tmp_path / "2", PatchAgent("a * b", "a ** b"))[1]),
        instrument_swebench_run(
            run(
                tmp_path / "3",
                PatchAgent("a - b", "a + b"),
                harness=FixedHarness(
                    HarnessResult(setup_ok=False, patch_applied=False, tests_ran=False)
                ),
            )[1]
        ),
    ]
    summary = summarize_swebench(reports)
    assert summary["attempts"] == 2 and summary["resolve_rate"] == 0.5
    assert summary["infrastructure_failures"] == 1
    assert summary["total_cost_usd"] is None and summary["unknown_cost_runs"] == 3


def test_instrumentation_is_deterministic(tmp_path):
    a = instrument_swebench_run(run(tmp_path / "x", PatchAgent("a - b", "a + b"))[1])
    b = instrument_swebench_run(run(tmp_path / "y", PatchAgent("a - b", "a + b"))[1])
    assert a == b
    assert patch_stats({"patch": "  "}).present is False
