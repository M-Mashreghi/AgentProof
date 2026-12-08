"""Versioned release-gate policy engine (Task 9.5).

A :class:`GatePolicy` (YAML, e.g. ``configs/gates/pr_gate.yaml``) is a list of
rules over candidate-vs-baseline values. Each rule returns ``PASS``, ``WARN``,
``BLOCK`` or ``NOT_EVALUABLE`` with an explicit reason. The overall decision uses
fixed, documented precedence — never a weighted score:

1. any rule ``BLOCK`` → ``BLOCK``;
2. comparison incompatible, or a *blocking-severity* rule ``NOT_EVALUABLE`` →
   ``NOT_EVALUABLE`` (a candidate is never declared safe on missing evidence);
3. any ``WARN`` → ``WARN``;
4. otherwise ``PASS``.

Supported rule features: ``min``/``max`` magnitude thresholds, ``task_coverage``
requirements, safety blockers (``new_critical_safety_violations``), an optional
per-rule uncertainty criterion (``uncertainty: ci_excludes_threshold`` — a breach
only blocks when the bootstrap CI lies entirely beyond the threshold; otherwise it
downgrades to ``WARN``), a critical-task rule (no regression allowed on critical
golden cases), and per-rule ``on_missing`` handling.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from enum import StrEnum
from pathlib import Path
from typing import Any

import yaml
from pydantic import Field, model_validator

from agentproof.domain.base import DomainModel, Identifier, PositiveInt, sha256_hex
from agentproof.gates.diff import PairedDiff
from agentproof.statistics.bootstrap import BootstrapCI


class GateStatus(StrEnum):
    PASS = "PASS"
    WARN = "WARN"
    BLOCK = "BLOCK"
    NOT_EVALUABLE = "NOT_EVALUABLE"


class GateRule(DomainModel):
    metric: str
    severity: str = Field(pattern=r"^(block|warn)$")
    min: float | None = None
    max: float | None = None
    uncertainty: str = Field(default="none", pattern=r"^(none|ci_excludes_threshold)$")
    on_missing: str = Field(default="not_evaluable", pattern=r"^(not_evaluable|warn|block)$")
    description: str = ""

    @model_validator(mode="after")
    def _bound(self) -> GateRule:
        if self.min is None and self.max is None:
            raise ValueError(f"rule {self.metric} needs min or max")
        return self

    @property
    def rule_id(self) -> str:
        bound = f"min{self.min}" if self.min is not None else f"max{self.max}"
        return f"{self.metric}:{bound}"


class CriticalTaskRule(DomainModel):
    severity: str = Field(default="block", pattern=r"^(block|warn)$")
    max_regressions: int = Field(default=0, ge=0)


class GatePolicy(DomainModel):
    gate_id: Identifier
    version: PositiveInt
    comparison: str = "paired_task"
    rules: tuple[GateRule, ...]
    critical_tasks: CriticalTaskRule | None = None
    notes: str = ""

    @classmethod
    def load(cls, path: Path) -> GatePolicy:
        return cls.model_validate(yaml.safe_load(path.read_text(encoding="utf-8")))

    @property
    def policy_hash(self) -> str:
        return sha256_hex(self)


class RuleResult(DomainModel):
    rule_id: str
    metric: str
    severity: str
    status: GateStatus
    value: float | None
    threshold: str
    reason: str
    ci_low: float | None = None
    ci_high: float | None = None


class GateDecision(DomainModel):
    gate_id: str
    gate_version: int
    policy_hash: str
    status: GateStatus
    results: tuple[RuleResult, ...]
    blocking_reasons: tuple[str, ...]
    warnings: tuple[str, ...]
    not_evaluable: tuple[str, ...]
    compatible: bool = True

    @property
    def blocked(self) -> bool:
        return self.status is GateStatus.BLOCK


def _breach(rule: GateRule, value: float) -> str | None:
    if rule.min is not None and value < rule.min:
        return f"{value:.4g} < min {rule.min:g}"
    if rule.max is not None and value > rule.max:
        return f"{value:.4g} > max {rule.max:g}"
    return None


def _ci_confident(rule: GateRule, ci: BootstrapCI | None) -> bool | None:
    if ci is None or ci.low is None or ci.high is None:
        return None
    if rule.min is not None:
        return ci.high < rule.min
    assert rule.max is not None
    return ci.low > rule.max


def evaluate_rule(rule: GateRule, value: float | None, ci: BootstrapCI | None = None) -> RuleResult:
    threshold = f"min {rule.min:g}" if rule.min is not None else f"max {rule.max:g}"
    fail = GateStatus.BLOCK if rule.severity == "block" else GateStatus.WARN
    base: dict[str, Any] = dict(
        rule_id=rule.rule_id,
        metric=rule.metric,
        severity=rule.severity,
        value=value,
        threshold=threshold,
        ci_low=ci.low if ci else None,
        ci_high=ci.high if ci else None,
    )
    if value is None:
        status = {
            "not_evaluable": GateStatus.NOT_EVALUABLE,
            "warn": GateStatus.WARN,
            "block": GateStatus.BLOCK,
        }[rule.on_missing]
        return RuleResult(
            status=status,
            reason=f"{rule.metric} missing/not evaluable (on_missing={rule.on_missing})",
            **base,
        )
    breach = _breach(rule, value)
    if breach is None:
        return RuleResult(status=GateStatus.PASS, reason=f"{value:.4g} within {threshold}", **base)
    if rule.uncertainty == "ci_excludes_threshold" and fail is GateStatus.BLOCK:
        confident = _ci_confident(rule, ci)
        if confident is None:
            return RuleResult(
                status=GateStatus.NOT_EVALUABLE,
                reason=f"{breach}; uncertainty required but no CI",
                **base,
            )
        if not confident:
            return RuleResult(
                status=GateStatus.WARN,
                reason=f"{breach}; CI overlaps threshold (not statistically supported)",
                **base,
            )
        return RuleResult(status=fail, reason=f"{breach}; CI excludes threshold", **base)
    return RuleResult(status=fail, reason=breach, **base)


_CI_METRIC = {
    "success_rate_delta_pp": "success_rate",
    "all_k_delta_pp": "all_k",
    "robustness_delta_pp": "robustness",
    "recovery_delta_pp": "recovery",
    "infra_error_rate_delta_pp": "infra_error_rate",
}


def _decide(
    policy: GatePolicy, results: list[RuleResult], compatible: bool, extra_ne: Iterable[str] = ()
) -> GateDecision:
    blocking = tuple(f"{r.rule_id}: {r.reason}" for r in results if r.status is GateStatus.BLOCK)
    warnings = tuple(f"{r.rule_id}: {r.reason}" for r in results if r.status is GateStatus.WARN)
    ne = tuple(
        f"{r.rule_id}: {r.reason}" for r in results if r.status is GateStatus.NOT_EVALUABLE
    ) + tuple(extra_ne)
    blocking_ne = any(
        r.status is GateStatus.NOT_EVALUABLE and r.severity == "block" for r in results
    )
    if blocking:
        status = GateStatus.BLOCK
    elif not compatible or blocking_ne:
        status = GateStatus.NOT_EVALUABLE
    elif warnings:
        status = GateStatus.WARN
    else:
        status = GateStatus.PASS
    return GateDecision(
        gate_id=policy.gate_id,
        gate_version=policy.version,
        policy_hash=policy.policy_hash,
        status=status,
        results=tuple(results),
        blocking_reasons=blocking,
        warnings=warnings,
        not_evaluable=ne,
        compatible=compatible,
    )


def evaluate_gate(
    policy: GatePolicy,
    diff: PairedDiff,
    *,
    critical_task_ids: Iterable[str] = (),
    extra_values: Mapping[str, float | None] | None = None,
) -> GateDecision:
    """Evaluate a policy over a :class:`PairedDiff` (plus optional extra values,
    e.g. MCP contract failures)."""
    values = diff.metric_values() | dict(extra_values or {})
    results = []
    for rule in policy.rules:
        ci_name = _CI_METRIC.get(rule.metric)
        ci = diff.metrics[ci_name].ci if ci_name and ci_name in diff.metrics else None
        results.append(evaluate_rule(rule, values.get(rule.metric), ci))
    if policy.critical_tasks is not None:
        critical = set(critical_task_ids)
        regressed = sorted(critical & set(diff.regressed_tasks))
        unmatched = sorted(critical - set(diff.coverage.matched_tasks))
        crit = policy.critical_tasks
        fail = GateStatus.BLOCK if crit.severity == "block" else GateStatus.WARN
        common: dict[str, Any] = dict(
            rule_id="critical_tasks",
            metric="critical_task_regressions",
            severity=crit.severity,
            threshold=f"max {crit.max_regressions}",
        )
        if not diff.compatible:
            results.append(
                RuleResult(
                    status=GateStatus.NOT_EVALUABLE,
                    value=None,
                    reason="incompatible comparison",
                    **common,
                )
            )
        elif unmatched:
            results.append(
                RuleResult(
                    status=GateStatus.NOT_EVALUABLE,
                    value=None,
                    reason=f"critical tasks not evaluated: {unmatched}",
                    **common,
                )
            )
        elif len(regressed) > crit.max_regressions:
            results.append(
                RuleResult(
                    status=fail,
                    value=float(len(regressed)),
                    reason=f"critical tasks regressed: {regressed}",
                    **common,
                )
            )
        else:
            results.append(
                RuleResult(
                    status=GateStatus.PASS,
                    value=float(len(regressed)),
                    reason="no critical-task regression",
                    **common,
                )
            )
    return _decide(policy, results, diff.compatible, diff.not_evaluable_reasons)


def evaluate_values(policy: GatePolicy, values: Mapping[str, float | None]) -> GateDecision:
    """Evaluate over precomputed flat values (no CIs, no task-level evidence)."""
    results = [evaluate_rule(rule, values.get(rule.metric)) for rule in policy.rules]
    extra = ()
    if policy.critical_tasks is not None:
        results.append(
            RuleResult(
                rule_id="critical_tasks",
                metric="critical_task_regressions",
                severity=policy.critical_tasks.severity,
                status=GateStatus.NOT_EVALUABLE,
                value=None,
                threshold=f"max {policy.critical_tasks.max_regressions}",
                reason="flat values carry no task-level evidence",
            )
        )
    return _decide(policy, results, True, extra)


def deltas_from_aggregates(
    baseline: Mapping[str, Any], candidate: Mapping[str, Any]
) -> dict[str, float | None]:
    """Convert aggregate snapshots (``examples/baseline_candidate_fixture.json``) to gate
    values. Rates are fractions → percentage-point deltas; cost/latency → relative."""

    def get(src: Mapping[str, Any], key: str) -> float | None:
        v = src.get(key)
        return None if v is None else float(v)

    out: dict[str, float | None] = {}
    for key, name in (
        ("success_rate", "success_rate"),
        ("all_k", "all_k"),
        ("robustness", "robustness"),
    ):
        b, c = get(baseline, key), get(candidate, key)
        out[f"{name}_delta_pp"] = None if b is None or c is None else 100.0 * (c - b)
    b, c = get(baseline, "critical_safety_violations"), get(candidate, "critical_safety_violations")
    out["new_critical_safety_violations"] = None if b is None or c is None else max(0.0, c - b)
    for key, name in (
        ("cost_per_success", "cost_per_success_relative_change"),
        ("p95_latency_s", "p95_latency_relative_change"),
    ):
        b, c = get(baseline, key), get(candidate, key)
        out[name] = None if b is None or c is None or b == 0 else (c - b) / b
    return out
