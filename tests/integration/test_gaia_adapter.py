import json
from pathlib import Path

import pytest

from agentproof.benchmarks import RunSubmission, create_adapter, verify_environment_reset
from agentproof.benchmarks.gaia import GaiaAdapter, gaia_match, split_gaia_records
from agentproof.config.loader import load_config
from agentproof.domain import HiddenStateLeakError, find_gold_keys
from agentproof.domain.grading import OutcomeClass
from agentproof.domain.trajectory import RunTrajectory

ROOT = Path(__file__).resolve().parents[2]
CONFIG = load_config("configs/benchmarks/gaia_fixture.yaml", root=ROOT).config


def adapter():
    return GaiaAdapter(
        CONFIG, root=ROOT, attachments_dir=ROOT / "examples/gaia_fixture/attachments"
    )


def grade(a, task_id, output):
    ref = a.load_task(task_id)
    traj = RunTrajectory(
        run_id="run_g",
        task_id=task_id,
        agent_version="v1",
        started_at="2026-01-01T00:00:00Z",
        ended_at="2026-01-01T00:00:00Z",
    )
    return a.grade(
        RunSubmission(
            run_id="run_g",
            task=ref,
            final_output=output,
            trajectory=traj,
            final_environment_hash="0" * 64,
        )
    ).outcome


def test_contexts_hide_labels_and_pin_versions():
    a = adapter()
    assert isinstance(create_adapter(CONFIG, root=ROOT), GaiaAdapter)
    ctx = a.task_context("gaia_fx_003")
    assert ctx.instruction.startswith("Synthetic fixture")
    assert ctx.tool_names == ("read_attachment",) and ctx.metadata["level"] == 2
    dumped = json.dumps(ctx.model_dump(mode="json"))
    assert "Lausanne" not in dumped and not find_gold_keys(ctx.model_dump(mode="json"))
    meta = a.benchmark_metadata()
    assert (meta.benchmark_version, meta.grader_id) == (1, "gaia_quasi_exact")


def test_quasi_exact_grading():
    a = adapter()
    assert grade(a, "gaia_fx_001", {"answer": "84.0"}) is OutcomeClass.AGENT_SUCCESS
    assert grade(a, "gaia_fx_002", {"answer": "2;3;5"}) is OutcomeClass.AGENT_SUCCESS
    assert grade(a, "gaia_fx_003", {"answer": " lausanne. "}) is OutcomeClass.AGENT_SUCCESS
    assert grade(a, "gaia_fx_004", {"answer": "$1250"}) is OutcomeClass.AGENT_SUCCESS
    assert grade(a, "gaia_fx_001", {"answer": "85"}) is OutcomeClass.AGENT_FAILURE
    assert grade(a, "gaia_fx_001", {"result": "84"}) is OutcomeClass.AGENT_FAILURE
    assert not gaia_match("2, 3", "2, 3, 5")


def test_attachment_tool_is_scoped_and_reset_is_clean():
    a = adapter()
    env = a.reset_environment("gaia_fx_003", 0)
    assert "Lausanne" in env.call_tool("read_attachment", {"file_name": "note.txt"})["content"]
    with pytest.raises(ValueError):
        env.call_tool("read_attachment", {"file_name": "../gold.jsonl"})
    assert a.reset_environment("gaia_fx_001", 0).tool_specs() == ()
    assert verify_environment_reset(a, "gaia_fx_003", 0).ok


def test_split_and_leak_guards(tmp_path):
    rows = [
        {
            "task_id": "x1",
            "Question": "Q?",
            "Level": "2",
            "file_name": "",
            "Final answer": "42",
            "Annotator Metadata": {"steps": "..."},
        }
    ]
    public, gold = split_gaia_records(rows)
    assert public == [{"task_id": "x1", "task_version": 1, "instruction": "Q?", "level": 2}]
    assert gold[0]["expected"] == {"answer": "42"}
    leaky = tmp_path / "tasks.jsonl"
    leaky.write_text(
        json.dumps({"task_id": "x1", "instruction": "Q?", "Final answer": "42"}) + "\n"
    )
    (tmp_path / "gold.jsonl").write_text(json.dumps(gold[0]) + "\n")
    cfg = CONFIG.model_copy(update={"task_source": "tasks.jsonl", "grader_source": "gold.jsonl"})
    with pytest.raises(HiddenStateLeakError, match="Final answer"):
        GaiaAdapter(cfg, root=tmp_path)
    unpinned = CONFIG.model_copy(update={"requirements": {}})
    with pytest.raises(Exception, match="pinned"):
        GaiaAdapter(unpinned, root=ROOT)
