"""AgentProof command-line interface (Task 8.10).

API-free commands over immutable run artifacts. Exit codes (docs/CLI_SPEC.md):
0 success; 3 configuration/infrastructure failure; 4 artifact or
benchmark-integrity guard failure. (2 is reserved for release-gate BLOCK.)
"""

from __future__ import annotations

import json
from collections.abc import Callable
from decimal import Decimal
from pathlib import Path
from typing import Annotated, Any

import typer

app = typer.Typer(help="AgentProof reliability evaluation CLI", no_args_is_help=True)

EXIT_OK = 0
EXIT_BLOCK = 2
EXIT_INFRA = 3
EXIT_INTEGRITY = 4

OutDir = Annotated[Path, typer.Option("--out", help="Artifact root directory.")]
Benchmark = Annotated[str, typer.Option("--benchmark", help="Benchmark config YAML.")]
Study = Annotated[str, typer.Option("--study-id", help="Study id (artifact sub-directory).")]
Runs = Annotated[int, typer.Option("--runs", min=1, help="Independent runs per task.")]
Seed = Annotated[int, typer.Option("--seed", min=0, help="Base seed.")]
Agent = Annotated[
    str | None, typer.Option("--agent", help="Agent config YAML (provider must be 'mock').")
]


def _guard(fn: Callable[[], Any]) -> Any:
    from agentproof.pipeline import IntegrityError, PipelineError

    try:
        return fn()
    except IntegrityError as exc:
        typer.echo(f"integrity error: {exc}", err=True)
        raise typer.Exit(EXIT_INTEGRITY) from exc
    except PipelineError as exc:
        typer.echo(f"error: {exc}", err=True)
        raise typer.Exit(EXIT_INFRA) from exc


def _emit(payload: Any) -> None:
    typer.echo(json.dumps(payload, indent=2, sort_keys=True, default=str))


@app.callback()
def main() -> None:
    """AgentProof command-line interface."""


@app.command()
def version() -> None:
    """Print the installed AgentProof version."""
    from agentproof import __version__

    typer.echo(__version__)


@app.command("eval")
def eval_cmd(
    benchmark: Benchmark = "configs/benchmarks/synthetic.yaml",
    out: OutDir = Path("data/runs"),
    study_id: Study = "eval",
    runs: Runs = 5,
    seed: Seed = 0,
    fault: Annotated[
        list[str] | None,
        typer.Option("--fault", help="Extra fault condition kind[:target]; repeatable."),
    ] = None,
    agent: Agent = None,
    tool_cost: Annotated[
        str | None, typer.Option("--tool-cost-usd", help="Illustrative per-call tool cost.")
    ] = None,
) -> None:
    """Run a repeated-run study (baseline plus optional fault conditions)."""
    from agentproof.pipeline import run_eval

    n = _guard(
        lambda: run_eval(
            benchmark,
            out,
            study_id=study_id,
            runs=runs,
            base_seed=seed,
            faults=fault or [],
            agent_config=agent,
            tool_cost_usd=Decimal(tool_cost) if tool_cost else None,
        )
    )
    _emit({"study_id": study_id, "runs_written": n, "artifacts": str(out)})


@app.command()
def robustness(
    benchmark: Benchmark = "configs/benchmarks/synthetic.yaml",
    out: OutDir = Path("data/runs"),
    study_id: Study = "robustness",
    runs: Runs = 3,
    seed: Seed = 0,
    agent: Agent = None,
) -> None:
    """Run matched perturbation arms (format change, distractors) against a baseline."""
    from agentproof.pipeline import run_robustness

    n = _guard(
        lambda: run_robustness(
            benchmark, out, study_id=study_id, runs=runs, base_seed=seed, agent_config=agent
        )
    )
    _emit({"study_id": study_id, "runs_written": n, "artifacts": str(out)})


@app.command()
def recovery(
    benchmark: Benchmark = "configs/benchmarks/synthetic.yaml",
    out: OutDir = Path("data/runs"),
    study_id: Study = "recovery",
    policy: Annotated[
        list[str] | None, typer.Option("--policy", help="retry|replan|verifier|abstain")
    ] = None,
    runs: Runs = 3,
    seed: Seed = 0,
    fault: Annotated[str, typer.Option("--fault", help="Persistent fault kind[:target].")] = (
        "http_500"
    ),
    agent: Agent = None,
) -> None:
    """Run a matched recovery experiment (no-recovery base vs each policy)."""
    from agentproof.pipeline import run_recovery

    n = _guard(
        lambda: run_recovery(
            benchmark,
            out,
            study_id=study_id,
            policies=policy or ["retry", "verifier", "abstain"],
            runs=runs,
            base_seed=seed,
            fault=fault,
            agent_config=agent,
        )
    )
    _emit({"study_id": study_id, "runs_written": n, "artifacts": str(out)})


@app.command()
def reliability(
    out: OutDir = Path("data/runs"),
    study_id: Annotated[str | None, typer.Option("--study-id")] = None,
) -> None:
    """Print per-condition reliability metrics (each with its dimension) as JSON."""
    from agentproof.pipeline import reliability_json

    _emit(_guard(lambda: reliability_json(out, study_id)))


@app.command()
def report(
    out: OutDir = Path("data/runs"),
    report_dir: Annotated[Path, typer.Option("--report-dir")] = Path("reports"),
) -> None:
    """Write report.json and report.md from stored artifacts (no single score)."""
    from agentproof.pipeline import build_report

    path = _guard(lambda: build_report(out, report_dir))
    _emit({"report": str(path)})


@app.command()
def demo(
    out: Annotated[Path, typer.Option("--out")] = Path("data/demo"),
    runs: Runs = 3,
) -> None:
    """API-free end-to-end demo producing dashboard-ready artifacts."""
    from agentproof.pipeline import run_demo

    result = _guard(lambda: run_demo(out, runs=runs))
    _emit(result)
    typer.echo(
        f"Open the dashboard: AGENTPROOF_ARTIFACTS={out / 'runs'} "
        f"AGENTPROOF_DRIFT_REGISTRY={out / 'drift_registry.jsonl'} "
        "streamlit run src/agentproof/dashboard/app.py",
        err=True,
    )


@app.command("release-audit")
def release_audit(
    root: Annotated[Path, typer.Option("--root", help="Repository root.")] = Path("."),
) -> None:
    """Audit tracked files for secrets, hidden answers, private data, license, claims."""
    from agentproof.release_audit import run_release_audit, summary

    audit = run_release_audit(root.resolve())
    _emit(summary(audit))
    if not audit.passed:
        raise typer.Exit(EXIT_INTEGRITY)


@app.command()
def dashboard(out: OutDir = Path("data/runs")) -> None:
    """Print the command that opens the read-only dashboard over an artifact root."""
    typer.echo(f"AGENTPROOF_ARTIFACTS={out} streamlit run src/agentproof/dashboard/app.py")


if __name__ == "__main__":
    app()
