import subprocess
import sys
from pathlib import Path

import pytest

from agentproof.agents.base import AgentAdapter, AgentResult
from agentproof.benchmarks import verify_environment_reset
from agentproof.benchmarks.base import AdapterError
from agentproof.benchmarks.external import ImagePin, load_backend
from agentproof.benchmarks.osworld import OSWorldAdapter, SimulatedDesktopBackend
from agentproof.config.loader import load_config
from agentproof.domain import find_gold_keys
from agentproof.domain.agent_unit import AgentEvaluationUnit
from agentproof.domain.grading import OutcomeClass
from agentproof.runs import ArtifactRegistry, RunRequest, SingleRunOrchestrator
from agentproof.trajectories import ManualClock

ROOT = Path(__file__).resolve().parents[2]
CONFIG = load_config("configs/benchmarks/osworld_fixture.yaml", root=ROOT).config
IMAGE = ImagePin(
    image_id="ubuntu_desktop_fixture",
    digest="sha256:" + "ab" * 32,
    app_versions={"editor": "1.2.0"},
)
pytestmark = pytest.mark.integration


class GuiAgent(AgentAdapter):
    def __init__(self, actions):
        self.actions = actions

    def evaluation_unit(self):
        return AgentEvaluationUnit.model_validate(
            {
                "agent_id": "gui",
                "agent_version": 1,
                "model": {"provider": "mock", "model_id": "vlm"},
                "scaffold": {"name": "screenshot_loop", "version": 1},
            }
        )

    def run(self, context, tools, recorder):
        tools("gui_screenshot", {})
        for name, args in self.actions:
            tools(name, args)
        return AgentResult(final_output={"done": True})


def run(tmp_path, actions, task="osw_fx_append_line", backend=None):
    adapter = OSWorldAdapter(CONFIG, backend or SimulatedDesktopBackend(IMAGE), root=ROOT)
    orch = SingleRunOrchestrator(
        adapter, ArtifactRegistry(tmp_path), study_id="osw", clock_factory=ManualClock
    )
    record = orch.run(GuiAgent(actions), RunRequest(task_id=task, seed=0))
    return record, orch.registry.load("osw", record.artifact_id)


APPEND = [
    ("gui_click", {"element": "editor.doc:notes.txt"}),
    ("gui_type", {"text": "done\n"}),
    ("gui_key", {"combo": "ctrl+s"}),
]


def test_execution_graded_success_with_pinned_image(tmp_path):
    record, artifacts = run(tmp_path, APPEND)
    assert record.outcome.outcome is OutcomeClass.AGENT_SUCCESS
    details = artifacts["grading_details"]
    assert details["image_digest"] == IMAGE.digest and details["app_versions"] == {
        "editor": "1.2.0"
    }
    assert details["backend"] == "simulated_desktop@1" and details["stage"] == "passed"
    assert artifacts["benchmark"]["grader_id"] == "osworld_simulated_desktop"
    # Observations are hashes; the trajectory never stores raw screens or gold.
    assert record.trajectory.tool_names()[:2] == ["gui_screenshot", "gui_click"]
    assert not find_gold_keys(artifacts["trajectory"]) and "done\\n" not in str(
        artifacts["trajectory"]
    )


def test_unsaved_edit_fails_execution_check(tmp_path):
    record, _ = run(tmp_path, APPEND[:2])
    assert record.outcome.outcome is OutcomeClass.AGENT_FAILURE
    assert record.outcome.mismatched_fields == ("saved_with_done",)


def test_vm_setup_failure_is_environment_error(tmp_path):
    record, artifacts = run(
        tmp_path, APPEND, backend=SimulatedDesktopBackend(IMAGE, fail_setup=True)
    )
    assert record.outcome.outcome is OutcomeClass.ENVIRONMENT_ERROR


def test_evaluator_crash_is_grader_error(tmp_path):
    adapter = OSWorldAdapter(CONFIG, SimulatedDesktopBackend(IMAGE), root=ROOT)
    hidden = adapter._hidden["osw_fx_replace"]
    adapter._hidden["osw_fx_replace"] = hidden.model_copy(
        update={"expected": {"checks": [{"id": "x", "type": "pixel_magic", "path": "draft.txt"}]}}
    )
    orch = SingleRunOrchestrator(
        adapter, ArtifactRegistry(tmp_path), study_id="osw", clock_factory=ManualClock
    )
    record = orch.run(GuiAgent([]), RunRequest(task_id="osw_fx_replace", seed=0))
    assert record.outcome.outcome is OutcomeClass.GRADER_ERROR


def test_reset_contract_and_isolated_sessions():
    adapter = OSWorldAdapter(CONFIG, SimulatedDesktopBackend(IMAGE), root=ROOT)
    report = verify_environment_reset(adapter, "osw_fx_append_line", 0)
    assert all(c.passed for c in report.checks)
    a = adapter.reset_environment("osw_fx_append_line", 0)
    a.call_tool("gui_click", {"element": "editor.doc:notes.txt"})
    b = adapter.reset_environment("osw_fx_append_line", 0)
    assert b.state_snapshot()["session"]["focused"] is None


def test_pins_and_public_metadata_are_required():
    with pytest.raises(AdapterError):
        OSWorldAdapter(
            CONFIG.model_copy(update={"requirements": {}}),
            SimulatedDesktopBackend(IMAGE),
            root=ROOT,
        )
    with pytest.raises(ValueError):
        ImagePin(image_id="x", digest="latest")


def test_backends_are_optional_and_lazily_loaded():
    with pytest.raises(AdapterError, match="not part of the AgentProof base install"):
        load_backend("osworld_backend_not_installed:make")
    backend = load_backend("agentproof.benchmarks.osworld:SimulatedDesktopBackend", image=IMAGE)
    assert backend.backend_id == "simulated_desktop"
    code = "import agentproof.benchmarks, sys; print('desktop_env' in sys.modules)"
    out = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, check=True)
    assert out.stdout.strip() == "False"
