from pathlib import Path

from agentproof.agents import DeterministicMockAgent, MockScript
from agentproof.benchmarks import SyntheticBenchmarkAdapter
from agentproof.evaluation.study import RepeatedRunStudy
from agentproof.grading.audit import audit_benchmark
from agentproof.reliability.calibration import calibration_report, confidence_pairs
from agentproof.reliability.observations import group_by_task
from agentproof.reliability.profile import profiles_by_task
from agentproof.reliability.summary import summarize
from agentproof.reporting.research import ResearchReportBuilder, observations_from_registry
from agentproof.runs import ArtifactRegistry, RunScheduler, SingleRunOrchestrator
from agentproof.statistics.bootstrap import bootstrap_tasks, success_rate
from agentproof.statistics.search_registry import SearchKind, SearchRegistry, Split
from agentproof.trajectories import ManualClock

ROOT = Path(__file__).resolve().parents[2]


def build_report(tmp_path):
    adapter = SyntheticBenchmarkAdapter(root=ROOT)
    registry = ArtifactRegistry(tmp_path / "artifacts")
    orch = SingleRunOrchestrator(adapter, registry, study_id="rr", clock_factory=ManualClock)
    study = RepeatedRunStudy(study_id="rr", task_ids=("t1", "t2"), runs_per_task=5, base_seed=2026)
    script = MockScript.from_file(ROOT / "examples/mock_agent_script.json")
    RunScheduler(orch, lambda: DeterministicMockAgent(script)).execute(study.requests())

    obs = observations_from_registry(registry, "rr")  # immutable, verified artifacts only
    key = obs[0].condition_key
    summary = summarize(profiles_by_task(obs, key, ks=(1, 3)), ks=(1, 3))
    groups = {t: [o.success for o in runs] for t, runs in group_by_task(obs).items()}
    search = SearchRegistry("rr")
    search.register(
        SearchKind.AGENT,
        "mock_v1",
        {"script": "v1"},
        split=Split.VALIDATION,
        metric="success",
        value=0.7,
    )
    search.select(SearchKind.AGENT, "mock_v1", selected_on=Split.VALIDATION)

    b = ResearchReportBuilder(
        "rr",
        {
            "benchmark": adapter.benchmark_metadata().comparability_key(),
            "plan_hash": study.plan_hash(),
        },
    )
    b.add_reliability(summary)
    b.add_uncertainty({"success_rate": bootstrap_tasks(groups, success_rate, n_boot=200)})
    b.add_cost(obs)
    b.add_calibration(calibration_report(confidence_pairs(obs), n_bins=5))
    b.add_audit(audit_benchmark(obs, metadata=adapter.benchmark_metadata()))
    b.add_search_disclosure(search.disclosure())
    return b.build()


def test_report_sections_are_separate_and_reproducible(tmp_path):
    report = build_report(tmp_path / "one")
    assert {
        "Capability",
        "Consistency",
        "Economics",
        "Uncertainty",
        "Cost",
        "Calibration",
        "Benchmark quality",
        "Search disclosure",
    } <= set(report.sections)
    assert not any("score" == t.table_id for t in report.tables)
    assert any("unknown" in lim for lim in report.limitations)
    assert any("verified-subset" in lim for lim in report.limitations)
    hashes = report.write(tmp_path / "out1")
    again = build_report(tmp_path / "two")
    assert again.report_hash() == report.report_hash()
    assert again.write(tmp_path / "out2") == hashes
    md = (tmp_path / "out1/report.md").read_text()
    assert "## Limitations" in md and "| metric | value |" in md
    assert (tmp_path / "out1/tables/cost.csv").read_text().startswith("measure,value")
    fig = {f.figure_id for f in report.figures}
    assert "reliability_diagram" in fig
