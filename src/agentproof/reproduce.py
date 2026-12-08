"""Clean-clone reproduction check (Task 8.11).

Used by CI and runnable locally (``python -m agentproof.reproduce``):

1. **import smoke** — every ``agentproof`` module imports (no import-time
   network or API access);
2. **API-free** — provider API-key variables are removed from the
   environment before the pipeline runs;
3. **deterministic fixture pipeline** — the synthetic demo runs twice into
   separate directories; every artifact (study, run id, per-file sha256) and
   the report must be identical across the two runs;
4. **artifact integrity** — every stored run re-verifies.
"""

from __future__ import annotations

import importlib
import json
import os
import pkgutil
import sys
import tempfile
from collections.abc import MutableMapping
from pathlib import Path
from typing import Any

import agentproof
from agentproof.domain.base import sha256_hex
from agentproof.runs.artifacts import ArtifactRegistry

SECRET_ENV_SUFFIXES = ("_API_KEY", "_TOKEN", "_SECRET")


def import_all() -> list[str]:
    names = []
    for info in pkgutil.walk_packages(agentproof.__path__, "agentproof."):
        importlib.import_module(info.name)
        names.append(info.name)
    return sorted(names)


def strip_secrets(env: MutableMapping[str, str]) -> list[str]:
    removed = sorted(k for k in env if k.endswith(SECRET_ENV_SUFFIXES))
    for key in removed:
        del env[key]
    return removed


def artifact_fingerprint(root: Path) -> dict[str, dict[str, str]]:
    registry = ArtifactRegistry(root)
    out: dict[str, dict[str, str]] = {}
    for study in sorted(p.name for p in root.iterdir() if p.is_dir()):
        for run in registry.list_runs(study):
            manifest = registry.load_manifest(study, run)
            out[f"{study}/{run}"] = dict(sorted(manifest.files.items()))
    return out


def _normalized_report(path: Path, base: Path) -> Any:
    text = path.read_text(encoding="utf-8").replace(str(base), "<OUT>")
    return json.loads(text)


def reproduce(
    runs: int = 2,
    workdir: Path | None = None,
    env: MutableMapping[str, str] | None = None,
) -> dict[str, Any]:
    from agentproof.pipeline import run_demo

    removed = strip_secrets(os.environ if env is None else env)
    modules = import_all()
    with tempfile.TemporaryDirectory(dir=workdir) as tmp:
        a, b = Path(tmp) / "a", Path(tmp) / "b"
        run_demo(a, runs=runs)
        run_demo(b, runs=runs)
        fa, fb = artifact_fingerprint(a / "runs"), artifact_fingerprint(b / "runs")
        ra = _normalized_report(a / "report/report.json", a)
        rb = _normalized_report(b / "report/report.json", b)
        integrity = ArtifactRegistry(a / "runs").verify_all()
        drift_equal = (a / "drift_registry.jsonl").read_text() == (
            b / "drift_registry.jsonl"
        ).read_text()
    differing = sorted(k for k in set(fa) | set(fb) if fa.get(k) != fb.get(k))
    result = {
        "modules_imported": len(modules),
        "secret_env_removed": removed,
        "runs": len(fa),
        "artifacts_identical": not differing,
        "differing_runs": differing[:10],
        "report_identical": ra == rb,
        "report_sha256": sha256_hex(ra),
        "drift_registry_identical": drift_equal,
        "integrity_errors": integrity,
    }
    result["ok"] = bool(
        result["artifacts_identical"]
        and result["report_identical"]
        and drift_equal
        and not integrity
        and fa
    )
    return result


def main() -> int:
    result = reproduce()
    print(json.dumps(result, indent=2, sort_keys=True))
    return 0 if result["ok"] else 1


if __name__ == "__main__":  # pragma: no cover
    sys.exit(main())
