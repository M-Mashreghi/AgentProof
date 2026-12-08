"""Secrets / benchmark-privacy / portfolio release audit (Task 8.12).

Scans the *tracked* files of the repository (``git ls-files``) and reports
findings with a severity: ``block`` (must be fixed before a public release)
or ``warn`` (needs a human look). Checks:

* **secrets** — credential shapes from ``dashboard.redact.SECRET_PATTERNS``;
  a line may opt out only with ``release-audit: allow-fake-secret`` (for
  intentionally fake test fixtures);
* **hidden answers** — agent-visible task sources of benchmark configs carry
  no gold keys, and gated datasets (``requirements.external_dataset``) are not
  committed;
* **private data** — nothing tracked under ``private_benchmarks/``,
  ``private_traces/``, ``data/runs/``, ``data/demo/`` or ``.env`` files;
  committed trace fixtures must be declared synthetic;
* **licenses** — a repository ``LICENSE`` file must exist (the owner chooses
  it; the audit never invents one) and ``pyproject.toml`` should name it;
* **measured claims** — percentage claims in README/doc prose (outside code
  blocks) must be marked illustrative or cite a report;
* **screenshots** — every tracked image must be listed with provenance in
  ``docs/SCREENSHOTS.md``;
* **release hygiene** — package and pyproject versions agree.
"""

from __future__ import annotations

import json
import re
import subprocess
import tomllib
from pathlib import Path
from typing import Any

import yaml

from agentproof import __version__
from agentproof.dashboard.redact import SECRET_PATTERNS
from agentproof.domain.base import DomainModel
from agentproof.domain.benchmark import find_gold_keys

ALLOW_MARK = "release-audit: allow-fake-secret"
PRIVATE_PREFIXES = ("private_benchmarks/", "private_traces/", "data/runs/", "data/demo/")
TEXT_SUFFIXES = {".py", ".md", ".yaml", ".yml", ".json", ".jsonl", ".toml", ".txt", ".sh", ".cfg"}
IMAGE_SUFFIXES = {".png", ".jpg", ".jpeg", ".gif", ".webp"}
CLAIM = re.compile(r"\b\d+(?:\.\d+)?\s?%")
CLAIM_OK = re.compile(
    r"(?i)illustrative|example|e\.g\.|threshold|<=|>=|percentage points|measured:|reports/"
)


class Finding(DomainModel):
    check: str
    severity: str  # block | warn
    path: str
    line: int | None = None
    detail: str


class ReleaseAudit(DomainModel):
    version: str
    files_scanned: int
    findings: tuple[Finding, ...]

    @property
    def blocking(self) -> tuple[Finding, ...]:
        return tuple(f for f in self.findings if f.severity == "block")

    @property
    def passed(self) -> bool:
        return not self.blocking


def tracked_files(root: Path) -> list[str]:
    try:
        out = subprocess.run(
            ["git", "ls-files"], cwd=root, capture_output=True, text=True, check=True
        )
        return sorted(line for line in out.stdout.splitlines() if line)
    except (OSError, subprocess.CalledProcessError):
        return sorted(
            p.relative_to(root).as_posix()
            for p in root.rglob("*")
            if p.is_file() and ".git" not in p.parts
        )


def _secrets(root: Path, files: list[str]) -> list[Finding]:
    out = []
    for rel in files:
        path = root / rel
        if path.suffix not in TEXT_SUFFIXES or not path.is_file():
            continue
        for lineno, line in enumerate(
            path.read_text(encoding="utf-8", errors="replace").splitlines(), 1
        ):
            if ALLOW_MARK in line:
                continue
            for name, pattern in SECRET_PATTERNS:
                if pattern.search(line):
                    out.append(
                        Finding(
                            check="secrets",
                            severity="block",
                            path=rel,
                            line=lineno,
                            detail=f"possible {name}",
                        )
                    )
    return out


def _benchmarks(root: Path, files: list[str]) -> list[Finding]:
    out = []
    tracked = set(files)
    for rel in files:
        if not (rel.startswith("configs/benchmarks/") and rel.endswith((".yaml", ".yml"))):
            continue
        cfg = yaml.safe_load((root / rel).read_text(encoding="utf-8")) or {}
        source = cfg.get("task_source")
        if source and source in tracked and source.endswith(".jsonl"):
            for lineno, line in enumerate((root / source).read_text().splitlines(), 1):
                if line.strip() and find_gold_keys(json.loads(line)):
                    out.append(
                        Finding(
                            check="hidden_answers",
                            severity="block",
                            path=source,
                            line=lineno,
                            detail="gold keys in agent-visible task",
                        )
                    )
        gated = (cfg.get("requirements") or {}).get("external_dataset")
        if gated:
            for key in ("task_source", "grader_source"):
                if cfg.get(key) and cfg[key] in tracked:
                    out.append(
                        Finding(
                            check="hidden_answers",
                            severity="block",
                            path=cfg[key],
                            detail=f"gated dataset file committed ({rel})",
                        )
                    )
    return out


def _private(files: list[str]) -> list[Finding]:
    out = []
    for rel in files:
        name = rel.rsplit("/", 1)[-1]
        if rel.startswith(PRIVATE_PREFIXES) or name == ".env" or name.startswith(".env."):
            if name == ".env.example" or name == ".gitkeep":
                continue
            out.append(
                Finding(
                    check="private_data",
                    severity="block",
                    path=rel,
                    detail="private data or local secrets are tracked",
                )
            )
    return out


def _traces(root: Path, files: list[str]) -> list[Finding]:
    out = []
    for rel in files:
        if "trace" in rel.lower() and rel.endswith(".json") and rel.startswith("examples/"):
            text = (root / rel).read_text(encoding="utf-8").lower()
            declared = "fixture" in rel.lower() or "synthetic" in text or "fixture" in text
            if not declared:
                out.append(
                    Finding(
                        check="private_traces",
                        severity="block",
                        path=rel,
                        detail="trace file not declared synthetic",
                    )
                )
    return out


def _license(root: Path) -> list[Finding]:
    out = []
    if not any((root / n).exists() for n in ("LICENSE", "LICENSE.md", "LICENSE.txt", "COPYING")):
        out.append(
            Finding(
                check="license",
                severity="block",
                path="LICENSE",
                detail="no repository license; the owner must choose one",
            )
        )
    project = tomllib.loads((root / "pyproject.toml").read_text())["project"]
    if "license" not in project and "license-files" not in project:
        out.append(
            Finding(
                check="license",
                severity="warn",
                path="pyproject.toml",
                detail="project metadata names no license",
            )
        )
    return out


def _claims(root: Path, files: list[str]) -> list[Finding]:
    out = []
    for rel in files:
        if not (rel == "README.md" or (rel.startswith("docs/") and rel.endswith(".md"))):
            continue
        fenced = False
        for lineno, line in enumerate((root / rel).read_text(encoding="utf-8").splitlines(), 1):
            if line.lstrip().startswith("```"):
                fenced = not fenced
                continue
            if fenced or not CLAIM.search(line) or CLAIM_OK.search(line):
                continue
            out.append(
                Finding(
                    check="measured_claims",
                    severity="warn",
                    path=rel,
                    line=lineno,
                    detail="percentage claim without 'measured:' source or illustrative marker",
                )
            )
    return out


def _screenshots(root: Path, files: list[str]) -> list[Finding]:
    images = [f for f in files if Path(f).suffix.lower() in IMAGE_SUFFIXES]
    manifest = root / "docs/SCREENSHOTS.md"
    listed = manifest.read_text(encoding="utf-8") if manifest.exists() else ""
    return [
        Finding(
            check="screenshots",
            severity="block",
            path=img,
            detail="image not listed with provenance in docs/SCREENSHOTS.md",
        )
        for img in images
        if img not in listed
    ]


def _version(root: Path) -> list[Finding]:
    declared = tomllib.loads((root / "pyproject.toml").read_text())["project"]["version"]
    if declared != __version__:
        return [
            Finding(
                check="release_hygiene",
                severity="block",
                path="pyproject.toml",
                detail=f"pyproject {declared} != agentproof.__version__ {__version__}",
            )
        ]
    return []


def run_release_audit(root: Path) -> ReleaseAudit:
    files = tracked_files(root)
    findings: list[Finding] = []
    for check in (
        _secrets(root, files),
        _benchmarks(root, files),
        _private(files),
        _traces(root, files),
        _license(root),
        _claims(root, files),
        _screenshots(root, files),
        _version(root),
    ):
        findings += check
    return ReleaseAudit(version=__version__, files_scanned=len(files), findings=tuple(findings))


def summary(audit: ReleaseAudit) -> dict[str, Any]:
    return {
        "version": audit.version,
        "files_scanned": audit.files_scanned,
        "passed": audit.passed,
        "blocking": [f.model_dump() for f in audit.blocking],
        "warnings": [f.model_dump() for f in audit.findings if f.severity == "warn"],
    }
