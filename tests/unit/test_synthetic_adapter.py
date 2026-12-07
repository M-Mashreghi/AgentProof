import json
from pathlib import Path

import pytest

from agentproof.benchmarks import (
    AdapterError,
    Capability,
    RunSubmission,
    SyntheticBenchmarkAdapter,
    create_adapter,
)
from agentproof.config import load_config
from agentproof.domain import OutcomeClass, find_gold_keys

ROOT = Path(__file__).resolve().parents[2]


@pytest.fixture()
def adapter():
    return SyntheticBenchmarkAdapter(root=ROOT)


def test_created_from_repo_config():
    cfg = load_config(ROOT / "configs/benchmarks/synthetic.yaml", root=ROOT).config
    adapter = create_adapter(cfg, root=ROOT)
    assert isinstance(adapter, SyntheticBenchmarkAdapter)
    meta = adapter.benchmark_metadata()
    assert (meta.benchmark_id, meta.benchmark_version) == ("synthetic_reliability", 1)


def test_lists_and_loads_versioned_tasks(adapter):
    refs = adapter.list_tasks()
    assert [r.task_id for r in refs] == ["t1", "t2"]
    assert adapter.load_task("t1").key == "synthetic_reliability@1/t1@1"
    assert adapter.list_tasks("test") == []
    with pytest.raises(AdapterError):
        adapter.load_task("missing")


def test_task_context_never_contains_gold(adapter):
    gold = [
        json.loads(line)
        for line in (ROOT / "examples/tasks_gold.jsonl").read_text().split("\n")
        if line
    ]
    for ref in adapter.list_tasks():
        ctx = adapter.task_context(ref.task_id)
        dumped = ctx.model_dump_json()
        assert find_gold_keys(ctx.model_dump()) == []
        assert "expected" not in dumped
        assert ctx.tool_names == ("calculator", "customer_lookup")
    assert "Lausanne" not in adapter.task_context("t2").model_dump_json()
    assert gold  # gold exists separately


def test_tools_work_and_environment_is_deterministic(adapter):
    env = adapter.reset_environment("t1", seed=3)
    assert env.call_tool("calculator", {"a": 2, "b": 3, "op": "add"}) == {"value": 5}
    assert env.call_tool("customer_lookup", {"customer_id": "C-42"})["city"] == "Lausanne"
    with pytest.raises(ValueError):
        env.call_tool("calculator", {"a": 1, "b": 0, "op": "div"})
    with pytest.raises(ValueError):
        env.call_tool("nope", {})
    a = adapter.reset_environment("t1", seed=3).state_hash()
    b = adapter.reset_environment("t1", seed=3).state_hash()
    assert a == b
    assert env.state_hash() != a  # calls are observable state


def test_exact_structured_grading(adapter):
    ref = adapter.load_task("t1")
    ok = adapter.grade(RunSubmission(run_id="r", task=ref, final_output={"value": 5}))
    assert ok.outcome is OutcomeClass.AGENT_SUCCESS and ok.grader_version == 1
    bad = adapter.grade(RunSubmission(run_id="r", task=ref, final_output={"value": 4}))
    assert bad.outcome is OutcomeClass.AGENT_FAILURE and bad.mismatched_fields == ("value",)
    assert "5" not in bad.reason
    none = adapter.grade(RunSubmission(run_id="r", task=ref, final_output=None))
    assert none.outcome is OutcomeClass.AGENT_FAILURE
    stale = ref.model_copy(update={"task_version": 2})
    err = adapter.grade(RunSubmission(run_id="r", task=stale, final_output={"value": 5}))
    assert err.outcome is OutcomeClass.GRADER_ERROR


def test_grading_is_deterministic(adapter):
    ref = adapter.load_task("t2")
    sub = RunSubmission(run_id="r", task=ref, final_output={"city": "Lausanne"})
    assert adapter.grade(sub) == adapter.grade(sub)


def test_declares_all_capabilities(adapter):
    assert adapter.supports(Capability.EXACT_GRADER)
    assert adapter.supports(Capability.DETERMINISTIC_RESET)


def test_gold_in_task_source_is_rejected(tmp_path):
    (tmp_path / "tasks.jsonl").write_text('{"task_id":"t1","instruction":"x","expected":{}}\n')
    (tmp_path / "gold.jsonl").write_text('{"task_id":"t1","expected":{}}\n')
    for name in ("tool_schema.json", "synthetic_environment.json"):
        (tmp_path / name).write_text((ROOT / "examples" / name).read_text())
    from agentproof.config.models import BenchmarkConfig
    from agentproof.domain import HiddenStateLeakError

    cfg = BenchmarkConfig(
        benchmark_id="b",
        benchmark_version=1,
        adapter="synthetic",
        task_source="tasks.jsonl",
        grader_source="gold.jsonl",
    )
    with pytest.raises(HiddenStateLeakError):
        SyntheticBenchmarkAdapter(
            cfg,
            root=tmp_path,
            tool_schema="tool_schema.json",
            environment_data="synthetic_environment.json",
        )
