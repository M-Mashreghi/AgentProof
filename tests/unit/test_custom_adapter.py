from pathlib import Path

import pytest

from agentproof.benchmarks import (
    AdapterError,
    CustomTaskAdapter,
    RunSubmission,
    create_adapter,
)
from agentproof.config import load_config
from agentproof.config.models import BenchmarkConfig, GraderSpec
from agentproof.domain import HiddenStateLeakError, OutcomeClass

ROOT = Path(__file__).resolve().parents[2]


def _cfg(**kw):
    base = dict(
        benchmark_id="custom_yaml",
        benchmark_version=3,
        adapter="yaml",
        task_source="examples/custom_tasks.yaml",
        grader_source="examples/custom_tasks_gold.yaml",
        grader=GraderSpec(type="structured", version=2),
    )
    base.update(kw)
    return BenchmarkConfig(**base)


def test_jsonl_config_from_repo():
    cfg = load_config(ROOT / "configs/benchmarks/custom_tasks.yaml", root=ROOT).config
    adapter = create_adapter(cfg, root=ROOT)
    assert isinstance(adapter, CustomTaskAdapter)
    assert [r.task_id for r in adapter.list_tasks()] == ["t1", "t2"]
    assert adapter.benchmark_metadata().grader_id == "custom_exact_or_structured"


def test_yaml_tasks_with_splits_versions_and_grader_config():
    adapter = CustomTaskAdapter(_cfg(), root=ROOT)
    assert adapter.list_tasks() == []
    assert adapter.splits() == ["dev"]
    refs = adapter.list_tasks("dev")
    assert [r.key for r in refs] == [
        "custom_yaml@3/refund_window@2",
        "custom_yaml@3/shipping_region@1",
    ]
    meta = adapter.benchmark_metadata()
    assert (meta.grader_id, meta.grader_version) == ("custom_structured", 2)
    ctx = adapter.task_context("refund_window")
    assert ctx.inputs == {"days_since_purchase": 20, "refund_window_days": 30}
    assert "refund_allowed" not in ctx.model_dump_json()


def test_grading_uses_hidden_gold_only():
    adapter = CustomTaskAdapter(_cfg(), root=ROOT)
    ref = adapter.load_task("shipping_region")
    good = adapter.grade(RunSubmission(run_id="r", task=ref, final_output={"region": "EU"}))
    bad = adapter.grade(RunSubmission(run_id="r", task=ref, final_output={"region": "US"}))
    assert good.outcome is OutcomeClass.AGENT_SUCCESS
    assert bad.outcome is OutcomeClass.AGENT_FAILURE and "EU" not in bad.model_dump_json()


def test_ids_are_stable_across_loads():
    a = CustomTaskAdapter(_cfg(), root=ROOT).list_tasks("dev")
    b = CustomTaskAdapter(_cfg(), root=ROOT).list_tasks("dev")
    assert a == b


def test_environment_is_fresh_and_tool_less():
    adapter = CustomTaskAdapter(_cfg(), root=ROOT)
    env = adapter.reset_environment("refund_window", 0)
    assert env.tool_specs() == ()
    with pytest.raises(ValueError):
        env.call_tool("anything", {})
    assert env is not adapter.reset_environment("refund_window", 0)


def _write(tmp_path, tasks, gold):
    (tmp_path / "t.jsonl").write_text(tasks)
    (tmp_path / "g.jsonl").write_text(gold)
    return _cfg(task_source="t.jsonl", grader_source="g.jsonl", adapter="jsonl")


@pytest.mark.parametrize(
    "tasks,gold,error,match",
    [
        (
            '{"instruction":"x","task_id":"a"}\n{"instruction":"x","task_id":"a"}\n',
            '{"instruction":"x","task_id":"a","expected":{}}\n',
            AdapterError,
            "duplicate task_id",
        ),
        ('{"instruction":"x","task_id":"a"}\n', "", AdapterError, "without gold"),
        (
            '{"instruction":"x","task_id":"a"}\n',
            '{"task_id":"b","expected":{}}\n',
            AdapterError,
            "no agent-visible",
        ),
        (
            '{"instruction":"x","task_id":"a","task_version":2}\n',
            '{"instruction":"x","task_id":"a","expected":{}}\n',
            AdapterError,
            "version",
        ),
        (
            '{"instruction":"x","task_id":"a"}\n',
            '{"instruction":"x","task_id":"a"}\n',
            AdapterError,
            "expected",
        ),
        (
            '{"instruction":"x","task_id":"a","gold":1}\n',
            '{"instruction":"x","task_id":"a","expected":{}}\n',
            HiddenStateLeakError,
            "grader-only",
        ),
        (
            '{"instruction":"x","task_id":"a","inputs":{"expected":1}}\n',
            '{"instruction":"x","task_id":"a","expected":{}}\n',
            AdapterError,
            "grader-only",
        ),
    ],
)
def test_invalid_sources_rejected(tmp_path, tasks, gold, error, match):
    with pytest.raises(error, match=match):
        CustomTaskAdapter(_write(tmp_path, tasks, gold), root=tmp_path)


def test_unknown_grader_type_rejected():
    with pytest.raises(AdapterError, match="unsupported grader"):
        CustomTaskAdapter(_cfg(grader=GraderSpec(type="llm_judge")), root=ROOT)
