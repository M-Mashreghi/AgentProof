"""Budget-, timeout-, and rate-limit-aware run scheduler.

``RunScheduler.execute`` runs a list of ``RunRequest`` s through a
``SingleRunOrchestrator`` with:

* **independent run state** — every attempt gets a brand-new agent from
  ``agent_factory``; agents are never shared between runs or threads, and
  identical requests are rejected up front;
* **study budgets** — ``max_runs``, ``max_cost_usd`` (known cost; an unknown
  cost stops the study unless ``allow_unknown_cost``), and ``max_wall_s``.
  Budgets are checked before each dispatch, so with concurrency ``c`` at most
  ``c - 1`` in-flight runs can finish after a budget is reached;
* **per-run timeouts** — a run that does not finish within ``run_timeout_s`` is
  reported ``timed_out`` and excluded from results (Python threads cannot be
  killed; a late artifact from such a run is never counted);
* **concurrency and rate limits** — ``max_concurrency`` worker threads and a
  minimum interval between run starts;
* **explicit retries** — only for outcome classes listed in ``retry_on``, which
  may contain infrastructure outcomes only (``environment_error``,
  ``grader_error``). Agent failures are never retried away. Each retry is a new
  attempt with its own artifact (``<run_id>_a<n>``) and all attempts are kept.
"""

from __future__ import annotations

import threading
import time
from collections.abc import Callable, Sequence
from concurrent.futures import FIRST_COMPLETED, Future, ThreadPoolExecutor, wait
from decimal import Decimal
from enum import StrEnum

from pydantic import Field, model_validator

from agentproof.agents.base import AgentAdapter
from agentproof.domain.base import DomainModel, PositiveInt, canonical_json
from agentproof.domain.costs import CostStatus
from agentproof.domain.grading import OutcomeClass
from agentproof.runs.isolation import IsolationViolation
from agentproof.runs.orchestrator import RunRecord, RunRequest, SingleRunOrchestrator

RETRYABLE = frozenset({OutcomeClass.ENVIRONMENT_ERROR, OutcomeClass.GRADER_ERROR})


class SchedulerPolicy(DomainModel):
    max_concurrency: PositiveInt = 1
    max_runs: PositiveInt | None = None
    max_cost_usd: Decimal | None = Field(default=None, ge=0)
    allow_unknown_cost: bool = False
    max_wall_s: float | None = Field(default=None, gt=0)
    run_timeout_s: float | None = Field(default=None, gt=0)
    min_interval_s: float = Field(default=0.0, ge=0)
    retry_on: tuple[OutcomeClass, ...] = ()
    max_retries: int = Field(default=0, ge=0)

    @model_validator(mode="after")
    def _explicit_infra_retries(self) -> SchedulerPolicy:
        bad = sorted(o.value for o in set(self.retry_on) - RETRYABLE)
        if bad:
            raise ValueError(f"only infrastructure outcomes may be retried, not {bad}")
        if self.retry_on and self.max_retries == 0:
            raise ValueError("retry_on needs max_retries >= 1")
        return self


class RunStatus(StrEnum):
    COMPLETED = "completed"
    TIMED_OUT = "timed_out"
    SKIPPED_BUDGET = "skipped_budget"
    ISOLATION_VIOLATION = "isolation_violation"
    ERROR = "error"


class ScheduledRun(DomainModel):
    request: RunRequest
    status: RunStatus
    record: RunRecord | None = None
    attempts: tuple[RunRecord, ...] = ()  # every attempt, including retried ones
    detail: str = ""


class ScheduleReport(DomainModel):
    runs: tuple[ScheduledRun, ...]
    stopped_reason: str | None = None
    known_cost_usd: Decimal = Decimal("0")
    unknown_cost_runs: int = 0
    started_attempts: int = 0

    def records(self) -> list[RunRecord]:
        return [r.record for r in self.runs if r.status is RunStatus.COMPLETED and r.record]

    def count(self, status: RunStatus) -> int:
        return sum(1 for r in self.runs if r.status is status)


class _Slot:
    def __init__(self, index: int, request: RunRequest) -> None:
        self.index = index
        self.request = request
        self.attempts: list[RunRecord] = []
        self.result: ScheduledRun | None = None


class RunScheduler:
    def __init__(
        self,
        orchestrator: SingleRunOrchestrator,
        agent_factory: Callable[[], AgentAdapter],
        policy: SchedulerPolicy | None = None,
        *,
        sleep: Callable[[float], None] = time.sleep,
        monotonic: Callable[[], float] = time.monotonic,
    ) -> None:
        self.orchestrator = orchestrator
        self.agent_factory = agent_factory
        self.policy = policy or SchedulerPolicy()
        self._sleep = sleep
        self._monotonic = monotonic
        # Strong references keep ids unique: an agent seen once can never be reused.
        self._agents: dict[int, AgentAdapter] = {}
        self._agents_lock = threading.Lock()

    def _fresh_agent(self) -> AgentAdapter:
        agent = self.agent_factory()
        with self._agents_lock:
            if id(agent) in self._agents:
                raise IsolationViolation("agent_factory returned an agent already used by a run")
            self._agents[id(agent)] = agent
        return agent

    def _run_one(self, request: RunRequest) -> RunRecord:
        return self.orchestrator.run(self._fresh_agent(), request)

    def execute(self, requests: Sequence[RunRequest]) -> ScheduleReport:
        keys = [canonical_json(r.model_dump(mode="json", exclude={"attempt"})) for r in requests]
        if len(set(keys)) != len(keys):
            raise ValueError("duplicate run requests: repeated runs need distinct seeds/repeats")
        policy = self.policy
        start = self._monotonic()
        queue: list[tuple[_Slot, int]] = [(_Slot(i, r), 0) for i, r in enumerate(requests)]
        slots = [slot for slot, _ in queue]
        known_cost = Decimal("0")
        unknown_runs = 0
        started = 0
        stopped: str | None = None
        last_start: float | None = None
        in_flight: dict[Future[RunRecord], tuple[_Slot, int, float]] = {}

        def budget_reason() -> str | None:
            if policy.max_runs is not None and started >= policy.max_runs:
                return f"run budget reached ({policy.max_runs})"
            if policy.max_cost_usd is not None:
                if unknown_runs and not policy.allow_unknown_cost:
                    return "cost unknown for a completed run; cost budget cannot be enforced"
                if known_cost >= policy.max_cost_usd:
                    return f"cost budget reached ({policy.max_cost_usd} USD)"
            if policy.max_wall_s is not None and self._monotonic() - start >= policy.max_wall_s:
                return f"wall-time budget reached ({policy.max_wall_s} s)"
            return None

        executor = ThreadPoolExecutor(max_workers=policy.max_concurrency)
        try:
            while queue or in_flight:
                while queue and len(in_flight) < policy.max_concurrency and stopped is None:
                    if last_start is not None and policy.min_interval_s:
                        wait_s = last_start + policy.min_interval_s - self._monotonic()
                        if wait_s > 0:
                            self._sleep(wait_s)
                    stopped = budget_reason()
                    if stopped is not None:
                        break
                    slot, attempt = queue.pop(0)
                    last_start = self._monotonic()
                    request = slot.request.model_copy(update={"attempt": attempt})
                    future = executor.submit(self._run_one, request)
                    in_flight[future] = (slot, attempt, last_start)
                    started += 1
                if stopped is not None:
                    for slot, _ in queue:
                        slot.result = ScheduledRun(
                            request=slot.request,
                            status=RunStatus.SKIPPED_BUDGET,
                            attempts=tuple(slot.attempts),
                            detail=stopped,
                        )
                    queue.clear()
                if not in_flight:
                    continue
                timeout = None
                if policy.run_timeout_s is not None:
                    now = self._monotonic()
                    timeout = max(
                        0.0, min(t0 + policy.run_timeout_s - now for _, _, t0 in in_flight.values())
                    )
                done, _ = wait(list(in_flight), timeout=timeout, return_when=FIRST_COMPLETED)
                for future in done:
                    slot, attempt, _ = in_flight.pop(future)
                    exc = future.exception()
                    if isinstance(exc, IsolationViolation):
                        slot.result = ScheduledRun(
                            request=slot.request,
                            status=RunStatus.ISOLATION_VIOLATION,
                            attempts=tuple(slot.attempts),
                            detail=str(exc),
                        )
                        continue
                    if exc is not None:
                        slot.result = ScheduledRun(
                            request=slot.request,
                            status=RunStatus.ERROR,
                            attempts=tuple(slot.attempts),
                            detail=f"{type(exc).__name__}: {exc}",
                        )
                        continue
                    record = future.result()
                    slot.attempts.append(record)
                    known_cost += record.cost.known_cost_usd
                    if record.cost.status is not CostStatus.KNOWN:
                        unknown_runs += 1
                    retry = (
                        record.outcome.outcome in policy.retry_on
                        and attempt < policy.max_retries
                        and stopped is None
                    )
                    if retry:
                        queue.insert(0, (slot, attempt + 1))
                        continue
                    slot.result = ScheduledRun(
                        request=slot.request,
                        status=RunStatus.COMPLETED,
                        record=record,
                        attempts=tuple(slot.attempts),
                    )
                if policy.run_timeout_s is not None:
                    now = self._monotonic()
                    for future, (slot, _, t0) in list(in_flight.items()):
                        if now - t0 >= policy.run_timeout_s:
                            in_flight.pop(future)
                            future.cancel()
                            slot.result = ScheduledRun(
                                request=slot.request,
                                status=RunStatus.TIMED_OUT,
                                attempts=tuple(slot.attempts),
                                detail=f"exceeded {policy.run_timeout_s} s",
                            )
        finally:
            executor.shutdown(wait=False, cancel_futures=True)

        runs = []
        for slot in slots:
            assert slot.result is not None
            runs.append(slot.result)
        return ScheduleReport(
            runs=tuple(runs),
            stopped_reason=stopped,
            known_cost_usd=known_cost,
            unknown_cost_runs=unknown_runs,
            started_attempts=started,
        )
