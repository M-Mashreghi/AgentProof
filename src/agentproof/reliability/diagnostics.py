"""Loop / retry / tool-churn diagnostics (Task 3.9).

Computed per trajectory from normalized observable actions and events.
Diagnostics are flags for inspection, not failure verdicts:

* ``max_repeat_run`` — longest run of the same consecutive action (``model``
  calls interleaved with a repeated action are ignored so a model→tool→model→tool
  loop counts as a repeat of the tool action);
* ``repeated_calls`` — tool calls whose (tool, argument hash) was already used;
* ``retries`` and ``max_retry_chain`` — retry events and the longest retry index;
* ``tool_switches`` / ``tool_churn`` — changes of tool between consecutive tool
  calls and switches per tool call;
* ``length`` — number of normalized actions.

``DiagnosticThresholds`` (versioned) turns these into named flags: ``loop``,
``retry_loop``, ``tool_churn``, ``long_trajectory``.
"""

from __future__ import annotations

from collections.abc import Iterable

from agentproof.domain.base import DomainModel, Identifier
from agentproof.domain.trajectory import EventType, RunTrajectory
from agentproof.trajectories.vocabulary import action_sequence


class DiagnosticThresholds(DomainModel):
    version: int = 1
    max_repeat_run: int = 3
    max_repeated_calls: int = 2
    max_retry_chain: int = 2
    max_tool_churn: float = 0.75
    min_tool_calls_for_churn: int = 4
    max_length: int = 50


class TrajectoryDiagnostics(DomainModel):
    run_id: Identifier
    length: int
    max_repeat_run: int
    repeated_calls: int
    retries: int
    max_retry_chain: int
    tool_calls: int
    tool_switches: int
    tool_churn: float | None
    flags: tuple[str, ...]
    thresholds_version: int


def _max_repeat(actions: list[str]) -> int:
    best = run = 0
    prev: str | None = None
    for a in (x for x in actions if x != "model"):
        run = run + 1 if a == prev else 1
        prev = a
        best = max(best, run)
    return best


def diagnose(
    trajectory: RunTrajectory, thresholds: DiagnosticThresholds | None = None
) -> TrajectoryDiagnostics:
    t = thresholds or DiagnosticThresholds()
    actions = action_sequence(trajectory)
    calls = [e for e in trajectory.events if e.event_type is EventType.TOOL_CALL]
    seen: set[tuple[str | None, str | None]] = set()
    repeated = 0
    for e in calls:
        key = (e.tool_name, e.args_hash)
        repeated += key in seen
        seen.add(key)
    retry_indices = [e.retry_index for e in trajectory.events if e.event_type is EventType.RETRY]
    tools = [e.tool_name for e in calls]
    switches = sum(1 for a, b in zip(tools, tools[1:], strict=False) if a != b)
    churn = switches / len(tools) if tools else None
    flags = []
    if _max_repeat(actions) > t.max_repeat_run or repeated > t.max_repeated_calls:
        flags.append("loop")
    if retry_indices and max(retry_indices) > t.max_retry_chain:
        flags.append("retry_loop")
    if churn is not None and len(tools) >= t.min_tool_calls_for_churn and churn > t.max_tool_churn:
        flags.append("tool_churn")
    if len(actions) > t.max_length:
        flags.append("long_trajectory")
    return TrajectoryDiagnostics(
        run_id=trajectory.run_id,
        length=len(actions),
        max_repeat_run=_max_repeat(actions),
        repeated_calls=repeated,
        retries=len(retry_indices),
        max_retry_chain=max(retry_indices, default=0),
        tool_calls=len(tools),
        tool_switches=switches,
        tool_churn=churn,
        flags=tuple(flags),
        thresholds_version=t.version,
    )


def flag_rates(diagnostics: Iterable[TrajectoryDiagnostics]) -> dict[str, float]:
    diags = list(diagnostics)
    names = ("loop", "retry_loop", "tool_churn", "long_trajectory")
    if not diags:
        return dict.fromkeys(names, 0.0)
    return {n: sum(1 for d in diags if n in d.flags) / len(diags) for n in names}
