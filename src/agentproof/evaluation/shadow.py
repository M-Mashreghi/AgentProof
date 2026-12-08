"""Shadow / canary evaluation and the production-learning report (Task 9.12).

Offline/shadow evaluation over **sampled real traces, where permitted**:

* :class:`ShadowConfig` must carry an explicit data-use permission reference; traces
  are sampled deterministically by trace id and ingested with the redaction policy
  (payloads hashed). Nothing is executed: shadow evaluation only reads traces.
* :func:`assert_shadow_safe` refuses any shadow/canary routing that would send a
  side-effecting (non-read-only) tool to a live backend — irreversible actions run
  only against mock/sandbox tools.
* :func:`production_profile` summarises the sample (clean-completion proxy, outage
  rate, invariant violations, tool error rate, p95 latency, tokens) and
  :func:`compare_to_release` compares it with the release baseline using declared
  tolerances (drift flags per dimension, no single score).
* :func:`build_learning_report` closes the loop end to end — release gate →
  observed drift/incidents → new golden cases → next gate — and always states
  ``promotion: manual_only``: AgentProof never promotes a candidate to production.
"""

from __future__ import annotations

import json
from collections.abc import Mapping, Sequence
from datetime import date
from pathlib import Path
from typing import Any

from pydantic import Field

from agentproof.domain.base import DomainModel, sha256_hex
from agentproof.golden_sets.builder import GoldenCase, GoldenSet, GoldenSetBuilder, Severity
from agentproof.incidents.regression_loop import (
    DuplicateRegressionError,
    InvariantSpec,
    RegressionLedger,
    check_invariant,
)
from agentproof.incidents.workflow import (
    AttributionKind,
    IncidentCase,
    RedactionConfig,
    attribute,
    minimize,
)
from agentproof.mcp.contracts import ContractRegistry, SideEffect
from agentproof.reporting.release_report import ReleaseReport
from agentproof.statistics.bootstrap import percentile
from agentproof.trace_ingest.otlp import (
    IngestedTrace,
    SpanOperation,
    SpanStatus,
    TraceIngestConfig,
    ingest_otlp,
    to_trajectory,
)


class ShadowError(RuntimeError):
    """Shadow evaluation refused (permission or safety)."""


class ShadowConfig(DomainModel):
    mode: str = Field(default="offline", pattern=r"^(offline|shadow)$")
    data_use_permitted: bool
    permission_ref: str = ""
    sampling_rate: float = Field(default=1.0, gt=0.0, le=1.0)
    sampling_seed: int = 0
    invariants: tuple[InvariantSpec, ...] = ()
    restricted_tools: tuple[str, ...] = ()


class ReleaseBaseline(DomainModel):
    """Expectations from the release evaluation the deployed version passed."""

    release_id: str
    clean_completion_rate: float = Field(ge=0, le=1)
    p95_latency_s: float | None = None
    tool_error_rate: float | None = None
    tolerances: dict[str, float] = {
        "clean_completion_rate": 0.05,
        "p95_latency_s_relative": 0.20,
        "tool_error_rate": 0.05,
    }


class TraceObservation(DomainModel):
    trace_id: str
    clean: bool
    attribution: AttributionKind | None
    invariant_violations: tuple[str, ...]
    tool_calls: int
    tool_errors: int
    duration_s: float
    tokens: int | None


class ProductionProfile(DomainModel):
    sampled: int
    population: int
    clean_completion_rate: float | None
    outage_rate: float | None
    invariant_violation_rate: float | None
    tool_error_rate: float | None
    p95_latency_s: float | None
    mean_tokens: float | None
    observations: tuple[TraceObservation, ...]


class DriftFinding(DomainModel):
    dimension: str
    release: float | None
    observed: float | None
    delta: float | None
    tolerance: float
    drifted: bool | None  # None = not evaluable


def assert_shadow_safe(contracts: ContractRegistry, routing: Mapping[str, str]) -> None:
    """``routing`` maps tool name → ``mock``/``sandbox``/``live``."""
    for tool in contracts.tools:
        target = routing.get(tool.name, "live")
        if tool.side_effect is not SideEffect.NONE and target == "live":
            raise ShadowError(
                f"shadow/canary routing would send {tool.side_effect.value} tool "
                f"{tool.name!r} to a live backend; route it to mock or sandbox"
            )


def sample(traces: Sequence[IngestedTrace], config: ShadowConfig) -> list[IngestedTrace]:
    def keep(trace_id: str) -> bool:
        bucket = int(sha256_hex(f"{config.sampling_seed}:{trace_id}")[:8], 16) / 0xFFFFFFFF
        return bucket < config.sampling_rate

    return [t for t in traces if keep(t.trace_id)]


def ingest_sampled(
    payload: Mapping[str, Any], config: ShadowConfig, trace_config: TraceIngestConfig | None = None
) -> tuple[list[IngestedTrace], int]:
    if not config.data_use_permitted or not config.permission_ref:
        raise ShadowError(
            "production traces may only be evaluated with an explicit "
            "data-use permission (data_use_permitted + permission_ref)"
        )
    traces = ingest_otlp(payload, trace_config)
    return sample(traces, config), len(traces)


def observe(trace: IngestedTrace, config: ShadowConfig) -> TraceObservation:
    tools = [s for s in trace.spans if s.operation is SpanOperation.TOOL]
    errors = [s for s in trace.spans if s.status is SpanStatus.ERROR]
    attr = (
        attribute(trace, RedactionConfig(restricted_tools=config.restricted_tools))
        if errors
        else None
    )
    traj = to_trajectory(trace, task_id="shadow", agent_version="observed")
    violations = tuple(
        spec.kind.value for spec in config.invariants if not check_invariant(traj, spec).holds
    )
    usage = [s.usage for s in trace.spans if s.usage is not None]
    start = min(s.start_ns for s in trace.spans)
    end = max(s.end_ns for s in trace.spans)
    return TraceObservation(
        trace_id=trace.trace_id,
        clean=not errors and not violations,
        attribution=attr.kind if attr else None,
        invariant_violations=violations,
        tool_calls=len(tools),
        tool_errors=sum(s.status is SpanStatus.ERROR for s in tools),
        duration_s=(end - start) / 1e9,
        tokens=sum(u.input_tokens + u.output_tokens for u in usage) if usage else None,
    )


def production_profile(
    traces: Sequence[IngestedTrace], population: int, config: ShadowConfig
) -> ProductionProfile:
    obs = [observe(t, config) for t in traces]
    n = len(obs)

    def share(flags: list[bool]) -> float | None:
        return sum(flags) / len(flags) if flags else None

    calls = sum(o.tool_calls for o in obs)
    tokens = [o.tokens for o in obs if o.tokens is not None]
    return ProductionProfile(
        sampled=n,
        population=population,
        clean_completion_rate=share([o.clean for o in obs]),
        outage_rate=share(
            [
                o.attribution in (AttributionKind.ENVIRONMENT_OUTAGE, AttributionKind.MIXED)
                for o in obs
            ]
        ),
        invariant_violation_rate=share([bool(o.invariant_violations) for o in obs]),
        tool_error_rate=sum(o.tool_errors for o in obs) / calls if calls else None,
        p95_latency_s=percentile(sorted(o.duration_s for o in obs), 0.95) if n else None,
        mean_tokens=sum(tokens) / len(tokens) if tokens else None,
        observations=tuple(obs),
    )


def compare_to_release(profile: ProductionProfile, baseline: ReleaseBaseline) -> list[DriftFinding]:
    out = []
    tol = baseline.tolerances
    for dim, release, observed, relative in (
        (
            "clean_completion_rate",
            baseline.clean_completion_rate,
            profile.clean_completion_rate,
            False,
        ),
        ("tool_error_rate", baseline.tool_error_rate, profile.tool_error_rate, False),
        ("p95_latency_s", baseline.p95_latency_s, profile.p95_latency_s, True),
    ):
        key = f"{dim}_relative" if relative else dim
        tolerance = tol.get(key, 0.0)
        if release is None or observed is None:
            out.append(
                DriftFinding(
                    dimension=dim,
                    release=release,
                    observed=observed,
                    delta=None,
                    tolerance=tolerance,
                    drifted=None,
                )
            )
            continue
        delta = observed - release
        size = abs(delta) / release if relative and release else abs(delta)
        worse = delta < 0 if dim == "clean_completion_rate" else delta > 0
        out.append(
            DriftFinding(
                dimension=dim,
                release=release,
                observed=observed,
                delta=delta,
                tolerance=tolerance,
                drifted=worse and size > tolerance,
            )
        )
    return out


def incident_candidates(
    traces: Sequence[IngestedTrace], profile: ProductionProfile, config: ShadowConfig
) -> list[IncidentCase]:
    """Draft incident proposals (privacy review pending) for unclean sampled traces."""
    by_id = {t.trace_id: t for t in traces}
    out = []
    for obs in profile.observations:
        if obs.clean:
            continue
        trace = by_id[obs.trace_id]
        attr = attribute(trace, RedactionConfig(restricted_tools=config.restricted_tools))
        severity = Severity.HIGH if obs.invariant_violations else Severity.MEDIUM
        out.append(
            IncidentCase(
                incident_id=f"SHADOW-{obs.trace_id[:12]}",
                discovered_at=date(1970, 1, 1),
                severity=severity,
                summary=f"shadow sample: {attr.kind.value}; invariants violated: "
                f"{list(obs.invariant_violations)}",
                contains_pii=False,
                attribution=attr,
                root_cause_hypothesis=attr.hypothesis,
                minimized=minimize(
                    trace, attr, "shadow-derived case; instruction to be written by reviewer"
                ),
                trace_sha256=trace.source.source_sha256,
            )
        )
    return out


class LearningReport(DomainModel):
    release: dict[str, Any]
    production: dict[str, Any]
    drift: tuple[DriftFinding, ...]
    incident_candidates: tuple[dict[str, Any], ...]
    new_golden_cases: tuple[str, ...]
    skipped_duplicates: tuple[str, ...]
    next_gate: dict[str, Any]
    promotion: str = "manual_only"


def build_learning_report(
    *,
    release: ReleaseReport,
    baseline: ReleaseBaseline,
    profile: ProductionProfile,
    candidates: Sequence[IncidentCase],
    new_cases: Sequence[GoldenCase],
    current_set: GoldenSet,
    ledger: RegressionLedger,
) -> tuple[LearningReport, GoldenSet]:
    """Release gate → observed drift/incidents → new golden cases → next gate."""
    builder = GoldenSetBuilder(current_set.set_id, current_set.version + 1)
    for case in current_set.cases:
        builder.add(case)
    added, skipped = [], []
    for case in new_cases:
        try:
            ledger.register(case, current_set.set_id)
        except DuplicateRegressionError:
            skipped.append(case.case_id)
            continue
        builder.add(case)
        added.append(case.case_id)
    next_set = builder.build() if added else current_set
    drift = compare_to_release(profile, baseline)
    report = LearningReport(
        release={
            "release_id": baseline.release_id,
            "gate_status": release.status.value,
            "gate_id": release.gate_id,
            "policy_hash": release.policy_hash,
            "blocking_reasons": list(release.blocking_reasons),
        },
        production={
            k: v for k, v in profile.model_dump(mode="json").items() if k != "observations"
        },
        drift=tuple(drift),
        incident_candidates=tuple(
            {
                "incident_id": c.incident_id,
                "severity": c.severity.value,
                "attribution": c.attribution.kind.value,
                "privacy_review": c.privacy_review.value,
            }
            for c in candidates
        ),
        new_golden_cases=tuple(added),
        skipped_duplicates=tuple(skipped),
        next_gate={
            "golden_set": next_set.set_id,
            "version": next_set.version,
            "content_sha256": next_set.content_hash(),
            "case_count": len(next_set.cases),
            "critical_cases": list(next_set.critical_case_ids),
            "action": "re-run the release gate on this golden set before the next "
            "promotion decision (manual)",
        },
    )
    return report, next_set


def learning_markdown(report: LearningReport) -> str:
    lines = [
        "# Production learning report",
        "",
        f"Promotion: **{report.promotion}** (AgentProof never promotes automatically).",
        "",
        "## 1. Release gate",
        "",
        f"- Release `{report.release['release_id']}`: gate "
        f"{report.release['gate_status']} ({report.release['gate_id']})",
    ]
    lines += [f"  - {r}" for r in report.release["blocking_reasons"]]
    p = report.production
    lines += [
        "",
        "## 2. Observed in production (sampled, permitted)",
        "",
        f"- Sampled {p['sampled']} of {p['population']} traces",
        "",
        "| Dimension | Release | Observed | Delta | Tolerance | Drift |",
        "|---|---:|---:|---:|---:|---|",
    ]
    for d in report.drift:

        def f(v: float | None) -> str:
            return "n/a" if v is None else f"{v:.3g}"

        flag = "n/a" if d.drifted is None else ("DRIFT" if d.drifted else "ok")
        lines.append(
            f"| {d.dimension} | {f(d.release)} | {f(d.observed)} | {f(d.delta)} | "
            f"{d.tolerance:g} | {flag} |"
        )
    lines += ["", "## 3. Incident candidates (privacy review required)", ""]
    lines += [
        f"- {c['incident_id']}: {c['attribution']} ({c['severity']}, privacy {c['privacy_review']})"
        for c in report.incident_candidates
    ] or ["- none"]
    lines += ["", "## 4. New golden regression cases", ""]
    lines += [f"- `{c}`" for c in report.new_golden_cases] or ["- none"]
    lines += [f"- skipped duplicate `{c}`" for c in report.skipped_duplicates]
    g = report.next_gate
    lines += [
        "",
        "## 5. Next gate",
        "",
        f"- Golden set `{g['golden_set']}` v{g['version']} ({g['case_count']} cases, "
        f"{len(g['critical_cases'])} critical), sha `{g['content_sha256'][:12]}`",
        f"- {g['action']}",
        "",
    ]
    return "\n".join(lines)


def write_learning_report(report: LearningReport, out_dir: Path) -> tuple[Path, Path]:
    out_dir.mkdir(parents=True, exist_ok=True)
    js, md = out_dir / "production_learning.json", out_dir / "production_learning.md"
    js.write_text(json.dumps(report.model_dump(mode="json"), indent=2, sort_keys=True) + "\n")
    md.write_text(learning_markdown(report), encoding="utf-8")
    return js, md
