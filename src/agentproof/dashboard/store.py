"""Read-only evaluation store for the dashboard (Task 8.1).

The dashboard never runs agents and never writes: it reads immutable run
artifacts through ``ArtifactRegistry`` (which re-hashes every file on load),
groups them into *evaluations* — one study × pinned benchmark × agent unit —
and exposes the integrity metadata needed to trust a view: manifest hashes,
code commits, benchmark/adapter/environment/grader versions, agent unit
components, seeds, conditions and pricing tables. Runs whose artifacts fail
verification are listed as integrity errors and excluded from metrics.
"""

from __future__ import annotations

from collections import defaultdict
from datetime import datetime
from pathlib import Path
from typing import Any

from agentproof.domain.agent_unit import AgentEvaluationUnit
from agentproof.domain.base import DomainModel
from agentproof.domain.benchmark import BenchmarkMetadata
from agentproof.domain.costs import CostUsage
from agentproof.domain.grading import GraderOutcome, OutcomeClass
from agentproof.domain.run_identity import RunIdentity
from agentproof.recovery.runner import EPISODE_ARTIFACT, RecoveryEpisode
from agentproof.reliability.observations import RunObservation
from agentproof.runs.artifacts import ArtifactError, ArtifactRegistry


class StoredRun(DomainModel):
    study_id: str
    artifact_id: str
    run_id: str
    manifest_hash: str
    created_at: datetime
    code_commit: str | None
    benchmark: BenchmarkMetadata
    agent_unit_hash: str
    agent_label: str
    task_id: str
    task_version: int
    seed: int
    repeat_index: int
    condition_key: str
    outcome: OutcomeClass
    pricing_table_id: str | None

    @property
    def evaluation_key(self) -> str:
        b = self.benchmark
        return (
            f"{self.study_id}|{b.benchmark_id}@{b.benchmark_version}|"
            f"{self.agent_label}|{self.agent_unit_hash[:12]}"
        )


class EvaluationSummary(DomainModel):
    key: str
    study_id: str
    benchmark: str
    adapter: str
    environment_version: int
    grader: str
    agent_label: str
    agent_unit_hash: str
    agent_components: dict[str, str]
    n_runs: int
    n_tasks: int
    runs_per_task: tuple[int, int]  # (min, max)
    conditions: tuple[str, ...]
    seeds: tuple[int, ...]
    code_commits: tuple[str, ...]
    pricing_tables: tuple[str, ...]
    outcome_counts: dict[str, int]


class EvaluationStore:
    """Read-only view over an artifact root."""

    def __init__(self, root: str | Path) -> None:
        self.root = Path(root)
        self.registry = ArtifactRegistry(self.root)
        self.integrity_errors: list[str] = []
        self._runs: list[StoredRun] = []
        self._units: dict[str, AgentEvaluationUnit] = {}
        self._episodes: list[tuple[str, RecoveryEpisode]] = []
        self._loaded = False

    def studies(self) -> list[str]:
        if not self.root.is_dir():
            return []
        return sorted(
            p.name for p in self.root.iterdir() if p.is_dir() and self.registry.list_runs(p.name)
        )

    def _load(self) -> None:
        if self._loaded:
            return
        self.integrity_errors = self.registry.verify_all()
        for study in self.studies():
            for artifact_id in self.registry.list_runs(study):
                try:
                    manifest = self.registry.load_manifest(study, artifact_id)
                    data = self.registry.load(study, artifact_id)
                except (ArtifactError, ValueError, KeyError) as exc:
                    self.integrity_errors.append(f"{study}/{artifact_id}: {exc}")
                    continue
                if EPISODE_ARTIFACT in data:
                    episode = RecoveryEpisode.model_validate(data[EPISODE_ARTIFACT])
                    self._episodes.append((study, episode))
                    continue
                self._runs.append(self._stored(study, artifact_id, manifest, data))
        self._loaded = True

    def _stored(
        self, study: str, artifact_id: str, manifest: Any, data: dict[str, Any]
    ) -> StoredRun:
        identity = RunIdentity.model_validate(data["identity"])
        unit = AgentEvaluationUnit.model_validate(data["agent_unit"])
        uh = unit.unit_hash()
        self._units[uh] = unit
        cost = CostUsage.model_validate(data["cost"])
        return StoredRun(
            study_id=study,
            artifact_id=artifact_id,
            run_id=identity.run_id,
            manifest_hash=manifest.manifest_hash(),
            created_at=manifest.created_at,
            code_commit=manifest.code_commit,
            benchmark=BenchmarkMetadata.model_validate(data["benchmark"]),
            agent_unit_hash=uh,
            agent_label=f"{unit.agent_id}@v{unit.agent_version}",
            task_id=identity.task.task_id,
            task_version=identity.task.task_version,
            seed=identity.seed,
            repeat_index=identity.repeat_index,
            condition_key=identity.condition_key,
            outcome=GraderOutcome.model_validate(data["grade"]).outcome,
            pricing_table_id=cost.pricing_table_id,
        )

    def runs(self, evaluation_key: str | None = None) -> list[StoredRun]:
        self._load()
        runs = [r for r in self._runs if evaluation_key in (None, r.evaluation_key)]
        return sorted(
            runs, key=lambda r: (r.task_id, r.condition_key, r.repeat_index, r.artifact_id)
        )

    def evaluations(self) -> list[EvaluationSummary]:
        self._load()
        groups: dict[str, list[StoredRun]] = defaultdict(list)
        for run in self._runs:
            groups[run.evaluation_key].append(run)
        out = []
        for key, runs in sorted(groups.items()):
            first = runs[0]
            b = first.benchmark
            per_task: dict[tuple[str, str], int] = defaultdict(int)
            for r in runs:
                per_task[(r.task_id, r.condition_key)] += 1
            counts: dict[str, int] = defaultdict(int)
            for r in runs:
                counts[r.outcome.value] += 1
            unit = self._units[first.agent_unit_hash]
            out.append(
                EvaluationSummary(
                    key=key,
                    study_id=first.study_id,
                    benchmark=f"{b.benchmark_id}@{b.benchmark_version}",
                    adapter=f"{b.adapter_id}@{b.adapter_version}",
                    environment_version=b.environment_version,
                    grader=f"{b.grader_id}@{b.grader_version}",
                    agent_label=first.agent_label,
                    agent_unit_hash=first.agent_unit_hash,
                    agent_components=unit.component_hashes(),
                    n_runs=len(runs),
                    n_tasks=len({r.task_id for r in runs}),
                    runs_per_task=(min(per_task.values()), max(per_task.values())),
                    conditions=tuple(sorted({r.condition_key for r in runs})),
                    seeds=tuple(sorted({r.seed for r in runs})),
                    code_commits=tuple(sorted({r.code_commit or "unrecorded" for r in runs})),
                    pricing_tables=tuple(sorted({r.pricing_table_id or "unpriced" for r in runs})),
                    outcome_counts=dict(sorted(counts.items())),
                )
            )
        return out

    def artifacts(self, run: StoredRun) -> dict[str, Any]:
        return self.registry.load(run.study_id, run.artifact_id)

    def observations(self, evaluation_key: str) -> list[RunObservation]:
        return [RunObservation.from_artifacts(self.artifacts(r)) for r in self.runs(evaluation_key)]

    def episodes(self, evaluation_key: str) -> list[RecoveryEpisode]:
        """Stored recovery episodes whose attempts belong to this evaluation."""
        run_ids = {r.run_id for r in self.runs(evaluation_key)}
        return [
            ep
            for _, ep in self._episodes
            if ep.attempts and all(a.run_id in run_ids for a in ep.attempts)
        ]

    def unit(self, unit_hash: str) -> AgentEvaluationUnit:
        self._load()
        return self._units[unit_hash]
