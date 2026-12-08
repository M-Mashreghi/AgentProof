import pytest

from agentproof.reproduce import import_all, reproduce, strip_secrets

pytestmark = pytest.mark.integration


def test_clean_clone_pipeline_is_deterministic(tmp_path):
    env = {"OPENAI_API_KEY": "x", "GH_TOKEN": "y", "PATH": "/bin"}
    result = reproduce(runs=1, workdir=tmp_path, env=env)
    assert result["ok"], result
    assert result["secret_env_removed"] == ["GH_TOKEN", "OPENAI_API_KEY"]
    assert env == {"PATH": "/bin"}
    assert result["runs"] > 0 and not result["integrity_errors"]


def test_every_module_imports():
    modules = import_all()
    assert "agentproof.cli" in modules and "agentproof.dashboard.app" in modules
    assert strip_secrets({"A_SECRET": "1", "B": "2"}) == ["A_SECRET"]
