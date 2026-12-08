"""Deterministic multi-run regression fixture (Task 3.12).

``fixture_snapshot`` reduces a deterministic study (synthetic benchmark +
seeded mock agent + manual clock) to a JSON-stable snapshot: run ids, per-run
outcomes and action sequences (as hashes), and the benchmark summary values
rounded to 10 decimals. ``diff_snapshots`` lists every difference, so CI fails
with an explanation whenever repeated-run reliability drifts without an
intentional fixture update (``scripts/update_multirun_fixture.py``).
"""

from __future__ import annotations

from typing import Any

from agentproof.domain.base import sha256_hex
from agentproof.reliability.observations import RunObservation
from agentproof.reliability.profile import profiles_by_task
from agentproof.reliability.summary import summarize
from agentproof.trajectories.vocabulary import action_sequence

FIXTURE_VERSION = 1


def _round(value: float | None) -> float | None:
    return None if value is None else round(value, 10)


def fixture_snapshot(observations: list[RunObservation]) -> dict[str, Any]:
    runs = sorted(observations, key=lambda o: (o.task_id, o.condition_key, o.repeat_index))
    conditions = sorted({o.condition_key for o in runs})
    summaries = {}
    for key in conditions:
        summary = summarize(profiles_by_task(runs, key))
        summaries[key] = {name: _round(agg.value) for name, agg in sorted(summary.metrics.items())}
    per_run = [
        {
            "task_id": o.task_id,
            "condition": o.condition_key,
            "repeat": o.repeat_index,
            "run_id": o.run_id,
            "outcome": o.outcome.value,
            "output_hash": sha256_hex(o.final_output),
            "actions_hash": sha256_hex(action_sequence(o.trajectory) if o.trajectory else []),
        }
        for o in runs
    ]
    return {
        "fixture_version": FIXTURE_VERSION,
        "n_runs": len(runs),
        "runs_hash": sha256_hex(per_run),
        "runs": per_run,
        "summaries": summaries,
    }


def diff_snapshots(expected: dict[str, Any], actual: dict[str, Any]) -> list[str]:
    diffs: list[str] = []

    def walk(a: Any, b: Any, path: str) -> None:
        if isinstance(a, dict) and isinstance(b, dict):
            for key in sorted(set(a) | set(b)):
                if key not in a or key not in b:
                    diffs.append(f"{path}.{key}: missing on one side")
                else:
                    walk(a[key], b[key], f"{path}.{key}")
        elif isinstance(a, list) and isinstance(b, list) and len(a) == len(b):
            for i, (x, y) in enumerate(zip(a, b, strict=True)):
                walk(x, y, f"{path}[{i}]")
        elif a != b:
            diffs.append(f"{path}: expected {a!r}, got {b!r}")

    walk(expected, actual, "")
    return diffs
