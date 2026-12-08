import random

import pytest

from agentproof.prediction.features import FEATURE_NAMES, FeatureRow
from agentproof.prediction.model import (
    LeakageError,
    fit_failure_predictor,
    grouped_split,
)


def row(task, i, errors, failed, checkpoint="tool_results_2", channel=None, **extra):
    feats = dict.fromkeys(FEATURE_NAMES, 0.0)
    feats.update(
        n_tool_calls=2.0,
        n_tool_errors=float(errors),
        trailing_errors=float(errors),
        elapsed_s=1.0 + i % 3,
    )
    feats.update(extra)
    return FeatureRow(
        run_id=f"run_{task}_{i}",
        task_id=task,
        condition_key="k",
        checkpoint=checkpoint,
        features=feats,
        confidence_channel=channel,
        eventual_failure=failed,
    )


def dataset(n_tasks=12, k=6, seed=1):
    rng = random.Random(seed)
    rows = []
    for t in range(n_tasks):
        for i in range(k):
            errors = rng.choice([0, 0, 1, 2])
            failed = rng.random() < (0.15 + 0.35 * errors)
            rows.append(row(f"t{t:02d}", i, errors, failed))
    rows.append(row("t00", 99, 0, None))  # grader error: unlabelled, dropped
    return rows


def test_grouped_split_keeps_tasks_together():
    train, test = grouped_split(dataset(), test_fraction=0.3, seed=4)
    assert not {r.task_id for r in train} & {r.task_id for r in test}
    assert len({r.task_id for r in test}) == 4
    assert grouped_split(dataset(), 0.3, 4) == (train, test)


def test_fit_is_deterministic_and_learns_signal():
    train, test = grouped_split(dataset(), 0.3, 4)
    model = fit_failure_predictor(train, test)
    again = fit_failure_predictor(train, test)
    assert model.card_hash() == again.card_hash()
    assert model.n_train == sum(1 for r in train if r.eventual_failure is not None)
    assert model.test_auroc is not None and model.test_auroc > 0.6
    assert 0 <= model.test_brier <= 1
    assert model.risk(row("x", 0, 2, None)) > model.risk(row("x", 0, 0, None))
    assert set(model.train_tasks).isdisjoint(model.test_tasks)


def test_leakage_guards():
    train, test = grouped_split(dataset(), 0.3, 4)
    with pytest.raises(LeakageError, match="both train and test"):
        fit_failure_predictor(train, test + [row(train[0].task_id, 50, 1, True)])
    with pytest.raises(LeakageError, match="different checkpoints"):
        fit_failure_predictor(train + [row("t99", 0, 1, True, checkpoint="events_3")])
    bad = row("t98", 0, 1, True)
    bad = bad.model_copy(update={"features": {**bad.features, "final_output_correct": 1.0}})
    with pytest.raises(LeakageError, match="non-causal"):
        fit_failure_predictor([*train, bad])
    with pytest.raises(LeakageError, match="mixed confidence"):
        fit_failure_predictor(
            [
                row("a", 0, 0, True, channel="self_reported"),
                row("b", 0, 1, False, channel="external_predictor"),
            ]
        )
    with pytest.raises(LeakageError, match="two tasks"):
        grouped_split([row("only", 0, 0, True)])
    with pytest.raises(LeakageError, match="different checkpoint"):
        fit_failure_predictor(train).risk(row("x", 0, 1, None, checkpoint="events_3"))


def test_undefined_metrics_stay_none():
    train, _ = grouped_split(dataset(), 0.3, 4)
    model = fit_failure_predictor(train)
    assert model.test_auroc is None and model.test_brier is None and model.n_test == 0
    all_fail = [row("z1", 0, 1, True), row("z1", 1, 2, True)]
    assert fit_failure_predictor(train, all_fail).test_auroc is None
