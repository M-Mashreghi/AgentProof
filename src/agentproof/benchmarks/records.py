"""Load agent-visible task records and hidden grader records from separate files."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import yaml
from pydantic import ValidationError

from agentproof.benchmarks.base import AdapterError
from agentproof.domain.benchmark import (
    GOLD_KEYS,
    HiddenGraderState,
    HiddenStateLeakError,
    PublicTaskContext,
    TaskRef,
)

PUBLIC_RESERVED = {"task_id", "task_version", "instruction", "inputs", "tools", "split"}


def read_records(path: Path) -> list[dict[str, Any]]:
    """Records from a ``.jsonl`` file or a ``.yaml``/``.yml`` list (or ``{tasks: [...]}``)."""
    if not path.exists():
        raise AdapterError(f"record file not found: {path}")
    try:
        if path.suffix == ".jsonl":
            lines = path.read_text(encoding="utf-8").splitlines()
            records: Any = [json.loads(line) for line in lines if line.strip()]
        elif path.suffix in (".yaml", ".yml"):
            records = yaml.safe_load(path.read_text(encoding="utf-8"))
            if isinstance(records, dict) and "tasks" in records:
                records = records["tasks"]
        else:
            raise AdapterError(f"unsupported record format {path.suffix!r}: {path.name}")
    except (json.JSONDecodeError, yaml.YAMLError) as exc:
        raise AdapterError(f"cannot parse {path.name}: {exc}") from exc
    if not isinstance(records, list) or not all(isinstance(r, dict) for r in records):
        raise AdapterError(f"{path.name}: expected a list of mapping records")
    return records


def _task_id(record: dict[str, Any], source: str) -> str:
    tid = record.get("task_id")
    if not isinstance(tid, str) or not tid:
        raise AdapterError(f"{source}: record without string task_id")
    return tid


def build_public_tasks(
    records: list[dict[str, Any]], benchmark_id: str, benchmark_version: int, source: str
) -> dict[str, tuple[PublicTaskContext, str]]:
    """Public contexts keyed by task id, each with its split."""
    tasks: dict[str, tuple[PublicTaskContext, str]] = {}
    for record in records:
        tid = _task_id(record, source)
        if tid in tasks:
            raise AdapterError(f"{source}: duplicate task_id {tid!r}")
        leaked = sorted(GOLD_KEYS & set(record))
        if leaked:
            raise HiddenStateLeakError(f"{source}: task {tid!r} contains grader-only {leaked}")
        ref = TaskRef(
            benchmark_id=benchmark_id,
            benchmark_version=benchmark_version,
            task_id=tid,
            task_version=int(record.get("task_version", 1)),
        )
        metadata = {k: v for k, v in record.items() if k not in PUBLIC_RESERVED}
        try:
            context = PublicTaskContext(
                ref=ref,
                instruction=str(record.get("instruction", "")),
                inputs=dict(record.get("inputs", {})),
                tool_names=tuple(record.get("tools", ())),
                metadata=metadata,
            )
        except ValidationError as exc:
            raise AdapterError(f"{source}: invalid task {tid!r}: {exc}") from exc
        tasks[tid] = (context, str(record.get("split", "default")))
    return tasks


def build_hidden_states(
    records: list[dict[str, Any]], public: dict[str, tuple[PublicTaskContext, str]], source: str
) -> dict[str, HiddenGraderState]:
    hidden: dict[str, HiddenGraderState] = {}
    for record in records:
        tid = _task_id(record, source)
        if tid in hidden:
            raise AdapterError(f"{source}: duplicate gold record for {tid!r}")
        if tid not in public:
            raise AdapterError(f"{source}: gold record {tid!r} has no agent-visible task")
        ref = public[tid][0].ref
        version = int(record.get("task_version", 1))
        if version != ref.task_version:
            raise AdapterError(f"{source}: task {tid!r} version {version} != {ref.task_version}")
        expected = record.get("expected")
        if not isinstance(expected, dict):
            raise AdapterError(f"{source}: gold record {tid!r} needs an 'expected' mapping")
        hidden[tid] = HiddenGraderState(
            ref=ref, expected=expected, grader_config=dict(record.get("grader_config", {}))
        )
    missing = sorted(set(public) - set(hidden))
    if missing:
        raise AdapterError(f"{source}: tasks without gold records: {missing}")
    return hidden
