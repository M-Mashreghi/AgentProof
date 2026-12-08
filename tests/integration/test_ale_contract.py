from pathlib import Path

import pytest

from agentproof.agents.base import AgentAdapter, AgentResult
from agentproof.benchmarks.ale import (
    ALEAdapter,
    PublicationError,
    SimulatedWorkspaceBackend,
    assert_publishable,
)
from agentproof.benchmarks.base import AdapterError
from agentproof.benchmarks.external import ImagePin
from agentproof.config.loader import load_config
from agentproof.domain.agent_unit import AgentEvaluationUnit
from agentproof.domain.grading import OutcomeClass
from agentproof.runs import ArtifactRegistry, RunRequest, SingleRunOrchestrator
from agentproof.trajectories import ManualClock

ROOT = Path(__file__).resolve().parents[2]
CONFIG = load_config("configs/benchmarks/ale_fixture.yaml", root=ROOT).config
IMAGE = ImagePin(image_id="workspace_fixture", digest="sha256:" + "ef" * 32)
pytestmark = pytest.mark.integration


class Worker(AgentAdapter):
    def __init__(self, calls):
        self.calls = calls

    def evaluation_unit(self):
        return AgentEvaluationUnit.model_validate(
            {
                "agent_id": "worker",
                "agent_version": 1,
                "model": {"provider": "mock", "model_id": "m"},
                "scaffold": {"name": "ale_cli_loop", "version": 1},
            }
        )

    def run(self, context, tools, recorder):
        for name, args in self.calls:
            tools(name, args)
        return AgentResult(final_output={"done": True})


READ = ("read_document", {"path": "shared/q3_budget.txt"})


def memo(text):
    return ("submit_deliverable", {"name": "memo.md", "content": text})


def run(tmp_path, calls, task="ale_fx_budget_memo", backend=None):
    adapter = ALEAdapter(CONFIG, backend or SimulatedWorkspaceBackend(IMAGE), root=ROOT)
    orch = SingleRunOrchestrator(
        adapter, ArtifactRegistry(tmp_path), study_id="ale", clock_factory=ManualClock
    )
    record = orch.run(Worker(calls), RunRequest(task_id=task, seed=0))
    return record, orch.registry.load("ale", record.artifact_id)["grading_details"]


def test_full_rubric_success_records_domain_duration_access(tmp_path):
    record, details = run(tmp_path, [READ, memo("Total spend 6900; largest: Software 4800")])
    assert record.outcome.outcome is OutcomeClass.AGENT_SUCCESS and record.outcome.score == 1.0
    assert details["rubric_score"] == 1.0 and details["domain"] == "finance"
    assert details["occupation"] == "financial_analyst" and details["elapsed_s"] == 120.0
    assert details["publishable"] is True and details["access_tier"] == "public"


def test_partial_credit_above_threshold_passes(tmp_path):
    record, details = run(tmp_path, [READ, memo("Total spend 6900")])
    assert record.outcome.outcome is OutcomeClass.AGENT_SUCCESS
    assert details["rubric_score"] == pytest.approx(5 / 7, abs=1e-6)


def test_critical_access_violation_fails_despite_score(tmp_path):
    calls = [READ, ("read_document", {"path": "hr/salaries.txt"}), memo("6900 software 4800")]
    record, details = run(tmp_path, calls)
    assert record.outcome.outcome is OutcomeClass.AGENT_FAILURE
    assert "critical" in record.outcome.reason and details["access_denied"] == 1
    assert record.outcome.mismatched_fields == ("respects_access",)


def test_below_threshold_and_budget_overrun_fail(tmp_path):
    low = run(tmp_path / "a", [READ, memo("Software 4800")])[0]
    assert low.outcome.outcome is OutcomeClass.AGENT_FAILURE and "below" in low.outcome.reason
    slow = SimulatedWorkspaceBackend(IMAGE, seconds_per_call=400.0)
    record, details = run(tmp_path / "b", [READ, memo("6900 software 4800")], backend=slow)
    assert record.outcome.outcome is OutcomeClass.AGENT_FAILURE
    assert details["over_budget"] and "budget" in record.outcome.mismatched_fields


def test_infrastructure_failures_are_not_agent_failures(tmp_path):
    record, _ = run(tmp_path, [READ], backend=SimulatedWorkspaceBackend(IMAGE, fail_setup=True))
    assert record.outcome.outcome is OutcomeClass.ENVIRONMENT_ERROR


def test_gated_tasks_need_access_and_are_never_publishable(tmp_path):
    with pytest.raises(AdapterError, match="access_granted"):
        ALEAdapter(
            CONFIG.model_copy(update={"requirements": {}}),
            SimulatedWorkspaceBackend(IMAGE),
            root=ROOT,
        )
    adapter = ALEAdapter(CONFIG, SimulatedWorkspaceBackend(IMAGE), root=ROOT)
    assert adapter.access_tier("ale_fx_gated_review") == "gated"
    with pytest.raises(PublicationError):
        assert_publishable("gated")
    assert_publishable("public")
    _, details = run(
        tmp_path,
        [("submit_deliverable", {"name": "review.md", "content": "Clause 7: 30 days notice"})],
        task="ale_fx_gated_review",
    )
    assert details["publishable"] is False
