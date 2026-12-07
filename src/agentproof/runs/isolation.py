"""Run isolation guard.

Repeated runs must be independent. Before each run the guard:

1. clears registered task-specific caches (``TaskCacheRegistry``) and reports any
   that were not empty;
2. compares the agent's ``state_fingerprint()`` with its clean fingerprint; if
   state (memory, solution cache) survived a previous run it calls
   ``reset_state()`` and re-checks — if the state cannot be reset the run is
   refused with ``IsolationViolation``;
3. scans the agent-visible task context for prior final answers of the same
   task, prior run ids, and trajectory-shaped payloads; any hit refuses the run,
   because a leaked answer cannot be "reset" away.

After each run ``after_run`` remembers the run id and final output so later
contexts can be checked against them. Findings are written to the run
artifact.
"""

from __future__ import annotations

import threading
from collections.abc import Iterator, MutableMapping
from typing import Any

from agentproof.agents.base import AgentAdapter, AgentRunContext
from agentproof.domain.base import DomainModel, Identifier, canonical_json

TRAJECTORY_KEYS = frozenset(
    {"trajectory", "trajectories", "events", "prior_trajectory", "previous_answer",
     "prior_answer", "solution_cache", "final_output"}
)  # fmt: skip


class IsolationViolation(RuntimeError):
    """A run would not be independent of earlier runs."""


class IsolationFinding(DomainModel):
    kind: Identifier  # task_cache | agent_state | prior_answer | prior_run_id | trajectory_leak
    detail: str
    resolved: bool


class TaskCacheRegistry:
    """Named mutable caches that must be empty at the start of every run."""

    def __init__(self) -> None:
        self._caches: dict[str, MutableMapping[Any, Any]] = {}

    def register(self, name: str, cache: MutableMapping[Any, Any]) -> MutableMapping[Any, Any]:
        self._caches[name] = cache
        return cache

    def clear_all(self) -> dict[str, int]:
        sizes = {name: len(cache) for name, cache in self._caches.items() if len(cache)}
        for cache in self._caches.values():
            cache.clear()
        return sizes


def _walk(value: Any, path: str = "") -> Iterator[tuple[str, Any]]:
    yield path, value
    if isinstance(value, dict):
        for k, v in value.items():
            yield from _walk(v, f"{path}.{k}" if path else str(k))
    elif isinstance(value, list | tuple):
        for i, v in enumerate(value):
            yield from _walk(v, f"{path}[{i}]")


class RunIsolationGuard:
    def __init__(self, caches: TaskCacheRegistry | None = None) -> None:
        self.caches = caches or TaskCacheRegistry()
        self._clean: dict[int, str] = {}
        self._prior_answers: dict[str, set[str]] = {}
        self._prior_run_ids: set[str] = set()
        self._lock = threading.Lock()

    def register_agent(self, agent: AgentAdapter) -> None:
        """Record the clean fingerprint of a freshly constructed agent."""
        with self._lock:
            self._clean.setdefault(id(agent), agent.state_fingerprint())

    def before_run(self, agent: AgentAdapter, context: AgentRunContext) -> list[IsolationFinding]:
        findings: list[IsolationFinding] = []
        for name, size in self.caches.clear_all().items():
            findings.append(
                IsolationFinding(
                    kind="task_cache", detail=f"cache {name} held {size} entries", resolved=True
                )
            )

        self.register_agent(agent)
        clean = self._clean[id(agent)]
        if agent.state_fingerprint() != clean:
            agent.reset_state()
            resolved = agent.state_fingerprint() == clean
            findings.append(
                IsolationFinding(
                    kind="agent_state",
                    detail="agent carried state from a previous run",
                    resolved=resolved,
                )
            )
            if not resolved:
                raise IsolationViolation("agent state could not be reset between runs")

        leaks = self._context_leaks(context)
        findings.extend(leaks)
        if leaks:
            raise IsolationViolation("; ".join(f"{f.kind}: {f.detail}" for f in leaks))
        return findings

    def _context_leaks(self, context: AgentRunContext) -> list[IsolationFinding]:
        task = context.task
        payload = {"inputs": task.inputs, "metadata": task.metadata}
        with self._lock:
            answers = set(self._prior_answers.get(task.ref.task_id, set()))
            run_ids = set(self._prior_run_ids)
        found: list[IsolationFinding] = []
        texts = [task.instruction]
        for path, value in _walk(payload):
            key = path.rsplit(".", 1)[-1]
            if key in TRAJECTORY_KEYS:
                found.append(
                    IsolationFinding(
                        kind="trajectory_leak", detail=f"context field {path}", resolved=False
                    )
                )
            if isinstance(value, dict) and value and canonical_json(value) in answers:
                found.append(
                    IsolationFinding(
                        kind="prior_answer",
                        detail=f"context field {path} equals a prior final answer",
                        resolved=False,
                    )
                )
            if isinstance(value, str):
                texts.append(value)
        for run_id in sorted(run_ids):
            if any(run_id in t for t in texts):
                found.append(
                    IsolationFinding(
                        kind="prior_run_id", detail=f"context mentions {run_id}", resolved=False
                    )
                )
        return found

    def after_run(self, task_id: str, run_id: str, final_output: dict[str, Any] | None) -> None:
        with self._lock:
            self._prior_run_ids.add(run_id)
            if final_output:
                self._prior_answers.setdefault(task_id, set()).add(canonical_json(final_output))
