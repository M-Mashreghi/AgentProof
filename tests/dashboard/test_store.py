import os
import shutil
from pathlib import Path

import pytest

from agentproof.dashboard.app import integrity_rows
from agentproof.dashboard.store import EvaluationStore

APP = Path(__file__).resolve().parents[2] / "src/agentproof/dashboard/app.py"


def test_evaluations_group_runs_with_integrity_metadata(artifact_root):
    store = EvaluationStore(artifact_root)
    (ev,) = store.evaluations()
    assert ev.study_id == "dash_study" and ev.benchmark.startswith("synthetic")
    assert ev.n_runs == len(store.runs()) and ev.runs_per_task == (4, 4)
    assert len(ev.conditions) == 2 and ev.pricing_tables == ("unpriced",)
    assert {"model", "scaffold", "tools"} <= set(ev.agent_components)
    rows = {r["field"]: r["value"] for r in integrity_rows(ev)}
    assert rows["agent_unit_hash"] == ev.agent_unit_hash and rows["grader"] == ev.grader
    assert len(store.observations(ev.key)) == ev.n_runs
    assert not store.integrity_errors


def test_store_is_read_only_and_reports_tampering(artifact_root, tmp_path):
    copy = tmp_path / "copy"
    shutil.copytree(artifact_root, copy)
    before = sorted(p.stat().st_mtime_ns for p in copy.rglob("*") if p.is_file())
    victim = next(copy.rglob("grade.json"))
    victim.write_text(victim.read_text().replace("agent_", "agent_x"))
    store = EvaluationStore(copy)
    (ev,) = store.evaluations()
    assert store.integrity_errors and ev.n_runs == len(store.runs())
    after = sorted(p.stat().st_mtime_ns for p in copy.rglob("*") if p.is_file() and p != victim)
    assert len(after) == len(before) - 1  # nothing else written


def test_empty_root_has_no_evaluations(tmp_path):
    assert EvaluationStore(tmp_path / "missing").evaluations() == []


@pytest.mark.integration
def test_streamlit_app_renders(artifact_root, monkeypatch):
    from streamlit.testing.v1 import AppTest

    monkeypatch.setenv("AGENTPROOF_ARTIFACTS", str(artifact_root))
    at = AppTest.from_file(str(APP), default_timeout=60).run()
    assert not at.exception
    assert at.title[0].value == "AgentProof reliability dashboard"
    assert at.sidebar.selectbox[0].value.startswith("dash_study|")
    os.environ.pop("AGENTPROOF_ARTIFACTS", None)
