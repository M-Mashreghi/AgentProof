"""Single-run orchestrator.

Executes exactly one task condition:

    clean environment → agent (public context + instrumented tools) → trajectory
    → grader → cost collector → immutable artifact

Failure attribution stays explicit:

* ``EnvironmentFailure`` from a tool or reset → ``environment_error`` (not graded);
* an agent exception or contract violation is recorded as an error event and the
  run is graded with no final output → ``agent_failure``;
* grader problems surface as ``grader_error`` from the grader itself.

The grader only ever sees the ``RunSubmission``; the agent only ever sees the
``PublicTaskContext`` and tool results.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping, Sequence
from decimal import Decimal
from typing import Any

from pydantic import Field

from agentproof.agents.base import (
    AgentAdapter,
    AgentContractError,
    AgentResult,
    AgentRunContext,
    AgentStatus,
    run_agent,
)
from agentproof.benchmarks.base import BenchmarkAdapter, EnvironmentFailure, RunSubmission
from agentproof.domain.base import DomainModel, Identifier, sha256_hex
from agentproof.domain.benchmark import TaskRef
from agentproof.domain.conditions import FaultCondition
from agentproof.domain.costs import CostUsage, ModelUsage
from agentproof.domain.grading import GraderOutcome, OutcomeClass
from agentproof.domain.run_identity import BASELINE_CONDITION, NO_RECOVERY, RunIdentity
from agentproof.domain.trajectory import ActionType, EventType, RunTrajectory, TokenUsage
from agentproof.perturbations.base import PerturbedTask
from agentproof.runs.artifacts import ArtifactRegistry
from agentproof.runs.isolation import IsolationFinding, RunIsolationGuard
from agentproof.trajectories.clock import Clock, SystemClock
from agentproof.trajectories.recorder import TrajectoryRecorder
from agentproof.trajectories.tools import FaultInjector, InstrumentedToolbox

ModelCostFn = Callable[[TokenUsage], Decimal | None]

TERMINATION_FOR_STATUS = {
    AgentStatus.COMPLETED: ActionType.FINAL,
    AgentStatus.ABSTAINED: ActionType.ABSTAIN,
    AgentStatus.GAVE_UP: ActionType.FINAL,
}


class RunRequest(DomainModel):
    task_id: Identifier
    seed: int
    repeat_index: int = 0
    perturbation_id: Identifier = BASELINE_CONDITION
    faults: tuple[FaultCondition, ...] = ()
    recovery_id: Identifier = NO_RECOVERY
    attempt: int = 0  # explicit scheduler retries of infrastructure failures


class RecoveryAttempt(DomainModel):
    """How a recovery runner wants one attempt executed (never carries gold)."""

    attempt_index: int = Field(ge=0)
    policy_id: Identifier
    guidance: str | None = Field(default=None, max_length=2000)
    inject_faults: bool = True


class RunRecord(DomainModel):
    identity: RunIdentity
    run_id: Identifier
    artifact_id: Identifier
    agent_status: AgentStatus | None
    outcome: GraderOutcome
    trajectory: RunTrajectory
    cost: CostUsage
    manifest_hash: str
    isolation_findings: tuple[IsolationFinding, ...] = ()


def fault_condition_id(faults: Sequence[FaultCondition]) -> str:
    if not faults:
        return BASELINE_CONDITION
    if len(faults) == 1:
        return faults[0].condition_id
    return "faults_" + sha256_hex(sorted(f.condition_id for f in faults))[:16]


class SingleRunOrchestrator:
    def __init__(
        self,
        adapter: BenchmarkAdapter,
        registry: ArtifactRegistry,
        *,
        study_id: str,
        clock_factory: Callable[[], Clock] = SystemClock,
        tool_costs: Mapping[str, Decimal | None] | None = None,
        model_cost_fn: ModelCostFn | None = None,
        runtime_cost_usd: Decimal | None = None,
        pricing_table_id: str | None = None,
        code_commit: str | None = None,
        max_tool_calls: int | None = None,
        guard: RunIsolationGuard | None = None,
        variants: Mapping[str, PerturbedTask] | None = None,
    ) -> None:
        self.adapter = adapter
        self.registry = registry
        self.study_id = study_id
        self.clock_factory = clock_factory
        self.tool_costs = dict(tool_costs or {})
        self.model_cost_fn = model_cost_fn
        self.runtime_cost_usd = runtime_cost_usd
        self.pricing_table_id = pricing_table_id
        self.code_commit = code_commit
        self.max_tool_calls = max_tool_calls
        self.guard = guard
        self.variants = dict(variants or {})

    def run(
        self,
        agent: AgentAdapter,
        request: RunRequest,
        recovery: RecoveryAttempt | None = None,
    ) -> RunRecord:
        adapter = self.adapter
        task = adapter.load_task(request.task_id)
        public = adapter.task_context(request.task_id)
        variant = self._variant(request, task)
        if variant is not None:
            public = variant.variant
        if recovery is not None and recovery.guidance:
            public = public.model_copy(
                update={"metadata": {**public.metadata, "recovery_guidance": recovery.guidance}}
            )
        inject = recovery is None or recovery.inject_faults
        unit = agent.evaluation_unit()
        metadata = adapter.benchmark_metadata()
        env = adapter.reset_environment(request.task_id, request.seed)
        identity = RunIdentity(
            task=task,
            environment_hash=env.state_hash(),
            agent_unit_hash=unit.unit_hash(),
            seed=request.seed,
            repeat_index=request.repeat_index,
            perturbation_id=request.perturbation_id,
            fault_id=fault_condition_id(request.faults),
            recovery_id=request.recovery_id,
        )
        run_id = identity.run_id
        artifact_id = run_id if request.attempt == 0 else f"{run_id}_a{request.attempt}"
        clock = self.clock_factory()
        recorder = TrajectoryRecorder(run_id, task.task_id, str(unit.agent_version), clock)
        toolbox = InstrumentedToolbox(
            env,
            recorder,
            clock,
            injector=FaultInjector(request.faults if inject else ()),
            tool_costs=self.tool_costs,
            max_calls=self.max_tool_calls,
        )
        context = AgentRunContext(
            run_id=run_id,
            seed=request.seed,
            repeat_index=request.repeat_index,
            task=public,
            tools=env.tool_specs(),
        )

        findings: list[IsolationFinding] = []
        if self.guard is not None:
            findings = self.guard.before_run(agent, context)

        result: AgentResult | None = None
        environment_error: str | None = None
        try:
            result = run_agent(agent, context, toolbox, recorder)
        except EnvironmentFailure as exc:
            environment_error = f"environment failure: {exc}"
        except AgentContractError as exc:
            recorder.error("agent_contract_violation", detail=str(exc)[:200])
        except Exception as exc:  # noqa: BLE001 - an agent crash is an agent failure
            recorder.error("agent_crash", exception=type(exc).__name__)

        final_output = result.final_output if result else None
        confidence = result.confidence if result else None
        termination = TERMINATION_FOR_STATUS[result.status] if result else ActionType.FINAL
        trajectory = recorder.finish(final_output, confidence, termination=termination)

        if environment_error is not None:
            outcome = GraderOutcome.build(
                OutcomeClass.ENVIRONMENT_ERROR,
                task_id=task.task_id,
                run_id=run_id,
                grader_id=metadata.grader_id,
                grader_version=metadata.grader_version,
                reason=environment_error,
            )
        else:
            submission = RunSubmission(
                run_id=run_id,
                task=task,
                final_output=final_output,
                trajectory=trajectory,
                final_environment_hash=env.state_hash(),
            )
            if variant is not None and variant.grader_update is not None:
                outcome = adapter.grade_variant(submission, variant.grader_update)
            else:
                outcome = adapter.grade(submission)

        cost = self._cost(run_id, unit.model.provider, unit.model.model_id, trajectory, toolbox)
        artifacts: dict[str, Any] = {
            "identity": identity,
            "request": request,
            "benchmark": metadata,
            "task_context": public,
            "perturbation": (
                variant.condition if variant else {"perturbation_id": BASELINE_CONDITION}
            ),
            "agent_unit": unit,
            "trajectory": trajectory,
            "grade": outcome,
            "cost": cost,
            "isolation": {
                "guarded": self.guard is not None,
                "findings": [f.model_dump(mode="json") for f in findings],
            },
        }
        if recovery is not None:
            artifacts["recovery"] = recovery
        details = adapter.grading_details(run_id) if environment_error is None else None
        if details is not None:
            artifacts["grading_details"] = details
        manifest = self.registry.write_run(
            self.study_id,
            artifact_id,
            artifacts,
            code_commit=self.code_commit,
            created_at=trajectory.ended_at,
        )
        if self.guard is not None:
            self.guard.after_run(task.task_id, run_id, final_output)
        return RunRecord(
            identity=identity,
            run_id=run_id,
            artifact_id=artifact_id,
            agent_status=result.status if result else None,
            outcome=outcome,
            trajectory=trajectory,
            cost=cost,
            manifest_hash=manifest.manifest_hash(),
            isolation_findings=tuple(findings),
        )

    def _variant(self, request: RunRequest, task: TaskRef) -> PerturbedTask | None:
        if request.perturbation_id == BASELINE_CONDITION:
            return None
        variant = self.variants.get(request.perturbation_id)
        if variant is None:
            raise ValueError(f"unknown perturbation {request.perturbation_id!r}")
        if variant.base.ref != task:
            raise ValueError(f"perturbation {request.perturbation_id!r} belongs to another task")
        return variant

    def _cost(
        self,
        run_id: str,
        provider: str,
        model_id: str,
        trajectory: RunTrajectory,
        toolbox: InstrumentedToolbox,
    ) -> CostUsage:
        tokens = trajectory.total_token_usage()
        model_cost = self.model_cost_fn(tokens) if self.model_cost_fn else None
        return CostUsage(
            run_id=run_id,
            pricing_table_id=self.pricing_table_id,
            model_usage=(
                ModelUsage(
                    provider=provider,
                    model_id=model_id,
                    calls=trajectory.count(EventType.MODEL_CALL),
                    tokens=tokens,
                    cost_usd=model_cost,
                ),
            ),
            tool_usage=toolbox.usage(),
            runtime_cost_usd=self.runtime_cost_usd,
            retries=toolbox.retries,
            wall_time_s=trajectory.wall_time_s,
        )
