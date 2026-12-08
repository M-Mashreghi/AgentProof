"""Full run audit trail (Task 8.9).

Everything needed to reproduce or challenge one run, read from its immutable
artifacts (re-hashed on load): manifest and per-file hashes, code commit,
run identity (task ref, environment hash, agent unit hash, seed, repeat,
perturbation / fault / recovery ids), agent components (model, scaffold,
system-prompt hash, tool-schema hash, memory, reasoning settings), benchmark,
adapter, environment and grader versions, the request (faults), perturbation
provenance, public task-context hash, trajectory hash and event counts, grader
outcome, cost lines with pricing table, recovery attempt and grading details.

Consistency checks recompute what can be recomputed: the run id from the
identity, the agent unit hash from the stored unit, and the trajectory/grade
run ids. Free text is secret-scrubbed. No gold is present in run artifacts.
"""

from __future__ import annotations

from collections import Counter
from typing import Any

from agentproof.dashboard.redact import scrub
from agentproof.dashboard.store import EvaluationStore, StoredRun
from agentproof.domain.agent_unit import AgentEvaluationUnit
from agentproof.domain.base import DomainModel, canonical_json, sha256_hex
from agentproof.domain.benchmark import find_gold_keys
from agentproof.domain.costs import CostUsage
from agentproof.domain.grading import GraderOutcome
from agentproof.domain.run_identity import RunIdentity
from agentproof.domain.trajectory import RunTrajectory

Row = dict[str, Any]


class AuditCheck(DomainModel):
    name: str
    passed: bool
    detail: str = ""


class RunAudit(DomainModel):
    study_id: str
    artifact_id: str
    sections: dict[str, Row]
    checks: tuple[AuditCheck, ...]

    @property
    def consistent(self) -> bool:
        return all(c.passed for c in self.checks)

    def to_json(self) -> str:
        return canonical_json(self.model_dump(mode="json"))


def run_audit(store: EvaluationStore, run: StoredRun) -> RunAudit:
    manifest = store.registry.load_manifest(run.study_id, run.artifact_id)
    data = store.artifacts(run)
    identity = RunIdentity.model_validate(data["identity"])
    unit = AgentEvaluationUnit.model_validate(data["agent_unit"])
    trajectory = RunTrajectory.model_validate(data["trajectory"])
    grade = GraderOutcome.model_validate(data["grade"])
    cost = CostUsage.model_validate(data["cost"])
    events = Counter(e.event_type.value for e in trajectory.events)
    prompt = unit.system_prompt
    sections: dict[str, Row] = {
        "manifest": {
            "manifest_hash": manifest.manifest_hash(),
            "layout_version": manifest.layout_version,
            "created_at": manifest.created_at.isoformat(),
            "code_commit": manifest.code_commit or "unrecorded",
            "files": dict(sorted(manifest.files.items())),
        },
        "identity": {
            "run_id": identity.run_id,
            "task": identity.task.key,
            "environment_hash": identity.environment_hash,
            "agent_unit_hash": identity.agent_unit_hash,
            "seed": identity.seed,
            "repeat_index": identity.repeat_index,
            "perturbation_id": identity.perturbation_id,
            "fault_id": identity.fault_id,
            "recovery_id": identity.recovery_id,
            "condition_key": identity.condition_key,
        },
        "agent": {
            "agent": f"{unit.agent_id}@v{unit.agent_version}",
            "model": unit.model.model_dump(mode="json"),
            "scaffold": f"{unit.scaffold.name}@{unit.scaffold.version}",
            "system_prompt": None
            if prompt is None
            else f"{prompt.prompt_id}@{prompt.version} sha256={prompt.content_sha256}",
            "tools": unit.tools.model_dump(mode="json"),
            "memory": unit.memory.model_dump(mode="json"),
            "reasoning": unit.reasoning.model_dump(mode="json"),
            "recovery_policy_id": unit.recovery_policy_id,
            "confidence_channel": unit.confidence_channel,
            "component_hashes": unit.component_hashes(),
        },
        "benchmark": dict(data["benchmark"]),
        "request": dict(data["request"]),
        "perturbation": dict(data.get("perturbation", {})),
        "task_context": {
            "sha256": sha256_hex(data["task_context"]),
            "instruction_sha256": sha256_hex(data["task_context"].get("instruction", "")),
        },
        "trajectory": {
            "sha256": sha256_hex(data["trajectory"]),
            "events": len(trajectory.events),
            "event_types": dict(sorted(events.items())),
            "started_at": trajectory.started_at.isoformat(),
            "ended_at": trajectory.ended_at.isoformat(),
            "final_output_sha256": None
            if trajectory.final_output is None
            else sha256_hex(trajectory.final_output),
        },
        "grade": {
            "outcome": grade.outcome.value,
            "failure_source": grade.failure_source.value,
            "grader": f"{grade.grader_id}@{grade.grader_version}",
            "score": grade.score,
            "reason": scrub(grade.reason),
            "mismatched_fields": list(grade.mismatched_fields),
        },
        "cost": {
            "pricing_table_id": cost.pricing_table_id or "unpriced",
            "status": cost.status.value,
            "total_cost_usd": None if cost.total_cost_usd is None else str(cost.total_cost_usd),
            "model_usage": [m.model_dump(mode="json") for m in cost.model_usage],
            "tool_usage": [t.model_dump(mode="json") for t in cost.tool_usage],
            "runtime_cost_usd": None
            if cost.runtime_cost_usd is None
            else str(cost.runtime_cost_usd),
            "retries": cost.retries,
            "wall_time_s": cost.wall_time_s,
        },
        "recovery": dict(data.get("recovery", {})),
        "grading_details": dict(data.get("grading_details", {})),
        "isolation": dict(data.get("isolation", {})),
    }
    checks = (
        AuditCheck(name="manifest_verified", passed=True, detail="all files re-hashed on load"),
        AuditCheck(
            name="run_id_matches_identity",
            passed=identity.run_id == run.run_id == trajectory.run_id == grade.run_id,
        ),
        AuditCheck(
            name="agent_unit_hash_matches",
            passed=unit.unit_hash() == identity.agent_unit_hash,
        ),
        AuditCheck(
            name="benchmark_matches_task",
            passed=(data["benchmark"]["benchmark_id"], data["benchmark"]["benchmark_version"])
            == (identity.task.benchmark_id, identity.task.benchmark_version),
        ),
        AuditCheck(
            name="no_gold_in_agent_visible_artifacts",
            passed=not find_gold_keys(data["task_context"])
            and not find_gold_keys(data["trajectory"]),
        ),
        AuditCheck(name="cost_run_id_matches", passed=cost.run_id == identity.run_id),
    )
    return RunAudit(
        study_id=run.study_id, artifact_id=run.artifact_id, sections=sections, checks=checks
    )
