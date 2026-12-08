"""SWE-bench run instrumentation (Task 7.4).

Builds a per-run record from the *immutable run artifacts* written by the
orchestrator (reporting never re-runs anything): patch statistics, harness
stage and hidden-test pass counts, harness and agent runtime, model usage and
cost, observable tool activity, and full version provenance.

Stages separate who failed:

* ``environment_error`` / ``setup_failed`` — infrastructure (not the agent);
* ``tests_not_run`` — grader/harness error (not the agent);
* ``no_patch`` / ``patch_failed`` / ``unresolved`` — agent failures;
* ``resolved`` — success.
"""

from __future__ import annotations

from collections import Counter
from collections.abc import Mapping, Sequence
from decimal import Decimal
from typing import Any

from agentproof.domain.agent_unit import AgentEvaluationUnit
from agentproof.domain.base import DomainModel, sha256_hex
from agentproof.domain.benchmark import BenchmarkMetadata
from agentproof.domain.costs import CostUsage
from agentproof.domain.grading import GraderOutcome, OutcomeClass
from agentproof.domain.trajectory import EventType, RunTrajectory, TokenUsage

INFRA_STAGES = frozenset({"environment_error", "setup_failed", "tests_not_run"})


class PatchStats(DomainModel):
    present: bool
    patch_sha256: str | None = None
    files_changed: int = 0
    lines_added: int = 0
    lines_removed: int = 0


def patch_stats(output: Any) -> PatchStats:
    patch = output.get("patch") if isinstance(output, Mapping) else None
    if not isinstance(patch, str) or not patch.strip():
        return PatchStats(present=False)
    files = added = removed = 0
    for line in patch.splitlines():
        if line.startswith("+++ "):
            files += 1
        elif line.startswith("+") and not line.startswith("+++"):
            added += 1
        elif line.startswith("-") and not line.startswith("---"):
            removed += 1
    return PatchStats(
        present=True,
        patch_sha256=sha256_hex(patch),
        files_changed=files,
        lines_added=added,
        lines_removed=removed,
    )


class SweRunReport(DomainModel):
    run_id: str
    task_id: str
    stage: str
    outcome: OutcomeClass
    agent_attributable: bool
    patch: PatchStats
    fail_to_pass: tuple[int, int] | None = None  # (passed, total)
    pass_to_pass: tuple[int, int] | None = None
    harness_runtime_s: float | None = None
    agent_wall_time_s: float
    model_calls: int
    tokens: TokenUsage
    cost_usd: Decimal | None
    cost_status: str
    tool_calls: dict[str, int]
    tool_errors: int
    retries: int
    provenance: dict[str, Any]


def _stage(outcome: GraderOutcome, details: Mapping[str, Any] | None) -> str:
    if outcome.outcome is OutcomeClass.ENVIRONMENT_ERROR and details is None:
        return "environment_error"
    if details is None:
        return "no_patch" if outcome.outcome is OutcomeClass.AGENT_FAILURE else "unknown"
    return str(details.get("stage", "unknown"))


def instrument_swebench_run(artifacts: Mapping[str, Any]) -> SweRunReport:
    """Instrument one stored run (``ArtifactRegistry.load`` output)."""
    trajectory = RunTrajectory.model_validate(artifacts["trajectory"])
    outcome = GraderOutcome.model_validate(artifacts["grade"])
    cost = CostUsage.model_validate(artifacts["cost"])
    benchmark = BenchmarkMetadata.model_validate(artifacts["benchmark"])
    unit = AgentEvaluationUnit.model_validate(artifacts["agent_unit"])
    identity = artifacts["identity"]
    details = artifacts.get("grading_details")
    stage = _stage(outcome, details)

    tools: Counter[str] = Counter()
    errors = retries = models = 0
    for event in trajectory.events:
        if event.event_type is EventType.TOOL_CALL and event.tool_name:
            tools[event.tool_name] += 1
        elif event.event_type is EventType.ERROR:
            errors += 1
        elif event.event_type is EventType.RETRY:
            retries += 1
        elif event.event_type is EventType.MODEL_CALL:
            models += 1

    def pair(prefix: str) -> tuple[int, int] | None:
        if not details or f"{prefix}_total" not in details:
            return None
        return int(details[f"{prefix}_passed"]), int(details[f"{prefix}_total"])

    provenance = {
        "benchmark_id": benchmark.benchmark_id,
        "benchmark_version": benchmark.benchmark_version,
        "adapter": f"{benchmark.adapter_id}@{benchmark.adapter_version}",
        "environment_version": benchmark.environment_version,
        "environment_hash": identity["environment_hash"],
        "task_version": identity["task"]["task_version"],
        "grader": f"{benchmark.grader_id}@{benchmark.grader_version}",
        "harness": (f"{details['harness_id']}@{details['harness_version']}" if details else None),
        "agent_unit_hash": unit.unit_hash(),
        "model": f"{unit.model.provider}/{unit.model.model_id}",
        "scaffold": f"{unit.scaffold.name}@{unit.scaffold.version}",
        "seed": identity["seed"],
        "pricing_table_id": cost.pricing_table_id,
    }
    return SweRunReport(
        run_id=trajectory.run_id,
        task_id=trajectory.task_id,
        stage=stage,
        outcome=outcome.outcome,
        agent_attributable=stage not in INFRA_STAGES and outcome.counts_as_attempt,
        patch=patch_stats(trajectory.final_output),
        fail_to_pass=pair("fail_to_pass"),
        pass_to_pass=pair("pass_to_pass"),
        harness_runtime_s=(
            float(details["harness_runtime_s"])
            if details and "harness_runtime_s" in details
            else None
        ),
        agent_wall_time_s=(trajectory.ended_at - trajectory.started_at).total_seconds(),
        model_calls=models,
        tokens=cost.token_usage,
        cost_usd=cost.total_cost_usd,
        cost_status=cost.status.value,
        tool_calls=dict(sorted(tools.items())),
        tool_errors=errors,
        retries=retries,
        provenance=provenance,
    )


def summarize_swebench(reports: Sequence[SweRunReport]) -> dict[str, Any]:
    """Stage counts and resolve rate over agent-attributable runs only."""
    stages = Counter(r.stage for r in reports)
    attempts = [r for r in reports if r.agent_attributable]
    resolved = sum(r.stage == "resolved" for r in attempts)
    costs = [r.cost_usd for r in reports]
    known = [c for c in costs if c is not None]
    return {
        "runs": len(reports),
        "stages": dict(sorted(stages.items())),
        "infrastructure_failures": sum(stages[s] for s in INFRA_STAGES),
        "attempts": len(attempts),
        "resolve_rate": resolved / len(attempts) if attempts else None,
        "total_cost_usd": sum(known, Decimal(0)) if len(known) == len(costs) else None,
        "unknown_cost_runs": len(costs) - len(known),
    }
