import json
from pathlib import Path

from agentproof.workflow.repository import (
    check_ledger_status,
    check_task_gold_alignment,
    check_typed_configs,
    run_repository_checks,
)

ROOT = Path(__file__).resolve().parents[2]
BENCH = """\
benchmark_id: b
benchmark_version: 1
adapter: jsonl
task_source: tasks.jsonl
grader_source: gold.jsonl
"""


def _repo(tmp_path, tasks, golds, bench=BENCH):
    (tmp_path / "pyproject.toml").write_text("")
    (tmp_path / "configs" / "benchmarks").mkdir(parents=True)
    (tmp_path / "configs" / "benchmarks" / "b.yaml").write_text(bench)
    (tmp_path / "tasks.jsonl").write_text("\n".join(json.dumps(t) for t in tasks) + "\n")
    (tmp_path / "gold.jsonl").write_text("\n".join(json.dumps(g) for g in golds) + "\n")
    return tmp_path


def test_this_repository_is_clean():
    assert run_repository_checks(ROOT) == []


def test_aligned_tasks_pass(tmp_path):
    repo = _repo(
        tmp_path,
        [{"task_id": "t1", "task_version": 1}],
        [{"task_id": "t1", "task_version": 1, "expected": {}}],
    )
    assert check_typed_configs(repo) == []
    assert check_task_gold_alignment(repo) == []


def test_alignment_problems_reported(tmp_path):
    repo = _repo(
        tmp_path,
        [
            {"task_id": "t1", "task_version": 1},
            {"task_id": "t1", "task_version": 1},
            {"task_id": "t2", "task_version": 2},
            {"task_id": "t3", "task_version": 1},
        ],
        [
            {"task_id": "t2", "task_version": 1, "expected": {}},
            {"task_id": "t3", "task_version": 1, "expected": {}},
            {"task_id": "ghost", "task_version": 1, "expected": {}},
        ],
    )
    problems = "\n".join(check_task_gold_alignment(repo))
    assert "duplicate task_id 't1'" in problems
    assert "'t1' has no gold record" in problems
    assert "'t2' version differs" in problems
    assert "'ghost' has no agent-visible task" in problems
    assert "t3" not in problems


def test_invalid_typed_config_reported(tmp_path):
    repo = _repo(tmp_path, [], [], bench=BENCH + "unknown_key: 1\n")
    assert check_typed_configs(repo)


def test_ledger_mismatch_reported(tmp_path):
    (tmp_path / "docs").mkdir()
    (tmp_path / "docs/TASKS.md").write_text("- [ ] **Task 1.1** — A\n")
    (tmp_path / "docs/PROJECT_PHASES_AND_TASKS.md").write_text(
        "### Task 1.1: A\n\n**Status:** `[x]` Completed\\\n"
    )
    assert check_ledger_status(tmp_path) == ["task 1.1: TASKS.md [ ] vs PROJECT_PHASES [x]"]
