import json
from pathlib import Path

import pytest
from pydantic import ValidationError

from agentproof.config import load_research_study
from agentproof.evaluation import (
    Hypothesis,
    ProtocolBudget,
    ProtocolError,
    ProtocolRegistry,
    ResearchProtocol,
    StudyStatus,
)

ROOT = Path(__file__).resolve().parents[2]
H1 = Hypothesis(
    hypothesis_id="h1",
    statement="all-k is lower than pass@k",
    primary_metric="all_k",
    direction="less",
    alpha=0.05,
)


def _protocol(**kw):
    base = dict(
        study_id="s1",
        status=StudyStatus.CONFIRMATORY,
        hypotheses=(H1,),
        metrics=("pass_at_k", "all_k"),
        runs_per_task=5,
        budget=ProtocolBudget(max_cost_usd=0, max_wall_minutes=10),
    )
    base.update(kw)
    return ResearchProtocol(**base)


def test_confirmatory_requires_hypotheses_with_alpha():
    with pytest.raises(ValidationError, match="hypothesis"):
        _protocol(hypotheses=())
    with pytest.raises(ValidationError, match="alpha"):
        _protocol(hypotheses=(H1.model_copy(update={"alpha": None}),))
    assert _protocol(status=StudyStatus.EXPLORATORY, hypotheses=()).hypotheses == ()


def test_metrics_must_be_known_and_cover_hypotheses():
    with pytest.raises(ValidationError, match="unknown metrics"):
        _protocol(metrics=("vibes",))
    with pytest.raises(ValidationError, match="unregistered metric"):
        _protocol(metrics=("pass_at_k",))


def test_register_is_write_once(tmp_path):
    reg = ProtocolRegistry(tmp_path)
    stored = reg.register(_protocol())
    assert reg.register(_protocol()) == stored  # identical re-registration is a no-op
    with pytest.raises(ProtocolError, match="frozen"):
        reg.register(_protocol(runs_per_task=10))
    assert reg.get("s1") == stored


def test_amend_creates_linked_version(tmp_path):
    reg = ProtocolRegistry(tmp_path)
    v1 = reg.register(_protocol())
    v2 = reg.amend("s1", "budget increase approved", runs_per_task=8)
    assert (v2.version, v2.runs_per_task) == (2, 8)
    assert v2.previous_version_hash == v1.protocol_hash()
    assert reg.versions("s1") == [1, 2]
    assert reg.get("s1", 1) == v1


def test_amended_version_must_link_predecessor(tmp_path):
    reg = ProtocolRegistry(tmp_path)
    reg.register(_protocol())
    bad = _protocol(version=2, previous_version_hash="0" * 64, amendment_reason="x")
    with pytest.raises(ProtocolError, match="predecessor"):
        reg.register(bad)
    with pytest.raises(ValidationError, match="amended"):
        _protocol(version=2)


def test_tampering_is_detected(tmp_path):
    reg = ProtocolRegistry(tmp_path)
    reg.register(_protocol())
    path = tmp_path / "s1" / "v1.json"
    data = json.loads(path.read_text())
    data["protocol"]["runs_per_task"] = 1
    path.write_text(json.dumps(data))
    with pytest.raises(ProtocolError, match="modified"):
        reg.get("s1")


def test_confirmatory_analysis_cannot_add_metrics():
    p = _protocol()
    with pytest.raises(ProtocolError, match="unregistered"):
        p.check_analysis_metrics(["all_k", "brier"])
    exploratory = _protocol(status=StudyStatus.EXPLORATORY)
    assert exploratory.check_analysis_metrics(["all_k", "brier"]) == ["brier"]


def test_from_research_study_freezes_conditions_and_config_hashes():
    study = load_research_study(ROOT / "configs/research/robustness_study.yaml", root=ROOT)
    p = ResearchProtocol.from_research_study(
        study, status=StudyStatus.EXPLORATORY, metrics=("success_rate", "robustness_delta")
    )
    assert p.study_id == "robustness_study"
    assert "prompt_paraphrase" in p.perturbation_ids
    assert "timeout_once" in p.fault_ids
    assert set(p.config_hashes) >= {"research", "benchmark", "agent", "perturbation", "fault"}
    again = ResearchProtocol.from_research_study(
        study, status=StudyStatus.EXPLORATORY, metrics=("success_rate", "robustness_delta")
    )
    assert again.protocol_hash() == p.protocol_hash()
