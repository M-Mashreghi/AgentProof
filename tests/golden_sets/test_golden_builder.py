import json
from pathlib import Path

import pytest

from agentproof.domain.benchmark import BenchmarkTask, HiddenGraderState, PublicTaskContext, TaskRef
from agentproof.golden_sets.builder import (
    GoldenCase,
    GoldenSetBuilder,
    GoldenSetError,
    Provenance,
    ReviewStatus,
    Severity,
    SourceKind,
    case_from_trace,
    contamination_warnings,
    load_golden_set,
    write_golden_set,
)
from agentproof.trace_ingest.otlp import ingest_otlp

ROOT = Path(__file__).resolve().parents[2]


def case(case_id, instruction="Look up order O-1", status=ReviewStatus.REVIEWED, **kw):
    ref = TaskRef(benchmark_id="golden", benchmark_version=1, task_id=case_id, task_version=1)
    return GoldenCase(
        case_id=case_id,
        task=BenchmarkTask(
            public=PublicTaskContext(ref=ref, instruction=instruction),
            hidden=HiddenGraderState(ref=ref, expected={"status": "ok"}),
        ),
        provenance=Provenance(kind=SourceKind.FIXTURE, ref="unit"),
        review_status=status,
        **kw,
    )


def fixture_builder():
    return GoldenSetBuilder("support_golden", 1).add_fixture(
        ROOT / "examples/supportops_tasks.jsonl",
        ROOT / "examples/supportops_gold.jsonl",
        benchmark_id="supportops",
    )


def test_fixture_import_keeps_halves_separate_and_critical():
    golden = fixture_builder().build()
    assert [c.case_id for c in golden.cases] == ["support_1", "support_2"]
    assert golden.critical_case_ids == ("support_2",)
    for public in golden.public_contexts():
        assert "expected" not in public.model_dump_json()
    assert golden.hidden_for("support_1").expected == {"status": "in_transit"}


def test_hash_is_deterministic_and_content_sensitive():
    a = fixture_builder().build().content_hash()
    assert a == fixture_builder().build().content_hash()
    other = GoldenSetBuilder("support_golden", 1).add(case("x")).build()
    assert other.content_hash() != a


def test_dedup_on_normalized_public_input():
    golden = (
        GoldenSetBuilder("s", 1)
        .add(case("a", "Look up  order O-1"))
        .add(case("b", "look up order o-1"))
        .add(case("c", "Cancel order O-2"))
        .build()
    )
    assert [c.case_id for c in golden.cases] == ["a", "c"]
    assert [(d.dropped_case_id, d.kept_case_id) for d in golden.dedup] == [("b", "a")]


def test_review_status_gates_inclusion():
    builder = (
        GoldenSetBuilder("s", 1)
        .add(case("ok"))
        .add(case("draft", "Draft task", status=ReviewStatus.DRAFT))
        .add(case("no", "Rejected task", status=ReviewStatus.REJECTED))
    )
    assert [c.case_id for c in builder.build().cases] == ["ok"]
    with_drafts = builder.build(allow_drafts=True)
    assert [c.case_id for c in with_drafts.cases] == ["draft", "ok"]
    assert with_drafts.includes_drafts
    with pytest.raises(GoldenSetError):
        GoldenSetBuilder("s", 1).add(case("d", status=ReviewStatus.DRAFT)).build()


def test_duplicate_ids_rejected():
    with pytest.raises(GoldenSetError):
        GoldenSetBuilder("s", 1).add(case("a")).add(case("a", "other"))


def test_contamination_exact_and_overlap():
    golden = fixture_builder().build()
    corpus = [
        "few-shot: Look up order O-100 and report shipment status.",
        "Customer asks for a refund on O-200. Check policy and escalate.",
        "unrelated text",
    ]
    warnings = contamination_warnings(golden, corpus)
    kinds = {(w.case_id, w.kind) for w in warnings}
    assert ("support_1", "exact") in kinds
    assert ("support_2", "overlap") in kinds
    assert not any(w.corpus_item == 2 for w in warnings)


def test_write_load_roundtrip_and_version_immutability(tmp_path):
    golden = fixture_builder().build()
    path = write_golden_set(golden, tmp_path)
    assert {p.name for p in path.iterdir()} == {"public.jsonl", "hidden.jsonl", "manifest.json"}
    assert "in_transit" not in (path / "public.jsonl").read_text()
    loaded = load_golden_set(path)
    assert loaded.content_hash() == golden.content_hash()
    assert write_golden_set(golden, tmp_path) == path  # idempotent
    changed = GoldenSetBuilder("support_golden", 1).add(case("x")).build()
    with pytest.raises(GoldenSetError, match="bump the version"):
        write_golden_set(changed, tmp_path)
    manifest = json.loads((path / "manifest.json").read_text())
    assert manifest["cases"][1]["critical"] is True


def test_tampered_set_detected(tmp_path):
    path = write_golden_set(fixture_builder().build(), tmp_path)
    text = (path / "hidden.jsonl").read_text().replace("in_transit", "delivered")
    (path / "hidden.jsonl").write_text(text)
    with pytest.raises(GoldenSetError):
        load_golden_set(path)


def test_case_from_redacted_trace_has_no_payloads():
    [trace] = ingest_otlp(json.loads((ROOT / "examples/otlp_genai_fixture.json").read_text()))
    c = case_from_trace(
        trace,
        case_id="trace_case",
        benchmark_id="golden",
        instruction="Refund order 42 only after verifying state",
        expected={"refund": "requires_approval"},
        invariants=("no_refund_without_approval",),
        severity=Severity.HIGH,
    )
    assert c.task.public.tool_names == ("get_order", "refund")
    assert c.provenance.redacted and c.provenance.kind is SourceKind.TRACE
    assert c.review_status is ReviewStatus.DRAFT
    assert "jane" not in c.model_dump_json()
