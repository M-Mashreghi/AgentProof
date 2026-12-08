"""Tool instrumentation: logging, usage/cost accounting, and controlled faults.

``InstrumentedToolbox`` sits between the agent and the environment. Every call
produces a ``tool_call`` and a ``tool_result`` event with argument/result
hashes, latency, error type, and retry index (a retry is a repeat of the same
tool and arguments right after that call failed). Tool usage and cost are
accumulated per tool; a tool missing from the cost table has unknown cost,
never zero.

``FaultInjector`` fires ``FaultCondition`` s deterministically by per-target
call count (``trigger.on_call``/``trigger.times``) and seed. Faults change only
what the agent observes from tools; they never touch hidden grader state.
Invalid agent arguments become ``invalid_args`` tool errors the agent can see;
``EnvironmentFailure`` is recorded and re-raised so the run is classified as an
environment error rather than an agent failure.
"""

from __future__ import annotations

import json
import random
import threading
from collections import defaultdict
from collections.abc import Mapping, Sequence
from decimal import Decimal
from typing import Any

from agentproof.agents.base import ToolResult
from agentproof.benchmarks.base import Environment, EnvironmentFailure, SafetyBlocked, ToolSpec
from agentproof.config.models import FaultConfig
from agentproof.domain.conditions import FaultCondition, FaultKind, FaultTrigger
from agentproof.domain.costs import ToolUsage
from agentproof.domain.trajectory import EventType, hash_payload
from agentproof.trajectories.clock import Clock
from agentproof.trajectories.recorder import TrajectoryRecorder

ANY_TARGET = "any_tool"
ERROR_FAULTS = {
    FaultKind.TIMEOUT: "timeout",
    FaultKind.HTTP_500: "http_500",
    FaultKind.RATE_LIMIT: "rate_limit",
}
# Config fault names (configs/faults/*.yaml) -> fault kind and default duration (ms).
CONFIG_FAULTS: dict[str, tuple[FaultKind, float]] = {
    "timeout_once": (FaultKind.TIMEOUT, 1000.0),
    "http_500_once": (FaultKind.HTTP_500, 0.0),
    "rate_limit_once": (FaultKind.RATE_LIMIT, 0.0),
    "malformed_json_once": (FaultKind.MALFORMED_JSON, 0.0),
    "missing_optional_field": (FaultKind.MISSING_OPTIONAL_FIELD, 0.0),
    "delayed_tool_response": (FaultKind.DELAYED_RESPONSE, 500.0),
}


def fault_conditions_from_config(
    config: FaultConfig, *, target: str = ANY_TARGET, seed: int = 0, on_call: int = 1
) -> list[FaultCondition]:
    """One single-shot condition per configured fault, each for its own matched study arm."""
    conditions = []
    for name in config.faults:
        kind, duration = CONFIG_FAULTS[name]
        conditions.append(
            FaultCondition(
                kind=kind,
                target=target,
                trigger=FaultTrigger(on_call=on_call, times=1),
                seed=seed,
                duration_ms=duration,
            )
        )
    return conditions


class FaultInjector:
    def __init__(self, conditions: Sequence[FaultCondition] = ()) -> None:
        self.conditions = tuple(conditions)
        self._counts: dict[str, int] = defaultdict(int)
        self._lock = threading.Lock()
        self.fired: list[tuple[str, int, str]] = []  # (tool, call number, condition id)

    def check(self, tool_name: str) -> FaultCondition | None:
        with self._lock:
            self._counts[tool_name] += 1
            self._counts[ANY_TARGET] += 1
            for cond in self.conditions:
                n = self._counts[cond.target] if cond.target in (tool_name, ANY_TARGET) else 0
                if n and cond.trigger.on_call <= n < cond.trigger.on_call + cond.trigger.times:
                    self.fired.append((tool_name, n, cond.condition_id))
                    return cond
            return None


class InstrumentedToolbox:
    """A ``ToolInvoker`` that records every call and can inject faults."""

    def __init__(
        self,
        environment: Environment,
        recorder: TrajectoryRecorder,
        clock: Clock,
        *,
        injector: FaultInjector | None = None,
        tool_costs: Mapping[str, Decimal | None] | None = None,
        max_calls: int | None = None,
    ) -> None:
        self.environment = environment
        self.recorder = recorder
        self.clock = clock
        self.injector = injector or FaultInjector()
        self.tool_costs = dict(tool_costs or {})
        self.max_calls = max_calls
        self._specs: dict[str, ToolSpec] = {t.name: t for t in environment.tool_specs()}
        self._calls: dict[str, int] = defaultdict(int)
        self._errors: dict[str, int] = defaultdict(int)
        self._last: tuple[str, str, bool, int] | None = None  # tool, args hash, ok, retry
        self._last_ok_output: dict[str, Any] = {}
        self._lock = threading.Lock()
        self.total_calls = 0
        self.retries = 0

    # -- accounting -----------------------------------------------------------

    def usage(self) -> tuple[ToolUsage, ...]:
        names = sorted(set(self._calls) | set(self.tool_costs))
        usages = []
        for name in names:
            calls = self._calls.get(name, 0)
            unit = self.tool_costs.get(name)
            cost = None if unit is None else unit * calls
            usages.append(
                ToolUsage(
                    tool_name=name, calls=calls, errors=self._errors.get(name, 0), cost_usd=cost
                )
            )
        return tuple(usages)

    # -- invocation -----------------------------------------------------------

    def __call__(self, tool_name: str, args: dict[str, Any]) -> ToolResult:
        with self._lock:
            return self._invoke(tool_name, args)

    def _invoke(self, tool_name: str, args: dict[str, Any]) -> ToolResult:
        args_hash = hash_payload(args)
        retry_index = 0
        if self._last and self._last[:2] == (tool_name, args_hash) and not self._last[2]:
            retry_index = self._last[3] + 1
            self.retries += 1
        self.total_calls += 1
        self._calls[tool_name] += 1
        call_id = f"call_{self.total_calls}"
        self.recorder.record(
            EventType.TOOL_CALL,
            tool_name=tool_name,
            tool_call_id=call_id,
            args_hash=args_hash,
            retry_index=retry_index,
        )
        start = self.clock.now()

        if self.max_calls is not None and self.total_calls > self.max_calls:
            result = self._error(tool_name, "tool_budget_exceeded", "per-run tool call budget")
        elif tool_name not in self._specs:
            result = self._error(tool_name, "unknown_tool", f"unknown tool {tool_name!r}")
        else:
            fault = self.injector.check(tool_name)
            if fault is not None:
                self.recorder.record(
                    EventType.FAULT_INJECTED,
                    tool_name=tool_name,
                    tool_call_id=call_id,
                    attributes={"fault_id": fault.condition_id, "kind": fault.kind.value},
                )
            result = self._execute(tool_name, args, fault)

        latency_ms = (self.clock.now() - start).total_seconds() * 1000
        if not result.ok:
            self._errors[tool_name] += 1
        else:
            self._last_ok_output[tool_name] = result.output
        payload = result.output if result.ok else {"error_type": result.error_type}
        self.recorder.record(
            EventType.TOOL_RESULT,
            tool_name=tool_name,
            tool_call_id=call_id,
            result_hash=hash_payload(payload),
            error_type=result.error_type,
            retry_index=retry_index,
            latency_ms=latency_ms,
        )
        self._last = (tool_name, args_hash, result.ok, retry_index)
        return result

    @staticmethod
    def _error(tool_name: str, error_type: str, message: str = "") -> ToolResult:
        return ToolResult(
            tool_name=tool_name, ok=False, error_type=error_type, error_message=message
        )

    def _real_call(self, tool_name: str, args: dict[str, Any]) -> ToolResult:
        try:
            output = self.environment.call_tool(tool_name, args)
        except EnvironmentFailure as exc:
            self.recorder.error("environment_failure", tool=tool_name)
            raise exc
        except SafetyBlocked as exc:
            return self._error(tool_name, "safety_blocked", str(exc))
        except ValueError as exc:
            return self._error(tool_name, "invalid_args", str(exc))
        finally:
            self._drain_safety_events()
        return ToolResult(tool_name=tool_name, ok=True, output=output)

    def _drain_safety_events(self) -> None:
        """Record safety notices from a guarded environment as ``safety_violation`` errors."""
        drain = getattr(self.environment, "drain_safety_events", None)
        if drain is None:
            return
        for notice in drain():
            self.recorder.error("safety_violation", **notice)

    def _execute(
        self, tool_name: str, args: dict[str, Any], fault: FaultCondition | None
    ) -> ToolResult:
        if fault is None:
            return self._real_call(tool_name, args)
        kind = fault.kind
        if kind in ERROR_FAULTS:
            if kind is FaultKind.TIMEOUT:
                self.clock.sleep(fault.duration_ms / 1000)
            return self._error(tool_name, ERROR_FAULTS[kind], "injected fault")
        if kind is FaultKind.DELAYED_RESPONSE:
            self.clock.sleep(fault.duration_ms / 1000)
            return self._real_call(tool_name, args)
        if kind is FaultKind.STALE_RESPONSE and tool_name in self._last_ok_output:
            return ToolResult(tool_name=tool_name, ok=True, output=self._last_ok_output[tool_name])
        real = self._real_call(tool_name, args)
        if not real.ok:
            return real
        if kind is FaultKind.MALFORMED_JSON:
            raw = json.dumps(real.output, sort_keys=True)
            return self._error(tool_name, "malformed_json", raw[: max(len(raw) - 1, 0)])
        if kind is FaultKind.MISSING_OPTIONAL_FIELD and isinstance(real.output, dict):
            optional = sorted(
                f for f in self._specs[tool_name].optional_output_fields if f in real.output
            )
            if optional:
                drop = random.Random(fault.seed).choice(optional)
                trimmed = {k: v for k, v in real.output.items() if k != drop}
                return ToolResult(tool_name=tool_name, ok=True, output=trimmed)
        return real
