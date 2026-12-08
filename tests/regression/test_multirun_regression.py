import json

from agentproof.reliability.regression_fixture import diff_snapshots, fixture_snapshot
from tests.regression.multirun_study import FIXTURE_PATH, run_fixture_study


def test_repeated_run_metrics_match_frozen_fixture(tmp_path):
    expected = json.loads(FIXTURE_PATH.read_text())
    actual = json.loads(json.dumps(fixture_snapshot(run_fixture_study(tmp_path))))
    diffs = diff_snapshots(expected, actual)
    assert not diffs, (
        "Unexplained repeated-run reliability drift. If intentional, run "
        "`python scripts/update_multirun_fixture.py` and explain it in the commit:\n"
        + "\n".join(diffs[:20])
    )


def test_fixture_shows_pass_at_k_vs_all_k_gap():
    summaries = json.loads(FIXTURE_PATH.read_text())["summaries"]
    base = summaries["p=baseline;f=baseline;r=none"]
    assert base["pass_at_5"] > base["pass_hat_5"]


def test_diff_detects_drift():
    a = {"x": {"y": [1, 2]}, "z": 1}
    assert diff_snapshots(a, a) == []
    assert diff_snapshots(a, {"x": {"y": [1, 3]}, "z": 1}) == [".x.y[1]: expected 2, got 3"]
    assert diff_snapshots(a, {"x": {"y": [1, 2]}}) == [".z: missing on one side"]
