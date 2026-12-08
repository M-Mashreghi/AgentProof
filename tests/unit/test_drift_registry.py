from datetime import date
from decimal import Decimal

import pytest

from agentproof.domain import OutcomeClass
from agentproof.evaluation.longitudinal import (
    DriftRegistry,
    DriftRegistryError,
    DriftSnapshot,
    StableSlice,
    drift_report,
    slice_from_tasks,
)
from agentproof.reliability.cross_benchmark import TaskStructure, benchmark_profile
from agentproof.reliability.observations import RunObservation

S, F = OutcomeClass.AGENT_SUCCESS, OutcomeClass.AGENT_FAILURE
QA = TaskStructure(scoring="binary", horizon="short", interaction="qa")
SLICE = slice_from_tasks("gaia_stable_v1", "gaia", 1, [f"t{i}" for i in range(6)])


def profile(success_per_task, cost="0.01"):
    obs = []
    for i, task in enumerate(SLICE.task_ids):
        for r in range(4):
            ok = r < success_per_task[i]
            obs.append(
                RunObservation(
                    run_id=f"{task}_{r}",
                    task_id=task,
                    condition_key="b",
                    repeat_index=r,
                    seed=r,
                    outcome=S if ok else F,
                    cost_usd=Decimal(cost),
                )
            )
    return benchmark_profile("gaia", 1, "agent_x", QA, obs, k=2, n_boot=200)


def snap(sid, day, succ, *, model_version="2026-01", pricing="p_v1", grader="g@1", cost="0.01"):
    return DriftSnapshot.from_profile(
        profile(succ, cost),
        SLICE,
        snapshot_id=sid,
        evaluated_on=date(2026, day, 1),
        agent_unit_hash="u1",
        model_id="m",
        model_version=model_version,
        environment_version=1,
        grader=grader,
        pricing_table_id=pricing,
    )


def test_registry_is_append_only_and_reloads(tmp_path):
    reg = DriftRegistry(tmp_path / "drift.jsonl")
    reg.register_slice(SLICE)
    reg.register_slice(SLICE)  # idempotent
    reg.record(snap("s1", 1, [4] * 6))
    with pytest.raises(DriftRegistryError, match="duplicate"):
        reg.record(snap("s1", 2, [4] * 6))
    with pytest.raises(DriftRegistryError, match="frozen"):
        reg.register_slice(slice_from_tasks("gaia_stable_v1", "gaia", 1, ["t0"]))
    again = DriftRegistry(tmp_path / "drift.jsonl")
    assert again.slices == reg.slices and again.snapshots == reg.snapshots
    assert len((tmp_path / "drift.jsonl").read_text().splitlines()) == 2


def test_snapshot_must_match_slice_definition(tmp_path):
    reg = DriftRegistry(tmp_path / "d.jsonl")
    reg.register_slice(SLICE)
    bad = snap("s1", 1, [4] * 6).model_copy(update={"slice_hash": "0" * 64})
    with pytest.raises(DriftRegistryError, match="different slice"):
        reg.record(bad)
    with pytest.raises(ValueError):
        StableSlice(slice_id="x", benchmark_id="b", benchmark_version=1, task_ids=("b", "a"))


def test_drift_is_classified_by_what_changed(tmp_path):
    reg = DriftRegistry(tmp_path / "d.jsonl")
    reg.register_slice(SLICE)
    reg.record(snap("jan", 1, [4] * 6))
    reg.record(snap("feb", 2, [4] * 6))  # nothing changed, same result
    reg.record(snap("mar", 3, [1] * 6))  # silent drop: unexplained
    reg.record(snap("apr", 4, [4] * 6, model_version="2026-04"))  # model update: explained
    reg.record(snap("may", 5, [4] * 6, model_version="2026-04", grader="g@2"))  # break
    report = drift_report(reg, "gaia_stable_v1", "agent_x", tolerance=0.05)
    assert [e.classification for e in report.events] == [
        "stable",
        "unexplained_drift",
        "explained_drift",
        "series_break",
    ]
    assert report.events[1].delta == pytest.approx(-0.75)
    assert report.events[1].ci_overlap is False
    assert report.events[2].changed == ("model_version",)
    assert report.events[3].changed == ("grader",)
    assert [p[1] for p in report.points] == [1.0, 1.0, 0.25, 1.0, 1.0]


def test_cost_drift_is_attributed_to_pricing_changes(tmp_path):
    reg = DriftRegistry(tmp_path / "d.jsonl")
    reg.register_slice(SLICE)
    reg.record(snap("a", 1, [4] * 6))
    reg.record(snap("b", 2, [4] * 6, cost="0.02", pricing="p_v2"))
    reg.record(snap("c", 3, [4] * 6, cost="0.03", pricing="p_v2"))
    ev = drift_report(reg, "gaia_stable_v1", "agent_x").cost_events
    assert ev[0].classification == "explained_drift" and ev[0].changed == ("pricing_table_id",)
    assert ev[1].classification == "unexplained_drift" and ev[1].delta == pytest.approx(0.5)


def test_unknown_series_is_an_error(tmp_path):
    reg = DriftRegistry(tmp_path / "d.jsonl")
    with pytest.raises(DriftRegistryError):
        drift_report(reg, "nope", "agent_x")
