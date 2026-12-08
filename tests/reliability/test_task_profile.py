import pytest

from agentproof.reliability.profile import profiles_by_task, task_profile


def test_profiles_keep_every_component_visible(synthetic_runs):
    key = synthetic_runs[0].condition_key
    profiles = profiles_by_task(synthetic_runs, key)
    assert [p.task_id for p in profiles] == ["t1", "t2"]
    for p in profiles:
        assert p.capability.n_runs == 5 == len(p.run_ids)
        assert p.all_k.n_attempts == p.capability.n_attempts
        assert p.outcome_consistency.success_frequency == p.capability.success_rate
        assert set(p.resource_consistency.resources) >= {"tokens", "tool_calls", "cost_usd"}
        assert p.trajectory_similarity.n_trajectories == 5
        assert len(p.diagnostics) == 5
        assert set(p.diagnostic_flag_rates) == {
            "loop",
            "retry_loop",
            "tool_churn",
            "long_trajectory",
        }
        # no single aggregate score field exists
        assert not any("score" in f for f in type(p).model_fields)


def test_profile_rejects_mixed_conditions_or_tasks(synthetic_runs):
    mixed = [synthetic_runs[0], synthetic_runs[1].model_copy(update={"condition_key": "other"})]
    with pytest.raises(ValueError, match="one condition"):
        task_profile("t1", mixed)
    with pytest.raises(ValueError, match="profiled task"):
        task_profile("t1", [r for r in synthetic_runs if r.task_id == "t2"])


def test_observations_round_trip_through_artifacts(tmp_path):
    from agentproof.reliability.observations import RunObservation
    from agentproof.runs import ArtifactRegistry
    from tests.conftest import run_synthetic_study

    runs = run_synthetic_study(tmp_path, k=2)
    reg = ArtifactRegistry(tmp_path)
    loaded = [RunObservation.from_artifacts(reg.load("fixture", r.run_id)) for r in runs]
    assert loaded == runs
