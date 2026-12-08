"""Offline failure-predictor baseline (Task 5.6).

A small L2-regularised logistic regression (Newton/IRLS in pure Python, fixed
iterations, no randomness) that predicts ``eventual_failure`` from ``FeatureRow`` s at one
checkpoint. Leakage safeguards:

* **grouped split by task** — a task's runs (all repeats and conditions) are
  either all in training or all in test (``grouped_split``);
* the training rows define the feature standardisation; test rows never
  influence fitted parameters;
* only the versioned causal feature set (``FEATURE_NAMES``) is accepted — rows
  with extra or missing features are rejected; all rows must come from the same
  checkpoint and the same confidence channel (or none);
* rows without an agent-attempt label (grader/environment errors) are dropped.

``fit_failure_predictor`` returns a ``FailurePredictor`` model card with the
train/test task ids, coefficients, and test metrics (AUROC of risk vs. failure,
Brier score, base rate). Metrics are ``None`` when undefined, never 0.
"""

from __future__ import annotations

import math
import random
from collections.abc import Sequence

from agentproof.domain.base import DomainModel, sha256_hex
from agentproof.prediction.features import FEATURE_NAMES, FEATURE_VERSION, FeatureRow
from agentproof.reliability.calibration import brier_score
from agentproof.reliability.discrimination import auroc

MODEL_ID = "logistic_irls"
MODEL_VERSION = 1


class LeakageError(ValueError):
    """Training data would leak information across the split or from the future."""


def grouped_split(
    rows: Sequence[FeatureRow], test_fraction: float = 0.3, seed: int = 0
) -> tuple[list[FeatureRow], list[FeatureRow]]:
    if not 0 < test_fraction < 1:
        raise ValueError("test_fraction must be in (0, 1)")
    tasks = sorted({r.task_id for r in rows})
    if len(tasks) < 2:
        raise LeakageError("need at least two tasks for a grouped split")
    random.Random(seed).shuffle(tasks)
    n_test = min(len(tasks) - 1, max(1, round(len(tasks) * test_fraction)))
    test_tasks = set(tasks[:n_test])
    return (
        [r for r in rows if r.task_id not in test_tasks],
        [r for r in rows if r.task_id in test_tasks],
    )


def _check_rows(rows: Sequence[FeatureRow]) -> list[FeatureRow]:
    labelled = [r for r in rows if r.eventual_failure is not None]
    if not labelled:
        raise ValueError("no labelled rows")
    if {r.checkpoint for r in labelled} != {labelled[0].checkpoint}:
        raise LeakageError("rows come from different checkpoints")
    if {r.feature_version for r in labelled} != {FEATURE_VERSION}:
        raise LeakageError("unsupported feature version")
    channels = {r.confidence_channel for r in labelled if r.confidence_channel is not None}
    if len(channels) > 1:
        raise LeakageError(f"mixed confidence channels: {sorted(channels)}")
    for r in labelled:
        if set(r.features) != set(FEATURE_NAMES):
            raise LeakageError(f"row {r.run_id} has non-causal or missing features")
    return labelled


Vector = list[float]


def _matrix(rows: Sequence[FeatureRow]) -> list[Vector]:
    return [[float(r.features[n]) for n in FEATURE_NAMES] for r in rows]


def _sigmoid(z: float) -> float:
    return 1.0 / (1.0 + math.exp(-max(min(z, 50.0), -50.0)))


def _solve(a: list[Vector], b: Vector) -> Vector:
    """Gaussian elimination with partial pivoting (small dense systems)."""
    n = len(b)
    m = [row[:] + [b[i]] for i, row in enumerate(a)]
    for col in range(n):
        pivot = max(range(col, n), key=lambda r: abs(m[r][col]))
        m[col], m[pivot] = m[pivot], m[col]
        if abs(m[col][col]) < 1e-15:
            raise ValueError("singular system")
        for r in range(col + 1, n):
            f = m[r][col] / m[col][col]
            if f:
                for c in range(col, n + 1):
                    m[r][c] -= f * m[col][c]
    x = [0.0] * n
    for r in range(n - 1, -1, -1):
        x[r] = (m[r][n] - sum(m[r][c] * x[c] for c in range(r + 1, n))) / m[r][r]
    return x


class FailurePredictor(DomainModel):
    model_id: str = MODEL_ID
    model_version: int = MODEL_VERSION
    feature_version: int = FEATURE_VERSION
    checkpoint: str
    confidence_channel: str | None
    l2: float
    feature_names: tuple[str, ...] = FEATURE_NAMES
    means: tuple[float, ...]
    scales: tuple[float, ...]
    coefficients: tuple[float, ...]
    intercept: float
    train_tasks: tuple[str, ...]
    test_tasks: tuple[str, ...]
    n_train: int
    n_test: int
    test_base_rate: float | None
    test_auroc: float | None
    test_brier: float | None

    def risk(self, row: FeatureRow) -> float:
        if row.checkpoint != self.checkpoint:
            raise LeakageError("row from a different checkpoint")
        logit = self.intercept + sum(
            (row.features[n] - mu) / sd * w
            for n, mu, sd, w in zip(
                self.feature_names, self.means, self.scales, self.coefficients, strict=True
            )
        )
        return _sigmoid(logit)

    def card_hash(self) -> str:
        return sha256_hex(self)


def _fit_logistic(x: list[Vector], y: Vector, l2: float, iters: int = 50) -> Vector:
    rows = [[*xi, 1.0] for xi in x]
    d = len(rows[0])
    w = [0.0] * d
    for _ in range(iters):
        p = [_sigmoid(sum(a * b for a, b in zip(xi, w, strict=True))) for xi in rows]
        grad = [
            sum((p[i] - y[i]) * rows[i][j] for i in range(len(rows)))
            + (l2 * w[j] if j < d - 1 else 0.0)
            for j in range(d)
        ]
        hess = [
            [
                sum(rows[i][j] * rows[i][k] * p[i] * (1 - p[i]) for i in range(len(rows)))
                + (l2 if j == k and j < d - 1 else 0.0)
                + (1e-9 if j == k else 0.0)
                for k in range(d)
            ]
            for j in range(d)
        ]
        step = _solve(hess, grad)
        w = [wj - sj for wj, sj in zip(w, step, strict=True)]
        if max(abs(sj) for sj in step) < 1e-10:
            break
    return w


def fit_failure_predictor(
    train: Sequence[FeatureRow], test: Sequence[FeatureRow] = (), *, l2: float = 1.0
) -> FailurePredictor:
    if l2 <= 0:
        raise ValueError("l2 must be positive")
    train_rows = _check_rows(train)
    test_rows = _check_rows(test) if test else []
    overlap = {r.task_id for r in train_rows} & {r.task_id for r in test_rows}
    if overlap:
        raise LeakageError(f"tasks in both train and test: {sorted(overlap)}")
    if test_rows and test_rows[0].checkpoint != train_rows[0].checkpoint:
        raise LeakageError("train and test checkpoints differ")
    channels = {
        r.confidence_channel for r in [*train_rows, *test_rows] if r.confidence_channel is not None
    }
    if len(channels) > 1:
        raise LeakageError(f"mixed confidence channels: {sorted(channels)}")
    x = _matrix(train_rows)
    y = [1.0 if r.eventual_failure else 0.0 for r in train_rows]
    n = len(x)
    means = [sum(col) / n for col in zip(*x, strict=True)]
    scales = [
        math.sqrt(sum((v - mu) ** 2 for v in col) / n) or 1.0
        for col, mu in zip(zip(*x, strict=True), means, strict=True)
    ]
    z = [[(v - mu) / sd for v, mu, sd in zip(xi, means, scales, strict=True)] for xi in x]
    w = _fit_logistic(z, y, l2)
    model = FailurePredictor(
        checkpoint=train_rows[0].checkpoint,
        confidence_channel=next(iter(channels), None),
        l2=l2,
        means=tuple(float(v) for v in means),
        scales=tuple(float(v) for v in scales),
        coefficients=tuple(float(v) for v in w[:-1]),
        intercept=float(w[-1]),
        train_tasks=tuple(sorted({r.task_id for r in train_rows})),
        test_tasks=tuple(sorted({r.task_id for r in test_rows})),
        n_train=len(train_rows),
        n_test=len(test_rows),
        test_base_rate=None,
        test_auroc=None,
        test_brier=None,
    )
    if not test_rows:
        return model
    risks = [model.risk(r) for r in test_rows]
    failures = [bool(r.eventual_failure) for r in test_rows]
    # AUROC of risk for detecting failure (failure is the positive class).
    return model.model_copy(
        update={
            "test_base_rate": sum(failures) / len(failures),
            "test_auroc": auroc(risks, failures).auroc,
            "test_brier": brier_score(risks, failures),
        }
    )
