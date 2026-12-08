"""Trajectory comparison view (Task 8.3).

Compares runs by their *observable* behaviour only: normalized action
sequences, tool calls, errors, retries, loop diagnostics and resource use.
Event rows expose types, tool names, hashes, error types, retry indices,
latency and tokens — never free text, prompts, tool payloads or hidden
reasoning (trajectories contain none; this view adds none).
"""

from __future__ import annotations

from collections import Counter
from collections.abc import Sequence
from typing import Any

from agentproof.domain.base import DomainModel
from agentproof.domain.trajectory import EventType, RunTrajectory
from agentproof.reliability.diagnostics import diagnose
from agentproof.reliability.observations import RunObservation
from agentproof.reliability.sequence_similarity import edit_similarity, lcs_similarity
from agentproof.trajectories.vocabulary import action_sequence

Row = dict[str, Any]
EVENT_FIELDS = (
    "event_index",
    "event_type",
    "action_type",
    "tool_name",
    "error_type",
    "retry_index",
    "latency_ms",
    "args_hash",
    "result_hash",
)


def event_rows(trajectory: RunTrajectory) -> list[Row]:
    rows = []
    for e in trajectory.events:
        row: Row = {}
        for f in EVENT_FIELDS:
            value = getattr(e, f)
            row[f] = getattr(value, "value", value)
        if row["args_hash"]:
            row["args_hash"] = row["args_hash"][:12]
        if row["result_hash"]:
            row["result_hash"] = row["result_hash"][:12]
        row["tokens"] = (
            e.token_usage.input_tokens + e.token_usage.output_tokens if e.token_usage else None
        )
        rows.append(row)
    return rows


def align(a: Sequence[str], b: Sequence[str]) -> list[Row]:
    """Edit-distance alignment of two action sequences (match / substitute / insert / delete)."""
    n, m = len(a), len(b)
    cost = [[0] * (m + 1) for _ in range(n + 1)]
    for i in range(n + 1):
        cost[i][0] = i
    for j in range(m + 1):
        cost[0][j] = j
    for i in range(1, n + 1):
        for j in range(1, m + 1):
            cost[i][j] = min(
                cost[i - 1][j] + 1,
                cost[i][j - 1] + 1,
                cost[i - 1][j - 1] + (a[i - 1] != b[j - 1]),
            )
    rows: list[Row] = []
    i, j = n, m
    while i or j:
        if i and j and cost[i][j] == cost[i - 1][j - 1] + (a[i - 1] != b[j - 1]):
            op = "match" if a[i - 1] == b[j - 1] else "substitute"
            rows.append({"left": a[i - 1], "right": b[j - 1], "op": op})
            i, j = i - 1, j - 1
        elif i and cost[i][j] == cost[i - 1][j] + 1:
            rows.append({"left": a[i - 1], "right": None, "op": "delete"})
            i -= 1
        else:
            rows.append({"left": None, "right": b[j - 1], "op": "insert"})
            j -= 1
    return rows[::-1]


class TrajectoryComparison(DomainModel):
    left_run: str
    right_run: str
    alignment: tuple[Row, ...]
    edit_similarity: float
    lcs_similarity: float
    tool_counts: tuple[Row, ...]
    diagnostics: tuple[Row, ...]
    resources: tuple[Row, ...]


def _tool_counts(t: RunTrajectory) -> Counter[str]:
    return Counter(
        e.tool_name for e in t.events if e.event_type is EventType.TOOL_CALL and e.tool_name
    )


def compare_runs(left: RunObservation, right: RunObservation) -> TrajectoryComparison:
    if left.trajectory is None or right.trajectory is None:
        raise ValueError("both runs need recorded trajectories")
    lt, rt = left.trajectory, right.trajectory
    la, ra = action_sequence(lt), action_sequence(rt)
    lc, rc = _tool_counts(lt), _tool_counts(rt)
    tools = tuple(
        {
            "tool": name,
            "left": lc.get(name, 0),
            "right": rc.get(name, 0),
            "delta": rc.get(name, 0) - lc.get(name, 0),
        }
        for name in sorted(set(lc) | set(rc))
    )
    ld, rd = diagnose(lt), diagnose(rt)
    diag_fields = (
        "length",
        "max_repeat_run",
        "repeated_calls",
        "retries",
        "max_retry_chain",
        "tool_switches",
        "tool_churn",
    )
    diagnostics = tuple(
        {"diagnostic": f, "left": getattr(ld, f), "right": getattr(rd, f)} for f in diag_fields
    ) + ({"diagnostic": "flags", "left": ",".join(ld.flags), "right": ",".join(rd.flags)},)

    def res(name: str, a: Any, b: Any) -> Row:
        delta = None if a is None or b is None else float(b) - float(a)
        return {"resource": name, "left": a, "right": b, "delta": delta}

    resources = (
        res("tokens", left.tokens, right.tokens),
        res("tool_calls", left.tool_calls, right.tool_calls),
        res("tool_errors", left.tool_errors, right.tool_errors),
        res("retries", left.retries, right.retries),
        res("wall_time_s", left.wall_time_s, right.wall_time_s),
        res(
            "cost_usd",
            None if left.cost_usd is None else str(left.cost_usd),
            None if right.cost_usd is None else str(right.cost_usd),
        ),
    )
    return TrajectoryComparison(
        left_run=left.run_id,
        right_run=right.run_id,
        alignment=tuple(align(la, ra)),
        edit_similarity=round(edit_similarity(la, ra), 4),
        lcs_similarity=round(lcs_similarity(la, ra), 4),
        tool_counts=tools,
        diagnostics=diagnostics,
        resources=resources,
    )
