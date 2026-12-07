import json
import os
import stat
from datetime import UTC, datetime

import pytest

from agentproof.domain import CostUsage
from agentproof.runs import ArtifactError, ArtifactRegistry

T0 = datetime(2026, 1, 1, tzinfo=UTC)


def _write(reg, run_id="run_1"):
    return reg.write_run(
        "study",
        run_id,
        {"identity": {"run_id": run_id}, "cost": CostUsage(run_id=run_id)},
        code_commit="abc123",
        created_at=T0,
    )


def _make_writable(path):
    os.chmod(path, stat.S_IRUSR | stat.S_IWUSR)


def test_write_and_load_round_trip(tmp_path):
    reg = ArtifactRegistry(tmp_path)
    manifest = _write(reg)
    assert set(manifest.files) == {"identity.json", "cost.json"}
    loaded = reg.load("study", "run_1")
    assert loaded["identity"] == {"run_id": "run_1"}
    assert CostUsage.model_validate(loaded["cost"]).run_id == "run_1"
    assert reg.list_runs("study") == ["run_1"]
    assert reg.verify_all() == []


def test_layout_is_deterministic(tmp_path):
    a, b = ArtifactRegistry(tmp_path / "a"), ArtifactRegistry(tmp_path / "b")
    assert _write(a).manifest_hash() == _write(b).manifest_hash()


def test_runs_are_write_once(tmp_path):
    reg = ArtifactRegistry(tmp_path)
    _write(reg)
    with pytest.raises(ArtifactError, match="immutable"):
        _write(reg)


def test_files_are_read_only(tmp_path):
    reg = ArtifactRegistry(tmp_path)
    _write(reg)
    mode = (reg.run_dir("study", "run_1") / "cost.json").stat().st_mode
    assert not mode & stat.S_IWUSR


def test_modification_is_detected(tmp_path):
    reg = ArtifactRegistry(tmp_path)
    _write(reg)
    path = reg.run_dir("study", "run_1") / "identity.json"
    _make_writable(path)
    path.write_text(json.dumps({"run_id": "forged"}))
    with pytest.raises(ArtifactError, match="modified"):
        reg.load("study", "run_1")
    assert reg.verify_all()


def test_added_or_removed_files_are_detected(tmp_path):
    reg = ArtifactRegistry(tmp_path)
    _write(reg)
    folder = reg.run_dir("study", "run_1")
    (folder / "extra.json").write_text("{}")
    with pytest.raises(ArtifactError, match="extra"):
        reg.load("study", "run_1")


def test_invalid_names_and_empty_runs_rejected(tmp_path):
    reg = ArtifactRegistry(tmp_path)
    with pytest.raises(ArtifactError):
        reg.write_run("study", "r", {})
    with pytest.raises(ArtifactError, match="invalid"):
        reg.write_run("study", "r", {"../x": {}})
    with pytest.raises(ArtifactError, match="invalid"):
        reg.write_run("study", "r", {"manifest": {}})
    assert not reg.run_dir("study", "r").exists()


def test_missing_run(tmp_path):
    with pytest.raises(ArtifactError, match="not found"):
        ArtifactRegistry(tmp_path).load("study", "nope")
