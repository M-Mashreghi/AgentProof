"""Immutable run artifact registry.

Layout (one directory per run, written once)::

    <root>/<study_id>/<run_id>/
        <name>.json ...        # e.g. identity, trajectory, grade, cost
        manifest.json          # sha256 of every artifact + manifest hash

Rules:

* a run directory is written atomically (staged in a temp dir, then renamed)
  and never overwritten; writing the same run id twice raises;
* artifact files are canonical JSON and made read-only;
* ``load`` re-hashes every file and fails if anything was modified, added, or
  removed after the run was recorded. Reporting reads artifacts only through
  ``load``.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
import stat
import tempfile
from collections.abc import Mapping
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from pydantic import BaseModel, Field

from agentproof.domain.base import DomainModel, Identifier, canonical_json

MANIFEST = "manifest.json"
ARTIFACT_NAME_RE = re.compile(r"^[a-z][a-z0-9_]*$")
LAYOUT_VERSION = 1


class ArtifactError(RuntimeError):
    """A run artifact is missing, duplicated, or failed integrity checks."""


class ArtifactManifest(DomainModel):
    layout_version: int = LAYOUT_VERSION
    study_id: Identifier
    run_id: Identifier
    created_at: datetime
    files: dict[str, str] = Field(min_length=1)  # file name -> sha256
    code_commit: str | None = None

    def manifest_hash(self) -> str:
        return hashlib.sha256(canonical_json(self).encode("utf-8")).hexdigest()


def _sha256(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _encode(value: BaseModel | Mapping[str, Any] | list[Any]) -> bytes:
    if isinstance(value, BaseModel):
        value = value.model_dump(mode="json")
    return (canonical_json(value) + "\n").encode("utf-8")


class ArtifactRegistry:
    def __init__(self, root: str | Path) -> None:
        self.root = Path(root)

    def run_dir(self, study_id: str, run_id: str) -> Path:
        return self.root / study_id / run_id

    def exists(self, study_id: str, run_id: str) -> bool:
        return (self.run_dir(study_id, run_id) / MANIFEST).exists()

    def write_run(
        self,
        study_id: str,
        run_id: str,
        artifacts: Mapping[str, BaseModel | Mapping[str, Any] | list[Any]],
        *,
        code_commit: str | None = None,
        created_at: datetime | None = None,
    ) -> ArtifactManifest:
        if not artifacts:
            raise ArtifactError("a run needs at least one artifact")
        for name in artifacts:
            if not ARTIFACT_NAME_RE.match(name) or name == "manifest":
                raise ArtifactError(f"invalid artifact name {name!r}")
        target = self.run_dir(study_id, run_id)
        if target.exists():
            raise ArtifactError(
                f"run {study_id}/{run_id} already recorded; artifacts are immutable"
            )
        target.parent.mkdir(parents=True, exist_ok=True)
        files: dict[str, str] = {}
        staging = Path(tempfile.mkdtemp(prefix=f".{run_id}.", dir=target.parent))
        try:
            for name, value in sorted(artifacts.items()):
                data = _encode(value)
                (staging / f"{name}.json").write_bytes(data)
                files[f"{name}.json"] = _sha256(data)
            manifest = ArtifactManifest(
                study_id=study_id,
                run_id=run_id,
                created_at=created_at or datetime.now(UTC),
                files=files,
                code_commit=code_commit,
            )
            payload = {
                "manifest": manifest.model_dump(mode="json"),
                "hash": manifest.manifest_hash(),
            }
            (staging / MANIFEST).write_bytes(_encode(payload))
            for path in staging.iterdir():
                path.chmod(stat.S_IRUSR | stat.S_IRGRP | stat.S_IROTH)
            os.rename(staging, target)
        except BaseException:
            shutil.rmtree(staging, ignore_errors=True)
            raise
        return manifest

    def load_manifest(self, study_id: str, run_id: str) -> ArtifactManifest:
        folder = self.run_dir(study_id, run_id)
        path = folder / MANIFEST
        if not path.exists():
            raise ArtifactError(f"run {study_id}/{run_id} not found")
        stored = json.loads(path.read_text(encoding="utf-8"))
        manifest = ArtifactManifest.model_validate(stored["manifest"])
        if manifest.manifest_hash() != stored["hash"]:
            raise ArtifactError(f"manifest of {study_id}/{run_id} was modified")
        present = {p.name for p in folder.iterdir()} - {MANIFEST}
        if present != set(manifest.files):
            raise ArtifactError(
                f"run {study_id}/{run_id} files changed: "
                f"extra={sorted(present - set(manifest.files))} "
                f"missing={sorted(set(manifest.files) - present)}"
            )
        for name, digest in manifest.files.items():
            if _sha256((folder / name).read_bytes()) != digest:
                raise ArtifactError(f"artifact {study_id}/{run_id}/{name} was modified")
        return manifest

    def load(self, study_id: str, run_id: str) -> dict[str, Any]:
        """Verified artifacts of one run, keyed by artifact name."""
        manifest = self.load_manifest(study_id, run_id)
        folder = self.run_dir(study_id, run_id)
        return {
            name.removesuffix(".json"): json.loads((folder / name).read_text(encoding="utf-8"))
            for name in sorted(manifest.files)
        }

    def list_runs(self, study_id: str) -> list[str]:
        folder = self.root / study_id
        if not folder.is_dir():
            return []
        return sorted(p.name for p in folder.iterdir() if (p / MANIFEST).exists())

    def verify_all(self) -> list[str]:
        """Integrity errors across every recorded run (empty when clean)."""
        errors: list[str] = []
        if not self.root.is_dir():
            return errors
        for study in sorted(p for p in self.root.iterdir() if p.is_dir()):
            for run in sorted(p for p in study.iterdir() if p.is_dir()):
                if run.name.startswith("."):
                    errors.append(f"incomplete staging directory {study.name}/{run.name}")
                    continue
                try:
                    self.load_manifest(study.name, run.name)
                except (ArtifactError, ValueError, KeyError) as exc:
                    errors.append(str(exc))
        return errors
