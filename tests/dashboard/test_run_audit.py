import json
import shutil

import pytest

from agentproof.dashboard.store import EvaluationStore
from agentproof.dashboard.views.audit import run_audit
from agentproof.runs.artifacts import ArtifactError


def test_audit_exposes_every_hash_and_passes_checks(artifact_root):
    store = EvaluationStore(artifact_root)
    (ev,) = store.evaluations()
    run = next(r for r in store.runs(ev.key) if "f=baseline" not in r.condition_key)
    audit = run_audit(store, run)
    assert audit.consistent, [c for c in audit.checks if not c.passed]
    s = audit.sections
    assert s["identity"]["run_id"] == run.run_id and s["identity"]["fault_id"] != "baseline"
    assert len(s["identity"]["environment_hash"]) == 64
    assert set(s["agent"]["component_hashes"]) >= {"model", "scaffold", "tools", "reasoning"}
    assert s["request"]["faults"] and s["manifest"]["files"]
    assert s["grade"]["grader"].count("@") == 1 and s["cost"]["status"]
    assert len(s["trajectory"]["sha256"]) == 64 and s["trajectory"]["events"] > 0
    assert json.loads(audit.to_json())["artifact_id"] == run.artifact_id


def test_audit_is_deterministic(artifact_root):
    store = EvaluationStore(artifact_root)
    run = store.runs()[0]
    assert (
        run_audit(store, run).to_json() == run_audit(EvaluationStore(artifact_root), run).to_json()
    )


def test_tampered_artifacts_cannot_be_audited(artifact_root, tmp_path):
    copy = tmp_path / "c"
    shutil.copytree(artifact_root, copy)
    store = EvaluationStore(copy)
    run = store.runs()[0]
    path = copy / run.study_id / run.artifact_id / "cost.json"
    path.write_text(path.read_text().replace("0.0", "1.0"))
    with pytest.raises(ArtifactError):
        run_audit(store, run)
