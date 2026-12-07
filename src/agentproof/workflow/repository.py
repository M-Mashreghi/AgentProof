"""Typed repository checks used by ``scripts/validate_project.py`` and CI.

These complement the script's file-level checks with checks that need the
package itself:

* every typed config under ``configs/<kind>/`` loads with the typed loader, and
  every research study resolves its references;
* configured task sources and grader sources agree: unique task ids, every
  agent-visible task has exactly one gold record with the same task version, and
  no gold record refers to an unknown task;
* the task ledger (``docs/TASKS.md``) and ``docs/PROJECT_PHASES_AND_TASKS.md``
  agree on which tasks are completed;
* recorded run artifacts (``reports/runs``) pass their integrity checks.

Each check returns a list of human-readable problems (empty when clean).
"""

from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any

import yaml

from agentproof.config import ConfigError, load_config, load_research_study
from agentproof.config.loader import DIRECTORY_KINDS
from agentproof.config.models import BenchmarkConfig, ConfigKind
from agentproof.runs.artifacts import ArtifactRegistry


def _read_records(path: Path) -> list[dict[str, Any]]:
    if path.suffix == ".jsonl":
        lines = path.read_text(encoding="utf-8").splitlines()
        return [json.loads(line) for line in lines if line.strip()]
    data = yaml.safe_load(path.read_text(encoding="utf-8"))
    if isinstance(data, dict) and "tasks" in data:
        data = data["tasks"]
    if not isinstance(data, list):
        raise ValueError(f"{path.name}: expected a list of task records")
    return [dict(item) for item in data]


def check_typed_configs(root: Path) -> list[str]:
    problems: list[str] = []
    for directory, kind in sorted(DIRECTORY_KINDS.items()):
        for path in sorted((root / "configs" / directory).glob("*.y*ml")):
            try:
                if kind is ConfigKind.RESEARCH:
                    load_research_study(path, root=root)
                else:
                    load_config(path, root=root)
            except ConfigError as exc:
                problems.append(str(exc))
    return problems


def check_task_gold_alignment(root: Path) -> list[str]:
    problems: list[str] = []
    for path in sorted((root / "configs" / "benchmarks").glob("*.y*ml")):
        try:
            cfg = load_config(path, root=root).config
        except ConfigError:
            continue  # reported by check_typed_configs
        assert isinstance(cfg, BenchmarkConfig)
        if not cfg.enabled or cfg.task_source is None or cfg.grader_source is None:
            continue
        label = path.relative_to(root).as_posix()
        try:
            tasks = _read_records(root / cfg.task_source)
            golds = _read_records(root / cfg.grader_source)
        except (ValueError, json.JSONDecodeError) as exc:
            problems.append(f"{label}: {exc}")
            continue
        task_versions: dict[str, Any] = {}
        for record in tasks:
            tid = record.get("task_id")
            if not tid:
                problems.append(f"{label}: task record without task_id")
            elif tid in task_versions:
                problems.append(f"{label}: duplicate task_id {tid!r} in task_source")
            else:
                task_versions[tid] = record.get("task_version")
        gold_versions: dict[str, Any] = {}
        for record in golds:
            tid = record.get("task_id")
            if tid in gold_versions:
                problems.append(f"{label}: duplicate gold record for {tid!r}")
            gold_versions[str(tid)] = record.get("task_version")
        for tid, version in task_versions.items():
            if tid not in gold_versions:
                problems.append(f"{label}: task {tid!r} has no gold record")
            elif gold_versions[tid] != version:
                problems.append(f"{label}: task {tid!r} version differs between task and gold")
        for tid in sorted(set(gold_versions) - set(task_versions)):
            problems.append(f"{label}: gold record {tid!r} has no agent-visible task")
    return problems


LEDGER_RE = re.compile(r"^- \[(?P<mark>[ x!-])\] \*\*Task (?P<id>\d+\.\d+)\*\*", re.MULTILINE)
PHASE_STATUS_RE = re.compile(
    r"^### Task (?P<id>\d+\.\d+):.*?^\*\*Status:\*\* `\[(?P<mark>[ x!-])\]`",
    re.MULTILINE | re.DOTALL,
)


def check_ledger_status(root: Path) -> list[str]:
    ledger = (root / "docs/TASKS.md").read_text(encoding="utf-8")
    phases = (root / "docs/PROJECT_PHASES_AND_TASKS.md").read_text(encoding="utf-8")
    ledger_marks = {m["id"]: m["mark"] for m in LEDGER_RE.finditer(ledger)}
    phase_marks = {m["id"]: m["mark"] for m in PHASE_STATUS_RE.finditer(phases)}
    return [
        f"task {tid}: TASKS.md [{ledger_marks.get(tid)}] vs PROJECT_PHASES [{mark}]"
        for tid, mark in phase_marks.items()
        if ledger_marks.get(tid) != mark
    ]


def check_run_artifacts(root: Path) -> list[str]:
    return ArtifactRegistry(root / "reports" / "runs").verify_all()


def run_repository_checks(root: Path) -> list[str]:
    problems: list[str] = []
    for check in (
        check_typed_configs,
        check_task_gold_alignment,
        check_ledger_status,
        check_run_artifacts,
    ):
        problems.extend(check(root))
    return problems
