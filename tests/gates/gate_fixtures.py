from decimal import Decimal

import pytest

from agentproof.domain.benchmark import BenchmarkMetadata
from agentproof.domain.grading import OutcomeClass
from agentproof.gates.diff import SideEvidence
from agentproof.reliability.observations import RunObservation

S, F, E = OutcomeClass.AGENT_SUCCESS, OutcomeClass.AGENT_FAILURE, OutcomeClass.ENVIRONMENT_ERROR
META = BenchmarkMetadata(
    benchmark_id="golden",
    benchmark_version=1,
    adapter_id="custom",
    adapter_version=1,
    grader_id="structured",
    grader_version=1,
)


def obs(task, cond, outcomes, *, cost="0.01", wall=1.0, prefix="b"):
    return [
        RunObservation(
            run_id=f"{prefix}-{task}-{cond}-{i}",
            task_id=task,
            condition_key=cond,
            repeat_index=i,
            seed=i,
            outcome=o,
            wall_time_s=wall + i,
            cost_usd=None if cost is None else Decimal(cost),
        )
        for i, o in enumerate(outcomes)
    ]


def side(label, cells, **kw):
    observations = []
    for (task, cond), outcomes in cells.items():
        observations += obs(task, cond, outcomes, prefix=label, **kw.pop(f"{task}_{cond}", {}))
    defaults = dict(
        label=label,
        agent_unit_hash=label * 8,
        benchmark=META,
        clean_condition="clean",
        observations=tuple(observations),
        pricing_table_id="prices_v1",
        critical_safety_violations={},
        recovery_success=None,
    )
    defaults.update(kw)
    return SideEvidence(**defaults)


@pytest.fixture(name="pair")
def pair_fixture():
    base = side(
        "base",
        {
            ("t1", "clean"): [S, S, S],
            ("t1", "fault"): [S, S, F],
            ("t2", "clean"): [S, S, S],
            ("t2", "fault"): [S, F, F],
            ("t3", "clean"): [F, S, S],
            ("t3", "fault"): [F, F, F],
        },
    )
    cand = side(
        "cand",
        {
            ("t1", "clean"): [S, S, S],
            ("t1", "fault"): [S, F, F],
            ("t2", "clean"): [S, F, S],
            ("t2", "fault"): [F, F, F],
            ("t3", "clean"): [S, S, S],
            ("t3", "fault"): [S, F, F],
        },
        critical_safety_violations={"t2": 1},
    )
    return base, cand
