import json
import shutil
from pathlib import Path

import pytest
import yaml
from typer.testing import CliRunner

from agentproof.cli import EXIT_INFRA, EXIT_INTEGRITY, app
from agentproof.dashboard.store import EvaluationStore
from agentproof.pipeline import PipelineError, agent_factory

pytestmark = pytest.mark.integration
runner = CliRunner()


def invoke(*args):
    return runner.invoke(app, list(args))


@pytest.fixture(scope="module")
def demo_dir(tmp_path_factory):
    out = tmp_path_factory.mktemp("demo")
    result = invoke("demo", "--out", str(out), "--runs", "2")
    assert result.exit_code == 0, result.output
    return out


def test_demo_produces_dashboard_ready_artifacts(demo_dir):
    store = EvaluationStore(demo_dir / "runs")
    studies = {e.study_id for e in store.evaluations()}
    assert studies == {"demo_eval", "demo_robustness", "demo_recovery"}
    assert not store.integrity_errors
    assert (demo_dir / "drift_registry.jsonl").exists()
    report = json.loads((demo_dir / "report/report.json").read_text())
    assert len(report["evaluations"]) == 3 and report["frontiers"]
    md = (demo_dir / "report/report.md").read_text()
    assert "no aggregate score" in md and "Robustness (matched pairs)" in md
    assert "### Recovery" in md


def test_demo_refuses_to_overwrite(demo_dir):
    result = invoke("demo", "--out", str(demo_dir), "--runs", "2")
    assert result.exit_code == EXIT_INFRA and "fresh --out" in result.output


def test_eval_reliability_and_report(tmp_path):
    out = tmp_path / "runs"
    r = invoke(
        "eval",
        "--out",
        str(out),
        "--study-id",
        "cli",
        "--runs",
        "2",
        "--fault",
        "timeout:calculator",
    )
    assert r.exit_code == 0, r.output
    assert json.loads(r.output)["runs_written"] == 8
    rel = invoke("reliability", "--out", str(out), "--study-id", "cli")
    assert rel.exit_code == 0
    metrics = json.loads(rel.output)
    ((_, by_condition),) = metrics.items()
    assert len(by_condition) == 2
    assert all(m["dimension"] for rows in by_condition.values() for m in rows)
    rep = invoke("report", "--out", str(out), "--report-dir", str(tmp_path / "rep"))
    assert rep.exit_code == 0 and (tmp_path / "rep/report.md").exists()


def test_config_errors_exit_3(tmp_path):
    bad = invoke("eval", "--benchmark", "configs/benchmarks/missing.yaml", "--out", str(tmp_path))
    assert bad.exit_code == EXIT_INFRA
    fault = invoke("eval", "--out", str(tmp_path), "--fault", "solar_flare")
    assert fault.exit_code == EXIT_INFRA and "unknown fault kind" in fault.output
    policy = invoke("recovery", "--out", str(tmp_path), "--policy", "pray")
    assert policy.exit_code == EXIT_INFRA


def test_live_providers_are_refused(tmp_path):
    root = Path(__file__).resolve().parents[2]
    cfg = yaml.safe_load((root / "configs/agents/example_agent.yaml").read_text())
    cfg["model"]["provider"] = "some_live_provider"
    (tmp_path / "configs/agents").mkdir(parents=True)
    (tmp_path / "configs/agents/live.yaml").write_text(yaml.safe_dump(cfg))
    (tmp_path / "examples").mkdir()
    shutil.copy(root / "examples/mock_agent_script.json", tmp_path / "examples")
    shutil.copy(root / "examples/tool_schema.json", tmp_path / "examples")
    with pytest.raises(PipelineError, match="API-free"):
        agent_factory("configs/agents/live.yaml", "examples/mock_agent_script.json", root=tmp_path)
    outside = invoke("eval", "--out", str(tmp_path / "o"), "--agent", "/nonexistent/agent.yaml")
    assert outside.exit_code == EXIT_INFRA


def test_tampered_artifacts_exit_4(tmp_path):
    out = tmp_path / "runs"
    assert invoke("eval", "--out", str(out), "--study-id", "t", "--runs", "1").exit_code == 0
    victim = next(out.rglob("grade.json"))
    victim.write_text(victim.read_text().replace("agent_success", "agent_failure"))
    r = invoke("report", "--out", str(out), "--report-dir", str(tmp_path / "rep"))
    assert r.exit_code == EXIT_INTEGRITY
