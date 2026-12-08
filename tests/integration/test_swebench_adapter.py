import json
from pathlib import Path

import pytest

from agentproof.benchmarks import RunSubmission, create_adapter, verify_environment_reset
from agentproof.benchmarks.base import AdapterError
from agentproof.benchmarks.swebench import (
    FixtureHarness,
    HarnessResult,
    PatchError,
    SweBenchAdapter,
    SweHarness,
    apply_patch,
    make_patch,
)
from agentproof.config.loader import load_config
from agentproof.domain import HiddenStateLeakError, find_gold_keys
from agentproof.domain.grading import OutcomeClass
from agentproof.domain.trajectory import RunTrajectory

ROOT = Path(__file__).resolve().parents[2]
CONFIG = load_config("configs/benchmarks/swebench_fixture.yaml", root=ROOT).config
HARNESS = FixtureHarness(ROOT / "examples/swebench_fixture/repos")


def adapter(config=CONFIG, harness=HARNESS):
    return SweBenchAdapter(config, harness=harness, root=ROOT)


def grade(a, task_id, output, run_id="run_s"):
    traj = RunTrajectory(
        run_id=run_id,
        task_id=task_id,
        agent_version="v1",
        started_at="2026-01-01T00:00:00Z",
        ended_at="2026-01-01T00:00:00Z",
    )
    return a.grade(
        RunSubmission(
            run_id=run_id,
            task=a.load_task(task_id),
            final_output=output,
            trajectory=traj,
            final_environment_hash="0" * 64,
        )
    )


def solve(a, task_id, old, new):
    env = a.reset_environment(task_id, seed=0)
    files = env.call_tool("list_files", {})["files"]
    path = files[0]
    content = env.call_tool("read_file", {"path": path})["content"]
    env.call_tool("write_file", {"path": path, "content": content.replace(old, new)})
    return env.call_tool("diff", {})["patch"]


def test_public_context_has_metadata_but_no_tests_or_patch():
    a = adapter()
    assert isinstance(create_adapter(CONFIG, harness=HARNESS, root=ROOT), SweBenchAdapter)
    ctx = a.task_context("fx__calc-1")
    assert ctx.metadata["repo"] == "fixture/calc" and ctx.metadata["base_commit"].endswith("1")
    dumped = json.dumps(ctx.model_dump(mode="json"))
    assert "test_add" not in dumped and "return a + b" not in dumped
    assert not find_gold_keys(ctx.model_dump(mode="json"))
    meta = a.benchmark_metadata()
    assert (meta.grader_id, meta.grader_version) == ("swebench_fixture_harness", 1)


def test_resolved_unresolved_and_unappliable_patches():
    a = adapter()
    good = solve(a, "fx__calc-1", "a - b", "a + b")
    assert grade(a, "fx__calc-1", {"patch": good}).outcome is OutcomeClass.AGENT_SUCCESS
    breaks_p2p = solve(a, "fx__calc-1", "a * b", "a ** b")
    assert grade(a, "fx__calc-1", {"patch": breaks_p2p}).outcome is OutcomeClass.AGENT_FAILURE
    assert grade(a, "fx__calc-1", {"patch": ""}).outcome is OutcomeClass.AGENT_FAILURE
    wrong_base = good.replace("-    return a - b", "-    return a / b")
    out = grade(a, "fx__calc-1", {"patch": wrong_base})
    assert out.outcome is OutcomeClass.AGENT_FAILURE and "apply" in (out.reason or "")
    greet = solve(a, "fx__greet-2", "+ name", '+ name + "!"')
    assert grade(a, "fx__greet-2", {"patch": greet}).outcome is OutcomeClass.AGENT_SUCCESS


class BrokenHarness(SweHarness):
    harness_id = "broken"
    harness_version = 3

    def __init__(self, result):
        self.result = result

    def repository(self, instance_id, base_commit):
        return {"x.py": "x = 1\n"}

    def evaluate(self, instance_id, base_commit, patch, expected):
        return self.result


@pytest.mark.parametrize(
    ("result", "expected"),
    [
        (
            HarnessResult(setup_ok=False, patch_applied=False, tests_ran=False),
            OutcomeClass.ENVIRONMENT_ERROR,
        ),
        (
            HarnessResult(setup_ok=True, patch_applied=True, tests_ran=False),
            OutcomeClass.GRADER_ERROR,
        ),
    ],
)
def test_harness_infrastructure_failures_are_not_agent_failures(result, expected):
    a = adapter(harness=BrokenHarness(result))
    assert grade(a, "fx__calc-1", {"patch": "--- a/x\n+++ b/x\n"}).outcome is expected


def test_each_reset_is_an_isolated_fresh_checkout():
    a = adapter()
    first = a.reset_environment("fx__calc-1", seed=0)
    first.call_tool("write_file", {"path": "calc/ops.py", "content": "broken"})
    second = a.reset_environment("fx__calc-1", seed=0)
    assert second.call_tool("read_file", {"path": "calc/ops.py"})["content"].startswith("def add")
    assert second.call_tool("diff", {})["patch"] == ""
    assert {t.name for t in second.tool_specs()} == {
        "list_files",
        "read_file",
        "write_file",
        "diff",
    }
    verify_environment_reset(a, "fx__calc-1", seed=0)
    with pytest.raises(ValueError):
        second.call_tool("write_file", {"path": "../escape", "content": "x"})


def test_config_guards_and_instance_count():
    for change in (
        {"requirements": {"pin_harness_version": True}},
        {"guards": {"isolate_repo_per_run": True}},
        {"subset": "lite"},
        {"expected_instances": 500},
    ):
        with pytest.raises(AdapterError):
            adapter(CONFIG.model_copy(update=change))


def test_hidden_fields_in_public_records_are_rejected(tmp_path):
    tasks = [json.loads(x) for x in (ROOT / CONFIG.task_source).read_text().splitlines()]
    tasks[0]["FAIL_TO_PASS"] = ["test_add"]
    (tmp_path / "tasks.jsonl").write_text("\n".join(json.dumps(t) for t in tasks))
    (tmp_path / "gold.jsonl").write_text((ROOT / CONFIG.grader_source).read_text())
    cfg = CONFIG.model_copy(update={"task_source": "tasks.jsonl", "grader_source": "gold.jsonl"})
    with pytest.raises(HiddenStateLeakError):
        SweBenchAdapter(cfg, harness=HARNESS, root=tmp_path)


def test_patch_roundtrip_and_errors():
    before = {"a.txt": "one\ntwo\nthree\n"}
    after = {"a.txt": "one\n2\nthree\n", "new.txt": "fresh\n"}
    assert apply_patch(before, make_patch(before, after)) == after
    with pytest.raises(PatchError):
        apply_patch({"a.txt": "other\n"}, make_patch(before, after))
