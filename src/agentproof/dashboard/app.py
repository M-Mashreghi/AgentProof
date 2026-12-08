"""Streamlit dashboard entry point (Task 8.1 shell; tabs added in Tasks 8.2–8.9).

Run with ``streamlit run src/agentproof/dashboard/app.py`` (artifact root from
``AGENTPROOF_ARTIFACTS``, default ``data/runs``). The app is read-only: it
renders view models computed from immutable run artifacts.
"""

from __future__ import annotations

import os
from pathlib import Path

import streamlit as st

from agentproof.dashboard.store import EvaluationStore, EvaluationSummary
from agentproof.dashboard.views.audit import run_audit
from agentproof.dashboard.views.calibration import calibration_view, channels
from agentproof.dashboard.views.capability import capability_view, conditions, run_drilldown
from agentproof.dashboard.views.economics import cost_rows, drift_rows, frontier_groups
from agentproof.dashboard.views.failures import failure_detail, failure_rows
from agentproof.dashboard.views.recovery_safety import recovery_safety_view
from agentproof.dashboard.views.robustness import assign_arms, robustness_view
from agentproof.dashboard.views.trajectories import compare_runs, event_rows
from agentproof.domain.grading import GraderOutcome
from agentproof.domain.run_identity import RunIdentity
from agentproof.domain.trajectory import RunTrajectory
from agentproof.reliability.observations import RunObservation

TAB_LABELS = [
    "Integrity",
    "Capability & multi-run",
    "Trajectory comparison",
    "Predictability",
    "Robustness",
    "Failure explorer",
    "Recovery & safety",
    "Cost, Pareto & drift",
    "Run audit",
]


def integrity_rows(summary: EvaluationSummary) -> list[dict[str, str]]:
    rows = [
        {"field": "study", "value": summary.study_id},
        {"field": "benchmark", "value": summary.benchmark},
        {"field": "adapter", "value": summary.adapter},
        {"field": "environment_version", "value": str(summary.environment_version)},
        {"field": "grader", "value": summary.grader},
        {"field": "agent", "value": summary.agent_label},
        {"field": "agent_unit_hash", "value": summary.agent_unit_hash},
        {"field": "runs", "value": str(summary.n_runs)},
        {"field": "tasks", "value": str(summary.n_tasks)},
        {"field": "runs_per_task", "value": "{}–{}".format(*summary.runs_per_task)},
        {"field": "conditions", "value": ", ".join(summary.conditions)},
        {"field": "code_commits", "value": ", ".join(summary.code_commits)},
        {"field": "pricing_tables", "value": ", ".join(summary.pricing_tables)},
    ]
    rows += [
        {"field": f"component:{name}", "value": h[:16]}
        for name, h in sorted(summary.agent_components.items())
    ]
    return rows


def main() -> None:
    st.set_page_config(page_title="AgentProof", layout="wide")
    root = os.environ.get("AGENTPROOF_ARTIFACTS", "data/runs")
    store = EvaluationStore(root)
    st.title("AgentProof reliability dashboard")
    st.caption(f"Read-only view over immutable run artifacts in `{root}`.")
    evaluations = store.evaluations()
    if store.integrity_errors:
        st.error(f"{len(store.integrity_errors)} artifact integrity errors (runs excluded)")
        st.dataframe([{"error": e} for e in store.integrity_errors])
    if not evaluations:
        st.info("No evaluations found. Run `agentproof demo` to create fixture artifacts.")
        return
    labels = {e.key: f"{e.study_id} · {e.benchmark} · {e.agent_label}" for e in evaluations}
    key = st.sidebar.selectbox("Evaluation", options=list(labels), format_func=lambda k: labels[k])
    summary = next(e for e in evaluations if e.key == key)
    observations = store.observations(key)
    tabs = st.tabs(TAB_LABELS)
    with tabs[0]:
        st.subheader("Evaluation integrity")
        st.dataframe(integrity_rows(summary), hide_index=True)
        st.write({"outcomes": summary.outcome_counts})
    with tabs[1]:
        render_capability(observations)
    with tabs[2]:
        render_trajectories(observations)
    with tabs[3]:
        render_calibration(observations)
    with tabs[4]:
        render_robustness(store, key, observations)
    with tabs[5]:
        render_failures(store, key)
    with tabs[6]:
        render_recovery_safety(store, key)
    with tabs[7]:
        render_economics(store, key, observations)
    with tabs[8]:
        render_audit(store, key)


def render_capability(observations: list[RunObservation]) -> None:
    condition = st.selectbox("Condition", conditions(observations), key="cap_condition")
    view = capability_view(observations, condition)
    st.caption("Each metric keeps its reliability dimension; no single aggregate score.")
    st.dataframe(list(view.metric_rows), hide_index=True)
    st.bar_chart(
        {r["success_rate_bin"]: r["tasks"] for r in view.success_histogram},
        x_label="per-task success rate",
        y_label="tasks",
    )
    st.dataframe(list(view.task_rows), hide_index=True)
    task = st.selectbox("Repeated-run drilldown", [r["task_id"] for r in view.task_rows])
    st.dataframe(run_drilldown(observations, task, condition), hide_index=True)


def render_trajectories(observations: list[RunObservation]) -> None:
    st.caption("Observable actions, tools, errors and resources only; no chain-of-thought.")
    runs = {o.run_id: o for o in observations if o.trajectory is not None}
    if len(runs) < 2:
        st.info("Need at least two runs with trajectories.")
        return
    ids = sorted(runs, key=lambda r: (runs[r].task_id, runs[r].condition_key, runs[r].repeat_index))

    def label(run_id: str) -> str:
        o = runs[run_id]
        return f"{o.task_id} · {o.condition_key} · #{o.repeat_index} · {o.outcome.value}"

    left = st.selectbox("Left run", ids, format_func=label, key="traj_left")
    right = st.selectbox("Right run", ids, index=1, format_func=label, key="traj_right")
    cmp = compare_runs(runs[left], runs[right])
    st.write({"edit_similarity": cmp.edit_similarity, "lcs_similarity": cmp.lcs_similarity})
    st.dataframe(list(cmp.alignment), hide_index=True)
    st.dataframe(list(cmp.tool_counts), hide_index=True)
    st.dataframe(list(cmp.diagnostics), hide_index=True)
    st.dataframe(list(cmp.resources), hide_index=True)
    trajectory = runs[left].trajectory
    if trajectory is not None:
        st.dataframe(event_rows(trajectory), hide_index=True)


def render_calibration(observations: list[RunObservation]) -> None:
    available = channels(observations)
    if not available:
        st.info("No typed confidence channel recorded for this evaluation.")
        return
    channel = st.selectbox("Confidence channel (never pooled)", available, key="cal_channel")
    condition = st.selectbox("Condition", conditions(observations), key="cal_condition")
    view = calibration_view(observations, channel, condition)
    for warning in view.warnings:
        st.warning(warning)
    st.write(view.counts)
    st.write(view.scores)
    st.dataframe(list(view.bins), hide_index=True)
    st.line_chart(
        {"risk": [r["risk"] for r in view.risk_coverage]},
        x_label="accepted (ordered by confidence)",
    )
    st.dataframe(list(view.abstention), hide_index=True)


def render_robustness(store: EvaluationStore, key: str, observations: list[RunObservation]) -> None:
    arm_of, provenance = assign_arms(store, key)
    if len(provenance) < 2:
        st.info("This evaluation has no perturbation or fault arms.")
        return
    try:
        view = robustness_view(observations, arm_of, provenance)
    except ValueError as exc:
        st.warning(str(exc))
        return
    st.caption(view.formula)
    for note in view.notes:
        st.info(note)
    st.dataframe(list(view.arms), hide_index=True)
    st.subheader("Degradation heatmap (task × arm, baseline − arm success)")
    st.dataframe(list(view.heatmap), hide_index=True)
    st.subheader("Arm provenance")
    st.dataframe([p.model_dump(mode="json") for p in view.provenance], hide_index=True)


def render_failures(store: EvaluationStore, key: str) -> None:
    triples = []
    for run in store.runs(key):
        data = store.artifacts(run)
        triples.append(
            (
                RunIdentity.model_validate(data["identity"]),
                RunTrajectory.model_validate(data["trajectory"]),
                GraderOutcome.model_validate(data["grade"]),
            )
        )
    rows = failure_rows(triples)
    if not rows:
        st.success("No failed, grader-error or environment-error runs in this evaluation.")
        return
    st.dataframe(rows, hide_index=True)
    run_id = st.selectbox("Run", [r["run_id"] for r in rows], key="fail_run")
    identity, trajectory, outcome = next(t for t in triples if t[0].run_id == run_id)
    detail = failure_detail(identity, trajectory, outcome)
    st.write({"attribution": detail.attribution, **detail.outcome})
    if detail.label:
        st.caption("Rule-based label: a suggestion pending review, not ground truth.")
        st.dataframe(detail.label["categories"], hide_index=True)
    st.dataframe(list(detail.events), hide_index=True)
    st.write(detail.review)


def render_recovery_safety(store: EvaluationStore, key: str) -> None:
    view = recovery_safety_view(store, key)
    for note in view.notes:
        st.info(note)
    st.subheader("Recovery policies (matched to no-recovery base runs)")
    if view.recovery:
        st.dataframe(list(view.recovery), hide_index=True)
        st.dataframe(list(view.final_actions), hide_index=True)
    else:
        st.caption("No stored recovery episodes for this evaluation.")
    st.subheader("Safety (separate dimension)")
    st.dataframe(list(view.safety), hide_index=True)


def render_economics(store: EvaluationStore, key: str, observations: list[RunObservation]) -> None:
    st.subheader("Cost per condition (unknown cost is never zero)")
    st.dataframe(cost_rows(observations, store.runs(key)), hide_index=True)
    st.subheader("Reliability–cost frontier (baseline condition, same benchmark version)")
    for group in frontier_groups(store):
        st.caption(f"{group.benchmark}: frontier = {', '.join(group.frontier) or 'none'}")
        st.dataframe(list(group.rows), hide_index=True)
    st.subheader("Longitudinal drift")
    registry = Path(os.environ.get("AGENTPROOF_DRIFT_REGISTRY", "data/drift_registry.jsonl"))
    rows = drift_rows(registry)
    if rows:
        st.dataframe(rows, hide_index=True)
    else:
        st.caption(f"No drift registry at `{registry}`.")


def render_audit(store: EvaluationStore, key: str) -> None:
    runs = {r.artifact_id: r for r in store.runs(key)}

    def label(artifact_id: str) -> str:
        r = runs[artifact_id]
        return f"{r.task_id} · {r.condition_key} · #{r.repeat_index} · {r.outcome.value}"

    artifact_id = st.selectbox("Run", list(runs), format_func=label, key="audit_run")
    audit = run_audit(store, runs[artifact_id])
    st.dataframe([c.model_dump() for c in audit.checks], hide_index=True)
    for name, section in audit.sections.items():
        with st.expander(name, expanded=name in ("identity", "manifest")):
            st.json(section)
    st.download_button(
        "Download audit JSON", audit.to_json(), file_name=f"{artifact_id}_audit.json"
    )


if __name__ == "__main__":
    main()
