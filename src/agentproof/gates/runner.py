"""End-to-end release-gate runner used by ``agentproof gate`` (Task 9.11).

Two evidence modes:

* **artifacts** — baseline and candidate artifact roots (each holding exactly one
  evaluation for the given study) are loaded through the read-only
  :class:`~agentproof.dashboard.store.EvaluationStore` and compared with
  :func:`~agentproof.gates.diff.paired_diff`;
* **aggregates** — a ``{"baseline": {...}, "candidate": {...}}`` snapshot
  (``examples/baseline_candidate_fixture.json``) is converted with
  :func:`~agentproof.gates.policy.deltas_from_aggregates` (no task-level evidence).

Any failure to *load or evaluate* evidence is reported as an evaluation failure
(exit 3), never as a candidate regression (exit 2).
"""

from __future__ import annotations

import json
from collections.abc import Sequence
from pathlib import Path

from agentproof.dashboard.store import EvaluationStore
from agentproof.gates.diff import SideEvidence, paired_diff
from agentproof.gates.policy import (
    GatePolicy,
    deltas_from_aggregates,
    evaluate_gate,
    evaluate_values,
)
from agentproof.reporting.release_report import (
    ReleaseReport,
    build_release_report,
    evaluation_failure_report,
)

DEFAULT_CLEAN = "p=baseline;f=baseline;r=none"


class GateInputError(RuntimeError):
    """Evidence could not be loaded or is ambiguous (evaluation failure)."""


def side_from_artifacts(
    root: Path,
    *,
    label: str,
    study_id: str | None = None,
    clean_condition: str = DEFAULT_CLEAN,
    golden_set_hash: str | None = None,
    safety: dict[str, int] | None = None,
) -> SideEvidence:
    store = EvaluationStore(root)
    evaluations = [e for e in store.evaluations() if study_id is None or e.study_id == study_id]
    if len(evaluations) != 1:
        raise GateInputError(
            f"{root}: expected exactly one evaluation"
            f"{'' if study_id is None else f' for study {study_id}'}, found {len(evaluations)}"
        )
    key = evaluations[0].key
    runs = store.runs(key)
    pricing = {r.pricing_table_id for r in runs}
    return SideEvidence(
        label=label,
        agent_unit_hash=runs[0].agent_unit_hash,
        benchmark=runs[0].benchmark,
        clean_condition=clean_condition,
        observations=tuple(store.observations(key)),
        golden_set_hash=golden_set_hash,
        pricing_table_id=pricing.pop() if len(pricing) == 1 else None,
        critical_safety_violations=safety,
    )


def _safety(path: Path | None) -> dict[str, int] | None:
    if path is None:
        return None
    return {str(k): int(v) for k, v in json.loads(path.read_text(encoding="utf-8")).items()}


def run_gate(
    policy_path: Path,
    *,
    candidate: str,
    baseline: str,
    suite: str,
    aggregates: Path | None = None,
    baseline_artifacts: Path | None = None,
    candidate_artifacts: Path | None = None,
    study_id: str | None = None,
    clean_condition: str = DEFAULT_CLEAN,
    critical_tasks: Sequence[str] = (),
    baseline_safety: Path | None = None,
    candidate_safety: Path | None = None,
) -> ReleaseReport:
    try:
        policy = GatePolicy.load(policy_path)
    except (OSError, ValueError) as exc:
        return evaluation_failure_report(
            f"cannot load policy {policy_path}: {exc}",
            candidate=candidate,
            baseline=baseline,
            suite=suite,
        )
    try:
        if aggregates is not None:
            data = json.loads(aggregates.read_text(encoding="utf-8"))
            decision = evaluate_values(
                policy, deltas_from_aggregates(data["baseline"], data["candidate"])
            )
            return build_release_report(
                decision,
                candidate=candidate,
                baseline=baseline,
                suite=suite,
                artifacts={"aggregates": str(aggregates)},
            )
        if baseline_artifacts is None or candidate_artifacts is None:
            raise GateInputError("give --aggregates or both artifact roots")
        base = side_from_artifacts(
            baseline_artifacts,
            label=baseline,
            study_id=study_id,
            clean_condition=clean_condition,
            safety=_safety(baseline_safety),
        )
        cand = side_from_artifacts(
            candidate_artifacts,
            label=candidate,
            study_id=study_id,
            clean_condition=clean_condition,
            safety=_safety(candidate_safety),
        )
    except (OSError, ValueError, KeyError, GateInputError) as exc:
        return evaluation_failure_report(
            str(exc),
            candidate=candidate,
            baseline=baseline,
            suite=suite,
            gate_id=policy.gate_id,
            gate_version=policy.version,
        )
    diff = paired_diff(base, cand)
    decision = evaluate_gate(policy, diff, critical_task_ids=critical_tasks)
    return build_release_report(
        decision,
        candidate=candidate,
        baseline=baseline,
        suite=suite,
        diff=diff,
        critical_task_ids=critical_tasks,
        artifacts={
            "baseline_artifacts": str(baseline_artifacts),
            "candidate_artifacts": str(candidate_artifacts),
        },
    )
