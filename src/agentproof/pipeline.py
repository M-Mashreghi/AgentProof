"""API-free evaluation pipeline behind the CLI (Task 8.10).

Every step writes or reads immutable run artifacts under one artifact root, so
the dashboard can open the results directly. Only the deterministic mock agent
is available here (no paid APIs); live provider adapters are out of scope.

* ``run_eval`` — repeated-run study (baseline plus optional fault conditions);
* ``run_robustness`` — matched perturbation arms (format change, distractors);
* ``run_recovery`` — matched recovery experiment under a persistent fault;
* ``reliability_json`` / ``build_report`` — read-only summaries per dimension;
* ``run_demo`` — all of the above on the synthetic benchmark, plus a drift
  registry snapshot, producing dashboard-ready artifacts.
"""

from __future__ import annotations

import json
import subprocess
from collections.abc import Callable, Sequence
from datetime import date
from decimal import Decimal
from pathlib import Path
from typing import Any

from agentproof.agents import DeterministicMockAgent, MockScript
from agentproof.agents.base import AgentAdapter
from agentproof.benchmarks.base import BenchmarkAdapter, create_adapter
from agentproof.benchmarks.file_tasks import FileTaskAdapter
from agentproof.config.loader import load_config
from agentproof.config.models import AgentConfig, BenchmarkConfig
from agentproof.dashboard.store import EvaluationStore
from agentproof.dashboard.views.capability import capability_view, conditions
from agentproof.dashboard.views.economics import cost_rows, frontier_groups
from agentproof.dashboard.views.recovery_safety import recovery_safety_view
from agentproof.dashboard.views.robustness import assign_arms, robustness_view
from agentproof.domain.agent_unit import AgentEvaluationUnit
from agentproof.domain.conditions import FaultCondition, FaultKind
from agentproof.evaluation.longitudinal import DriftRegistry, DriftSnapshot, slice_from_tasks
from agentproof.evaluation.robustness import MatchedRobustnessStudy
from agentproof.evaluation.study import BASELINE, RepeatedRunStudy, StudyCondition
from agentproof.faults.payload import PAYLOAD_KINDS, payload_fault
from agentproof.faults.transport import TRANSPORT_KINDS, transport_fault
from agentproof.perturbations.distractors import DistractorContext
from agentproof.perturbations.structural import FormatChange
from agentproof.recovery.abstention import SelectiveAbstentionPolicy
from agentproof.recovery.base import RecoveryPolicy
from agentproof.recovery.experiment import run_matched_recovery
from agentproof.recovery.retry import ReplanPolicy, RetryPolicy
from agentproof.recovery.verifier import RuleVerifier, VerifierThenRetryPolicy
from agentproof.reliability.cross_benchmark import TaskStructure, benchmark_profile
from agentproof.runs import ArtifactRegistry, RunScheduler, SingleRunOrchestrator
from agentproof.trajectories import ManualClock

REPO_ROOT = Path(__file__).resolve().parents[2]
DEFAULT_SCRIPT = "examples/mock_agent_script.json"
DEMO_TOOL_COST = Decimal("0.0005")
POLICIES: dict[str, Callable[[], RecoveryPolicy]] = {
    "retry": RetryPolicy,
    "replan": ReplanPolicy,
    "verifier": lambda: VerifierThenRetryPolicy(RuleVerifier()),
    "abstain": lambda: SelectiveAbstentionPolicy(0.95, signal="confidence"),
}


class PipelineError(RuntimeError):
    """Configuration or infrastructure problem (CLI exit code 3)."""


class IntegrityError(RuntimeError):
    """Artifact or benchmark-integrity guard failure (CLI exit code 4)."""


def code_commit(root: Path = REPO_ROOT) -> str | None:
    try:
        out = subprocess.run(
            ["git", "rev-parse", "HEAD"], cwd=root, capture_output=True, text=True, check=True
        )
    except (OSError, subprocess.CalledProcessError):
        return None
    return out.stdout.strip() or None


def parse_fault(spec: str, seed: int = 0, times: int = 1) -> FaultCondition:
    """``kind[:target]`` e.g. ``http_500:calculator`` or ``malformed_json``."""
    kind_name, _, target = spec.partition(":")
    try:
        kind = FaultKind(kind_name)
    except ValueError:
        raise PipelineError(f"unknown fault kind {kind_name!r}") from None
    kwargs: dict[str, Any] = {"seed": seed, "times": times}
    if target:
        kwargs["target"] = target
    if kind in TRANSPORT_KINDS:
        return transport_fault(kind, **kwargs)
    if kind in PAYLOAD_KINDS:
        return payload_fault(kind, **kwargs)
    raise PipelineError(f"fault kind {kind_name!r} is not supported by the CLI")


def load_benchmark(path: str | Path, root: Path = REPO_ROOT) -> BenchmarkAdapter:
    try:
        config = load_config(path, root=root).config
    except Exception as exc:  # noqa: BLE001 - surfaced as a configuration error
        raise PipelineError(f"invalid benchmark config {path}: {exc}") from exc
    if not isinstance(config, BenchmarkConfig):
        raise PipelineError(f"{path} is not a benchmark config")
    try:
        return create_adapter(config, root=root)
    except Exception as exc:  # noqa: BLE001
        raise PipelineError(f"cannot create adapter for {path}: {exc}") from exc


def agent_factory(
    agent_config: str | Path | None, script: str | Path, root: Path = REPO_ROOT
) -> Callable[[], AgentAdapter]:
    mock_script = MockScript.from_file(root / script)
    unit: AgentEvaluationUnit | None = None
    if agent_config is not None:
        try:
            config = load_config(agent_config, root=root).config
        except Exception as exc:  # noqa: BLE001 - surfaced as a configuration error
            raise PipelineError(f"invalid agent config {agent_config}: {exc}") from exc
        if not isinstance(config, AgentConfig):
            raise PipelineError(f"{agent_config} is not an agent config")
        if config.model.provider != "mock":
            raise PipelineError(
                "only provider 'mock' runs in the API-free build; live provider adapters "
                "are not part of this CLI"
            )
        unit = AgentEvaluationUnit.from_agent_config(config)
    return lambda: DeterministicMockAgent(mock_script, unit)


def _orchestrator(
    adapter: BenchmarkAdapter, out: Path, study_id: str, **kw: Any
) -> SingleRunOrchestrator:
    return SingleRunOrchestrator(
        adapter,
        ArtifactRegistry(out),
        study_id=study_id,
        clock_factory=ManualClock,
        code_commit=code_commit(),
        **kw,
    )


def _task_ids(adapter: BenchmarkAdapter) -> tuple[str, ...]:
    return tuple(t.task_id for t in adapter.list_tasks())


def run_eval(
    benchmark: str | Path,
    out: Path,
    *,
    study_id: str,
    runs: int = 5,
    base_seed: int = 0,
    faults: Sequence[str] = (),
    agent_config: str | Path | None = None,
    script: str | Path = DEFAULT_SCRIPT,
    tool_cost_usd: Decimal | None = None,
) -> int:
    adapter = load_benchmark(benchmark)
    conditions_: list[StudyCondition] = [BASELINE]
    for i, spec in enumerate(faults):
        conditions_.append(
            StudyCondition(name=f"fault_{i}", faults=(parse_fault(spec, seed=base_seed + i),))
        )
    tool_costs = None
    if tool_cost_usd is not None:
        tool_costs = {
            t.name: tool_cost_usd
            for t in adapter.reset_environment(_task_ids(adapter)[0], 0).tool_specs()
        }
    orch = _orchestrator(
        adapter,
        out,
        study_id,
        tool_costs=tool_costs,
        model_cost_fn=(lambda usage: Decimal(0)) if tool_cost_usd is not None else None,
        runtime_cost_usd=Decimal(0) if tool_cost_usd is not None else None,
        pricing_table_id="example_pricing_v1" if tool_cost_usd is not None else None,
    )
    study = RepeatedRunStudy(
        study_id=study_id,
        task_ids=_task_ids(adapter),
        runs_per_task=runs,
        base_seed=base_seed,
        conditions=tuple(conditions_),
    )
    report = RunScheduler(orch, agent_factory(agent_config, script)).execute(study.requests())
    return len(report.records())


def run_robustness(
    benchmark: str | Path,
    out: Path,
    *,
    study_id: str,
    runs: int = 3,
    base_seed: int = 0,
    agent_config: str | Path | None = None,
    script: str | Path = DEFAULT_SCRIPT,
) -> int:
    adapter = load_benchmark(benchmark)
    study = MatchedRobustnessStudy(
        study_id=study_id,
        task_ids=_task_ids(adapter),
        runs_per_task=runs,
        arms={"format": FormatChange(), "distractor": DistractorContext()},
        base_seed=base_seed,
    )
    if not isinstance(adapter, FileTaskAdapter):
        raise PipelineError("robustness studies need a file-task adapter with a local grader")
    plan = study.build(
        adapter.task_context,
        adapter._hidden_state,
        grader=adapter.grader,
        reference_output_for=lambda ref: adapter._hidden_state(ref).expected,
        metadata=adapter.benchmark_metadata(),
    )
    orch = _orchestrator(adapter, out, study_id, variants=plan.variant_map())
    report = RunScheduler(orch, agent_factory(agent_config, script)).execute(plan.requests())
    return len(report.records())


def run_recovery(
    benchmark: str | Path,
    out: Path,
    *,
    study_id: str,
    policies: Sequence[str] = ("retry", "verifier", "abstain"),
    runs: int = 3,
    base_seed: int = 0,
    fault: str = "http_500",
    agent_config: str | Path | None = None,
    script: str | Path = DEFAULT_SCRIPT,
) -> int:
    unknown = sorted(set(policies) - set(POLICIES))
    if unknown:
        raise PipelineError(f"unknown recovery policies {unknown}; choose from {sorted(POLICIES)}")
    adapter = load_benchmark(benchmark)
    condition = StudyCondition(
        name="recovery_fault",
        faults=(parse_fault(fault, seed=base_seed, times=5),),
    )
    requests = RepeatedRunStudy(
        study_id=study_id,
        task_ids=_task_ids(adapter),
        runs_per_task=runs,
        base_seed=base_seed,
        conditions=(condition,),
    ).requests()
    orch = _orchestrator(adapter, out, study_id)
    result = run_matched_recovery(
        orch,
        agent_factory(agent_config, script),
        requests,
        {name: POLICIES[name]() for name in policies},
    )
    return len(result.base) + sum(len(e) for e in result.episodes.values())


def _store(out: Path) -> EvaluationStore:
    store = EvaluationStore(out)
    store.evaluations()
    if store.integrity_errors:
        raise IntegrityError(f"{len(store.integrity_errors)} artifact integrity errors")
    return store


def reliability_json(out: Path, study_id: str | None = None) -> dict[str, Any]:
    store = _store(out)
    result: dict[str, Any] = {}
    for ev in store.evaluations():
        if study_id and ev.study_id != study_id:
            continue
        obs = store.observations(ev.key)
        result[ev.key] = {
            c: [dict(r) for r in capability_view(obs, c).metric_rows] for c in conditions(obs)
        }
    return result


def build_report(out: Path, report_dir: Path) -> Path:
    """Write ``report.json`` and ``report.md`` (dimension by dimension, no single score)."""
    store = _store(out)
    report: dict[str, Any] = {"evaluations": []}
    lines = [
        "# AgentProof evaluation report",
        "",
        "Every reliability dimension is reported separately; there is no aggregate score.",
        "",
    ]
    for ev in store.evaluations():
        obs = store.observations(ev.key)
        entry: dict[str, Any] = {"summary": ev.model_dump(mode="json"), "conditions": {}}
        lines += [
            f"## {ev.study_id} · {ev.benchmark} · {ev.agent_label}",
            "",
            f"- grader: {ev.grader}; agent unit: `{ev.agent_unit_hash[:16]}`; "
            f"runs: {ev.n_runs}; tasks: {ev.n_tasks}; code: {', '.join(ev.code_commits)}",
            "",
        ]
        for cond in conditions(obs):
            view = capability_view(obs, cond)
            entry["conditions"][cond] = [dict(r) for r in view.metric_rows]
            lines += [
                f"### Condition `{cond}`",
                "",
                "| metric | dimension | value | defined |",
                "|---|---|---|---|",
            ]
            lines += [
                f"| {r['metric']} | {r['dimension']} | {r['value']} | {r['defined_tasks']} |"
                for r in view.metric_rows
            ]
            lines.append("")
        arm_of, provenance = assign_arms(store, ev.key)
        if len(provenance) > 1 and any(p.arm == "baseline" for p in provenance):
            rob = robustness_view(obs, arm_of, provenance)
            entry["robustness"] = [dict(r) for r in rob.arms]
            lines += [
                "### Robustness (matched pairs)",
                "",
                "| arm | kind | pairs | degradation |",
                "|---|---|---|---|",
            ]
            lines += [
                f"| {r['arm']} | {r['kind']} | {r['pairs']} | {r['degradation']} |"
                for r in rob.arms
            ]
            lines.append("")
        rs = recovery_safety_view(store, ev.key)
        entry["recovery"] = [dict(r) for r in rs.recovery]
        entry["safety"] = [dict(r) for r in rs.safety]
        if rs.recovery:
            lines += [
                "### Recovery",
                "",
                "| policy | pairs | net gain | coverage |",
                "|---|---|---|---|",
            ]
            lines += [
                f"| {r['policy']} | {r['n_pairs']} | {r['net_gain']} | {r['recovery_coverage']} |"
                for r in rs.recovery
            ]
            lines.append("")
        entry["cost"] = cost_rows(obs, store.runs(ev.key))
        report["evaluations"].append(entry)
    report["frontiers"] = [g.model_dump(mode="json") for g in frontier_groups(store)]
    report_dir.mkdir(parents=True, exist_ok=True)
    (report_dir / "report.json").write_text(
        json.dumps(report, indent=2, sort_keys=True, default=str) + "\n", encoding="utf-8"
    )
    path = report_dir / "report.md"
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return path


def run_demo(out: Path, *, runs: int = 3) -> dict[str, Any]:
    """API-free end-to-end demo on the synthetic benchmark."""
    bench = "configs/benchmarks/synthetic.yaml"
    if (out / "runs").exists() and any((out / "runs").iterdir()):
        raise PipelineError(f"{out / 'runs'} already holds artifacts; use a fresh --out")
    counts = {
        "eval": run_eval(
            bench,
            out / "runs",
            study_id="demo_eval",
            runs=runs,
            faults=("http_500:calculator", "malformed_json"),
            tool_cost_usd=DEMO_TOOL_COST,
        ),
        "robustness": run_robustness(bench, out / "runs", study_id="demo_robustness", runs=runs),
        "recovery": run_recovery(bench, out / "runs", study_id="demo_recovery", runs=runs),
    }
    store = _store(out / "runs")
    ev = next(e for e in store.evaluations() if e.study_id == "demo_eval")
    obs = [o for o in store.observations(ev.key) if o.condition_key == ev.conditions[0]]
    profile = benchmark_profile(
        "synthetic_reliability",
        1,
        ev.agent_label.replace("@", "_"),
        TaskStructure(scoring="binary", horizon="short", interaction="tool"),
        obs,
        n_boot=200,
    )
    registry = DriftRegistry(out / "drift_registry.jsonl")
    stable = registry.register_slice(
        slice_from_tasks("synthetic_all_v1", "synthetic_reliability", 1, {o.task_id for o in obs})
    )
    snapshot_id = f"demo_{ev.agent_unit_hash[:8]}_{len(registry.snapshots)}"
    registry.record(
        DriftSnapshot.from_profile(
            profile,
            stable,
            snapshot_id=snapshot_id,
            evaluated_on=date(2026, 1, 1),
            agent_unit_hash=ev.agent_unit_hash,
            model_id="mock",
            model_version=None,
            environment_version=1,
            grader=ev.grader,
            pricing_table_id="example_pricing_v1",
        )
    )
    report = build_report(out / "runs", out / "report")
    return {
        "runs": counts,
        "report": str(report),
        "artifacts": str(out / "runs"),
        "drift_registry": str(out / "drift_registry.jsonl"),
    }
