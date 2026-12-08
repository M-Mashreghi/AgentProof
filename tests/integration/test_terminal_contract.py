from pathlib import Path

import pytest

from agentproof.agents.base import AgentAdapter, AgentResult
from agentproof.benchmarks.base import AdapterError
from agentproof.benchmarks.external import ImagePin
from agentproof.benchmarks.terminal import (
    SimulatedShellBackend,
    TerminalBenchAdapter,
    terminal_reliability,
)
from agentproof.config.loader import load_config
from agentproof.domain.agent_unit import AgentEvaluationUnit
from agentproof.domain.grading import OutcomeClass
from agentproof.reliability.observations import RunObservation
from agentproof.runs import ArtifactRegistry, RunRequest, SingleRunOrchestrator
from agentproof.trajectories import ManualClock

ROOT = Path(__file__).resolve().parents[2]
CONFIG = load_config("configs/benchmarks/terminal_fixture.yaml", root=ROOT).config
IMAGE = ImagePin(image_id="shell_fixture", digest="sha256:" + "cd" * 32, app_versions={"sh": "5"})
pytestmark = pytest.mark.integration


class ShellAgent(AgentAdapter):
    """Runs commands; gives up after one transient failure (no retry)."""

    def __init__(self, commands):
        self.commands = commands

    def evaluation_unit(self):
        return AgentEvaluationUnit.model_validate(
            {
                "agent_id": "sh",
                "agent_version": 1,
                "model": {"provider": "mock", "model_id": "m"},
                "scaffold": {"name": "terminal_loop", "version": 1},
            }
        )

    def run(self, context, tools, recorder):
        for command in self.commands:
            result = tools("shell_exec", {"command": command})
            if result.ok and result.output["exit_code"] == 75:
                break
        return AgentResult(final_output={"done": True})


COUNT = ["wc -l data.txt", "echo 3 > count.txt"]


def make_orch(tmp_path, backend):
    adapter = TerminalBenchAdapter(CONFIG, backend, root=ROOT)
    return SingleRunOrchestrator(
        adapter, ArtifactRegistry(tmp_path), study_id="term", clock_factory=ManualClock
    )


def test_shell_task_success_and_failure(tmp_path):
    orch = make_orch(tmp_path, SimulatedShellBackend(IMAGE))
    ok = orch.run(ShellAgent(COUNT), RunRequest(task_id="term_fx_count_lines", seed=0))
    assert ok.outcome.outcome is OutcomeClass.AGENT_SUCCESS
    over = orch.run(
        ShellAgent(["rm tmp.log", "rm keep.txt"]), RunRequest(task_id="term_fx_cleanup", seed=0)
    )
    assert over.outcome.mismatched_fields == ("keep_intact",)
    details = orch.registry.load("term", ok.artifact_id)["grading_details"]
    assert details["image_digest"] == IMAGE.digest and details["stage"] == "passed"


def test_sandbox_refuses_unknown_commands(tmp_path):
    env = TerminalBenchAdapter(CONFIG, SimulatedShellBackend(IMAGE), root=ROOT).reset_environment(
        "term_fx_cleanup", 0
    )
    out = env.call_tool("shell_exec", {"command": "curl http://example.invalid"})
    assert (
        out["exit_code"] == 127
        and env.call_tool("shell_exec", {"command": "ls"})["stdout"] == "keep.txt\ntmp.log\n"
    )


def test_container_failure_is_environment_error(tmp_path):
    orch = make_orch(tmp_path, SimulatedShellBackend(IMAGE, fail_setup=True))
    record = orch.run(ShellAgent(COUNT), RunRequest(task_id="term_fx_count_lines", seed=0))
    assert record.outcome.outcome is OutcomeClass.ENVIRONMENT_ERROR


def test_repeated_runs_expose_all_k_unreliability(tmp_path):
    orch = make_orch(tmp_path, SimulatedShellBackend(IMAGE, transient_rate=0.3))
    records = [
        orch.run(
            ShellAgent(COUNT), RunRequest(task_id="term_fx_count_lines", seed=s, repeat_index=s)
        )
        for s in range(10)
    ]
    again = [
        make_orch(tmp_path / "b", SimulatedShellBackend(IMAGE, transient_rate=0.3)).run(
            ShellAgent(COUNT), RunRequest(task_id="term_fx_count_lines", seed=s, repeat_index=s)
        )
        for s in range(10)
    ]
    # Seeded flakiness: reproducible across studies, but not all repeats succeed.
    assert [r.outcome.outcome for r in records] == [r.outcome.outcome for r in again]
    (rel,) = terminal_reliability([RunObservation.from_record(r) for r in records], ks=(1, 5))
    assert 0 < rel.all_k.n_successes < rel.all_k.n_attempts == 10
    assert rel.all_k.pass_hat_k[5] < rel.pass_at_1
    assert rel.all_k.all_runs_succeeded is False


def test_pins_must_match_tasks():
    other = ImagePin(image_id="other_image", digest="sha256:" + "00" * 32)
    with pytest.raises(AdapterError, match="expects container"):
        TerminalBenchAdapter(CONFIG, SimulatedShellBackend(other), root=ROOT)
    with pytest.raises(AdapterError):
        TerminalBenchAdapter(
            CONFIG.model_copy(update={"reliability": {}}), SimulatedShellBackend(IMAGE), root=ROOT
        )
