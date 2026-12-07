from decimal import Decimal
from pathlib import Path
from typing import Any

import pytest

from agentproof.benchmarks import Environment, EnvironmentFailure, SyntheticBenchmarkAdapter
from agentproof.config import load_config
from agentproof.domain import EventType, FaultCondition, FaultKind, FaultTrigger, hash_payload
from agentproof.trajectories import ManualClock, TrajectoryRecorder
from agentproof.trajectories.tools import (
    FaultInjector,
    InstrumentedToolbox,
    fault_conditions_from_config,
)

ROOT = Path(__file__).resolve().parents[2]
ADAPTER = SyntheticBenchmarkAdapter(root=ROOT)
ADD = {"a": 2, "b": 3, "op": "add"}


def _box(*faults, costs=None, max_calls=None, env=None):
    clock = ManualClock()
    rec = TrajectoryRecorder("r", "t1", "1", clock)
    env = env or ADAPTER.reset_environment("t1", 0)
    box = InstrumentedToolbox(
        env, rec, clock, injector=FaultInjector(faults), tool_costs=costs, max_calls=max_calls
    )
    return box, rec


def _fault(kind, target="calculator", on_call=1, times=1, duration=0.0, seed=0):
    return FaultCondition(
        kind=kind,
        target=target,
        trigger=FaultTrigger(on_call=on_call, times=times),
        seed=seed,
        duration_ms=duration,
    )


def test_calls_are_logged_with_hashes_and_latency():
    box, rec = _box()
    result = box("calculator", ADD)
    assert result.ok and result.output == {"value": 5}
    call, res = rec.events
    assert call.event_type is EventType.TOOL_CALL and call.args_hash == hash_payload(ADD)
    assert res.event_type is EventType.TOOL_RESULT and res.result_hash == hash_payload({"value": 5})
    assert res.latency_ms == 0.0 and res.tool_call_id == call.tool_call_id


def test_invalid_args_and_unknown_tools_are_agent_visible_errors():
    box, _ = _box()
    assert box("calculator", {"a": 1, "b": 0, "op": "div"}).error_type == "invalid_args"
    assert box("rm_rf", {}).error_type == "unknown_tool"
    usage = {u.tool_name: u for u in box.usage()}
    assert usage["calculator"].errors == 1


def test_retry_index_tracks_repeat_after_failure():
    box, rec = _box(_fault(FaultKind.HTTP_500))
    assert box("calculator", ADD).error_type == "http_500"
    assert box("calculator", ADD).ok
    results = [e for e in rec.events if e.event_type is EventType.TOOL_RESULT]
    assert [e.retry_index for e in results] == [0, 1]
    assert box.retries == 1
    assert any(e.event_type is EventType.FAULT_INJECTED for e in rec.events)


def test_cost_accounting_keeps_unknown_costs_unknown():
    box, _ = _box(costs={"calculator": Decimal("0.01")})
    box("calculator", ADD)
    box("calculator", ADD)
    box("customer_lookup", {"customer_id": "C-42"})
    usage = {u.tool_name: u for u in box.usage()}
    assert usage["calculator"].cost_usd == Decimal("0.02")
    assert usage["customer_lookup"].cost_usd is None


def test_timeout_and_delay_advance_clock():
    box, rec = _box(_fault(FaultKind.TIMEOUT, duration=1500))
    assert box("calculator", ADD).error_type == "timeout"
    assert rec.events[-1].latency_ms == 1500
    box, rec = _box(_fault(FaultKind.DELAYED_RESPONSE, duration=250))
    assert box("calculator", ADD).ok
    assert rec.events[-1].latency_ms == 250


def test_payload_faults():
    box, _ = _box(_fault(FaultKind.MALFORMED_JSON))
    bad = box("calculator", ADD)
    assert bad.error_type == "malformed_json"
    box, _ = _box(_fault(FaultKind.MISSING_OPTIONAL_FIELD, target="customer_lookup"))
    out = box("customer_lookup", {"customer_id": "C-42"}).output
    assert "name" not in out and out["city"] == "Lausanne"  # required fields kept
    box, _ = _box(_fault(FaultKind.STALE_RESPONSE, on_call=2))
    box("calculator", ADD)
    stale = box("calculator", {"a": 10, "b": 1, "op": "add"})
    assert stale.output == {"value": 5}


def test_trigger_on_nth_call_and_any_target():
    box, _ = _box(_fault(FaultKind.RATE_LIMIT, target="any_tool", on_call=2, times=2))
    results = [box("calculator", ADD).ok for _ in range(4)]
    assert results == [True, False, False, True]
    assert len(box.injector.fired) == 2


def test_faults_are_reproducible():
    def run():
        box, rec = _box(_fault(FaultKind.MISSING_OPTIONAL_FIELD, target="customer_lookup"))
        box("customer_lookup", {"customer_id": "C-42"})
        return rec.events

    assert run() == run()


def test_max_calls_budget():
    box, _ = _box(max_calls=1)
    assert box("calculator", ADD).ok
    assert box("calculator", ADD).error_type == "tool_budget_exceeded"


class _BrokenEnv(Environment):
    def tool_specs(self):
        return ADAPTER.reset_environment("t1", 0).tool_specs()

    def call_tool(self, name: str, args: Any) -> Any:
        raise EnvironmentFailure("backend down")

    def state_snapshot(self):
        return {}


def test_environment_failure_is_recorded_and_raised():
    box, rec = _box(env=_BrokenEnv())
    with pytest.raises(EnvironmentFailure):
        box("calculator", ADD)
    assert any(e.error_type == "environment_failure" for e in rec.events)


def test_conditions_from_repo_fault_config():
    cfg = load_config(ROOT / "configs/faults/faults_v1.yaml", root=ROOT).config
    conds = fault_conditions_from_config(cfg, seed=4)
    assert {c.kind for c in conds} >= {FaultKind.TIMEOUT, FaultKind.MALFORMED_JSON}
    assert all(not c.alters_grader_truth for c in conds)
