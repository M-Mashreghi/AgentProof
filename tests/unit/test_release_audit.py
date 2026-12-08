import subprocess
from pathlib import Path

from typer.testing import CliRunner

from agentproof import __version__
from agentproof.cli import app
from agentproof.release_audit import run_release_audit

FAKE_KEY = "sk-" + "Z9y8X7w6V5u4T3s2R1q0"


def make_repo(tmp_path: Path, *, license_file: bool = True) -> Path:
    repo = tmp_path / "repo"
    (repo / "configs/benchmarks").mkdir(parents=True)
    (repo / "examples").mkdir()
    (repo / "docs").mkdir()
    (repo / "pyproject.toml").write_text(
        f'[project]\nname = "x"\nversion = "{__version__}"\nlicense = "Apache-2.0"\n'
    )
    if license_file:
        (repo / "LICENSE").write_text("license text chosen by owner\n")
    (repo / "README.md").write_text("Illustrative: 80% success.\n```\npass rate 90%\n```\n")
    (repo / "examples/tasks.jsonl").write_text('{"task_id": "t1", "prompt": "add"}\n')
    (repo / "configs/benchmarks/b.yaml").write_text("task_source: examples/tasks.jsonl\n")
    subprocess.run(["git", "init", "-q"], cwd=repo, check=True)
    return repo


def track(repo: Path) -> None:
    subprocess.run(["git", "add", "-A"], cwd=repo, check=True)


def checks(repo: Path) -> set[tuple[str, str]]:
    track(repo)
    return {(f.check, f.severity) for f in run_release_audit(repo).findings}


def test_clean_repo_passes(tmp_path):
    repo = make_repo(tmp_path)
    track(repo)
    audit = run_release_audit(repo)
    assert audit.passed and audit.findings == ()


def test_secret_blocks_unless_marked_fake(tmp_path):
    repo = make_repo(tmp_path)
    (repo / "conf.py").write_text(f'KEY = "{FAKE_KEY}"\n')
    assert ("secrets", "block") in checks(repo)
    (repo / "conf.py").write_text(f'KEY = "{FAKE_KEY}"  # release-audit: allow-fake-secret\n')
    assert ("secrets", "block") not in checks(repo)


def test_untracked_files_are_ignored(tmp_path):
    repo = make_repo(tmp_path)
    track(repo)
    (repo / "local.py").write_text(f'KEY = "{FAKE_KEY}"\n')
    assert run_release_audit(repo).passed


def test_gold_keys_in_task_source_block(tmp_path):
    repo = make_repo(tmp_path)
    (repo / "examples/tasks.jsonl").write_text('{"task_id": "t1", "gold_answer": 3}\n')
    assert ("hidden_answers", "block") in checks(repo)


def test_gated_dataset_files_block(tmp_path):
    repo = make_repo(tmp_path)
    (repo / "configs/benchmarks/g.yaml").write_text(
        "task_source: examples/gaia.jsonl\nrequirements:\n  external_dataset: true\n"
    )
    (repo / "examples/gaia.jsonl").write_text('{"task_id": "g"}\n')
    assert ("hidden_answers", "block") in checks(repo)


def test_private_paths_and_env_block(tmp_path):
    repo = make_repo(tmp_path)
    (repo / "private_traces").mkdir()
    (repo / "private_traces/t.json").write_text("{}")
    (repo / ".env").write_text("X=1\n")
    (repo / ".env.example").write_text("X=\n")
    track(repo)
    paths = {f.path for f in run_release_audit(repo).blocking}
    assert paths == {"private_traces/t.json", ".env"}


def test_undeclared_trace_blocks(tmp_path):
    repo = make_repo(tmp_path)
    (repo / "examples/prod_trace.json").write_text('{"resourceSpans": []}')
    assert ("private_traces", "block") in checks(repo)
    (repo / "examples/prod_trace.json").write_text('{"note": "synthetic", "resourceSpans": []}')
    assert ("private_traces", "block") not in checks(repo)


def test_missing_license_blocks_and_is_never_invented(tmp_path):
    repo = make_repo(tmp_path, license_file=False)
    assert ("license", "block") in checks(repo)
    assert not (repo / "LICENSE").exists()


def test_unmarked_percentage_claim_warns(tmp_path):
    repo = make_repo(tmp_path)
    (repo / "docs/results.md").write_text("Our agent reaches 97% reliability.\n")
    (repo / "docs/ok.md").write_text("measured: 61% (reports/report.json)\n")
    track(repo)
    found = [(f.check, f.path) for f in run_release_audit(repo).findings]
    assert found == [("measured_claims", "docs/results.md")]
    assert run_release_audit(repo).passed  # warnings do not block


def test_screenshots_need_manifest(tmp_path):
    repo = make_repo(tmp_path)
    (repo / "docs/shot.png").write_bytes(b"\x89PNG")
    assert ("screenshots", "block") in checks(repo)
    (repo / "docs/SCREENSHOTS.md").write_text("| docs/shot.png | agentproof demo | no |\n")
    assert ("screenshots", "block") not in checks(repo)


def test_version_mismatch_blocks(tmp_path):
    repo = make_repo(tmp_path)
    (repo / "pyproject.toml").write_text('[project]\nname = "x"\nversion = "9.9.9"\n')
    assert ("release_hygiene", "block") in checks(repo)


def test_cli_exit_codes(tmp_path):
    repo = make_repo(tmp_path)
    track(repo)
    runner = CliRunner()
    assert runner.invoke(app, ["release-audit", "--root", str(repo)]).exit_code == 0
    (repo / "LICENSE").unlink()
    track(repo)
    result = runner.invoke(app, ["release-audit", "--root", str(repo)])
    assert result.exit_code == 4 and '"license"' in result.output


def test_repository_has_only_owner_decisions_left():
    root = Path(__file__).resolve().parents[2]
    blocking = {(f.check, f.path) for f in run_release_audit(root).blocking}
    assert blocking <= {("license", "LICENSE")}
