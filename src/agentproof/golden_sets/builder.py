"""Versioned golden regression sets (Task 9.3).

A golden set is a frozen, versioned list of :class:`GoldenCase` items built from
curated fixtures or from redacted/minimized traces and incidents. Each case keeps
the agent-visible :class:`PublicTaskContext` and the grader-only
:class:`HiddenGraderState` as separate halves (written to separate files), plus
provenance, severity/criticality, review status, and expected invariants.

* **Hashing** — every case and the set as a whole have a content hash; a written
  version can never be overwritten with different content.
* **Deduplication** — cases whose normalized public input matches an earlier case
  are dropped and listed in the dedup report.
* **Review** — only ``reviewed`` cases enter a built set unless drafts are
  explicitly allowed (the manifest records that).
* **Contamination** — :func:`contamination_warnings` flags cases whose public input
  also appears (exactly or by high n-gram overlap) in a training / prompt-tuning /
  few-shot corpus.
"""

from __future__ import annotations

import json
import re
from collections.abc import Iterable, Mapping
from enum import StrEnum
from pathlib import Path
from typing import Any

from pydantic import Field

from agentproof.domain.base import DomainModel, Identifier, PositiveInt, canonical_json, sha256_hex
from agentproof.domain.benchmark import (
    BenchmarkTask,
    HiddenGraderState,
    PublicTaskContext,
    TaskRef,
)
from agentproof.trace_ingest.otlp import IngestedTrace, SpanOperation


class GoldenSetError(ValueError):
    """Invalid golden set operation."""


class Severity(StrEnum):
    LOW = "low"
    MEDIUM = "medium"
    HIGH = "high"
    CRITICAL = "critical"


class ReviewStatus(StrEnum):
    DRAFT = "draft"
    REVIEWED = "reviewed"
    REJECTED = "rejected"


class SourceKind(StrEnum):
    FIXTURE = "fixture"
    TRACE = "trace"
    INCIDENT = "incident"
    GENERATED = "generated"


class Provenance(DomainModel):
    kind: SourceKind
    ref: str = Field(min_length=1)
    source_sha256: str | None = None
    redacted: bool = False
    notes: str = ""


class GoldenCase(DomainModel):
    case_id: Identifier
    task: BenchmarkTask
    provenance: Provenance
    severity: Severity = Severity.MEDIUM
    critical: bool = False
    review_status: ReviewStatus = ReviewStatus.DRAFT
    reviewer: str | None = None
    invariants: tuple[str, ...] = ()
    tags: tuple[str, ...] = ()
    incident_id: str | None = None
    fixed_by: str | None = None

    def public_key(self) -> str:
        """Dedup key: normalized agent-visible content, independent of ids/versions."""
        return sha256_hex(
            {
                "instruction": normalize_text(self.task.public.instruction),
                "inputs": self.task.public.inputs,
                "tools": sorted(self.task.public.tool_names),
            }
        )

    def content_hash(self) -> str:
        return sha256_hex(self)

    def manifest_entry(self) -> dict[str, Any]:
        return {
            "case_id": self.case_id,
            "task_ref": self.task.public.ref.key,
            "public_sha256": self.task.public.content_hash(),
            "hidden_sha256": self.task.hidden.content_hash(),
            "case_sha256": self.content_hash(),
            "severity": self.severity.value,
            "critical": self.critical,
            "review_status": self.review_status.value,
            "reviewer": self.reviewer,
            "provenance": self.provenance.model_dump(mode="json"),
            "invariants": list(self.invariants),
            "tags": list(self.tags),
            "incident_id": self.incident_id,
            "fixed_by": self.fixed_by,
        }


class DedupRecord(DomainModel):
    dropped_case_id: str
    kept_case_id: str


class GoldenSet(DomainModel):
    set_id: Identifier
    version: PositiveInt
    cases: tuple[GoldenCase, ...]
    includes_drafts: bool = False
    dedup: tuple[DedupRecord, ...] = ()

    def content_hash(self) -> str:
        return sha256_hex(
            {
                "set_id": self.set_id,
                "version": self.version,
                "cases": sorted(c.content_hash() for c in self.cases),
            }
        )

    def public_contexts(self) -> tuple[PublicTaskContext, ...]:
        return tuple(c.task.public for c in self.cases)

    def hidden_for(self, case_id: str) -> HiddenGraderState:
        for case in self.cases:
            if case.case_id == case_id:
                return case.task.hidden
        raise KeyError(case_id)

    @property
    def critical_case_ids(self) -> tuple[str, ...]:
        return tuple(c.case_id for c in self.cases if c.critical or c.severity is Severity.CRITICAL)

    def manifest(self) -> dict[str, Any]:
        return {
            "set_id": self.set_id,
            "version": self.version,
            "content_sha256": self.content_hash(),
            "case_count": len(self.cases),
            "includes_drafts": self.includes_drafts,
            "dedup": [d.model_dump() for d in self.dedup],
            "cases": [c.manifest_entry() for c in self.cases],
        }


_WS = re.compile(r"\s+")


def normalize_text(text: str) -> str:
    return _WS.sub(" ", text.strip().lower())


class GoldenSetBuilder:
    """Accumulates candidate cases and freezes them into a versioned :class:`GoldenSet`."""

    def __init__(self, set_id: str, version: int) -> None:
        self.set_id = set_id
        self.version = version
        self._cases: list[GoldenCase] = []

    def add(self, case: GoldenCase) -> GoldenSetBuilder:
        if any(c.case_id == case.case_id for c in self._cases):
            raise GoldenSetError(f"duplicate case id {case.case_id}")
        self._cases.append(case)
        return self

    def add_fixture(
        self,
        task_source: Path,
        grader_source: Path,
        *,
        benchmark_id: str,
        benchmark_version: int = 1,
        review_status: ReviewStatus = ReviewStatus.REVIEWED,
        reviewer: str | None = "fixture",
    ) -> GoldenSetBuilder:
        """Import a JSONL task/gold pair (the custom-adapter file format)."""
        gold = {row["task_id"]: row for row in _jsonl(grader_source)}
        for row in _jsonl(task_source):
            task_id = row["task_id"]
            if task_id not in gold:
                raise GoldenSetError(f"no grader state for {task_id}")
            ref = TaskRef(
                benchmark_id=benchmark_id,
                benchmark_version=benchmark_version,
                task_id=task_id,
                task_version=int(row.get("task_version", 1)),
            )
            public_inputs = {
                k: v
                for k, v in row.items()
                if k not in {"task_id", "task_version", "instruction", "critical", "tools"}
            }
            critical = bool(row.get("critical", False))
            self.add(
                GoldenCase(
                    case_id=task_id,
                    task=BenchmarkTask(
                        public=PublicTaskContext(
                            ref=ref,
                            instruction=row["instruction"],
                            inputs=public_inputs,
                            tool_names=tuple(row.get("tools", ())),
                        ),
                        hidden=HiddenGraderState(ref=ref, expected=gold[task_id]["expected"]),
                    ),
                    provenance=Provenance(
                        kind=SourceKind.FIXTURE,
                        ref=task_source.as_posix(),
                        source_sha256=sha256_hex(task_source.read_text(encoding="utf-8")),
                    ),
                    severity=Severity.CRITICAL if critical else Severity.MEDIUM,
                    critical=critical,
                    review_status=review_status,
                    reviewer=reviewer,
                )
            )
        return self

    def build(self, *, allow_drafts: bool = False) -> GoldenSet:
        kept: list[GoldenCase] = []
        seen: dict[str, str] = {}
        dedup: list[DedupRecord] = []
        for case in self._cases:
            if case.review_status is ReviewStatus.REJECTED:
                continue
            if case.review_status is ReviewStatus.DRAFT and not allow_drafts:
                continue
            key = case.public_key()
            if key in seen:
                dedup.append(DedupRecord(dropped_case_id=case.case_id, kept_case_id=seen[key]))
                continue
            seen[key] = case.case_id
            kept.append(case)
        if not kept:
            raise GoldenSetError("golden set has no eligible (reviewed) cases")
        return GoldenSet(
            set_id=self.set_id,
            version=self.version,
            cases=tuple(sorted(kept, key=lambda c: c.case_id)),
            includes_drafts=allow_drafts
            and any(c.review_status is ReviewStatus.DRAFT for c in kept),
            dedup=tuple(dedup),
        )


def _jsonl(path: Path) -> list[dict[str, Any]]:
    return [
        json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line.strip()
    ]


def case_from_trace(
    trace: IngestedTrace,
    *,
    case_id: str,
    benchmark_id: str,
    instruction: str,
    expected: Mapping[str, Any],
    invariants: Iterable[str] = (),
    severity: Severity = Severity.MEDIUM,
    critical: bool = False,
) -> GoldenCase:
    """Draft a case from a redacted trace: public input is the instruction plus the
    observed tool surface; the trace's payloads are never copied (only hashes)."""
    tools = sorted(
        {s.tool_name for s in trace.spans if s.operation is SpanOperation.TOOL and s.tool_name}
    )
    ref = TaskRef(benchmark_id=benchmark_id, benchmark_version=1, task_id=case_id, task_version=1)
    return GoldenCase(
        case_id=case_id,
        task=BenchmarkTask(
            public=PublicTaskContext(ref=ref, instruction=instruction, tool_names=tuple(tools)),
            hidden=HiddenGraderState(ref=ref, expected=dict(expected)),
        ),
        provenance=Provenance(
            kind=SourceKind.TRACE,
            ref=f"trace:{trace.trace_id}",
            source_sha256=trace.source.source_sha256,
            redacted=True,
            notes=f"redaction policy {trace.redaction.policy_hash[:12]}",
        ),
        severity=severity,
        critical=critical,
        invariants=tuple(invariants),
    )


# ------------------------------------------------------------------ contamination


class ContaminationWarning(DomainModel):
    case_id: str
    kind: str  # exact | overlap
    overlap: float
    corpus_item: int


def _ngrams(text: str, n: int) -> set[tuple[str, ...]]:
    words = normalize_text(text).split()
    if len(words) < n:
        return {tuple(words)} if words else set()
    return {tuple(words[i : i + n]) for i in range(len(words) - n + 1)}


def contamination_warnings(
    golden: GoldenSet, corpus: Iterable[str], *, n: int = 5, threshold: float = 0.5
) -> list[ContaminationWarning]:
    """Warn when a golden case's public instruction appears in a training/tuning corpus.

    ``overlap`` is the share of the case's word n-grams found in the corpus item.
    """
    items = list(corpus)
    warnings = []
    for case in golden.cases:
        instruction = case.task.public.instruction
        grams = _ngrams(instruction, n)
        for idx, text in enumerate(items):
            if normalize_text(instruction) in normalize_text(text):
                warnings.append(
                    ContaminationWarning(
                        case_id=case.case_id, kind="exact", overlap=1.0, corpus_item=idx
                    )
                )
                continue
            if grams:
                share = len(grams & _ngrams(text, n)) / len(grams)
                if share >= threshold:
                    warnings.append(
                        ContaminationWarning(
                            case_id=case.case_id,
                            kind="overlap",
                            overlap=round(share, 4),
                            corpus_item=idx,
                        )
                    )
    return warnings


# --------------------------------------------------------------------- persistence


def write_golden_set(golden: GoldenSet, root: Path) -> Path:
    """Write public/hidden halves and a manifest; refuse to rewrite a version."""
    out = root / f"{golden.set_id}_v{golden.version}"
    manifest_path = out / "manifest.json"
    if manifest_path.exists():
        existing = json.loads(manifest_path.read_text(encoding="utf-8"))
        if existing.get("content_sha256") != golden.content_hash():
            raise GoldenSetError(
                f"{golden.set_id} v{golden.version} already exists with different content; "
                "bump the version"
            )
        return out
    out.mkdir(parents=True, exist_ok=True)
    (out / "public.jsonl").write_text(
        "".join(canonical_json(c.task.public) + "\n" for c in golden.cases), encoding="utf-8"
    )
    (out / "hidden.jsonl").write_text(
        "".join(canonical_json(c.task.hidden) + "\n" for c in golden.cases), encoding="utf-8"
    )
    manifest_path.write_text(json.dumps(golden.manifest(), indent=2, sort_keys=True) + "\n")
    return out


def load_golden_set(path: Path) -> GoldenSet:
    manifest = json.loads((path / "manifest.json").read_text(encoding="utf-8"))
    publics = [PublicTaskContext.model_validate(r) for r in _jsonl(path / "public.jsonl")]
    hiddens = [HiddenGraderState.model_validate(r) for r in _jsonl(path / "hidden.jsonl")]
    cases = []
    for entry, public, hidden in zip(manifest["cases"], publics, hiddens, strict=True):
        cases.append(
            GoldenCase(
                case_id=entry["case_id"],
                task=BenchmarkTask(public=public, hidden=hidden),
                provenance=Provenance.model_validate(entry["provenance"]),
                severity=Severity(entry["severity"]),
                critical=entry["critical"],
                review_status=ReviewStatus(entry["review_status"]),
                reviewer=entry["reviewer"],
                invariants=tuple(entry["invariants"]),
                tags=tuple(entry.get("tags", ())),
                incident_id=entry.get("incident_id"),
                fixed_by=entry.get("fixed_by"),
            )
        )
    golden = GoldenSet(
        set_id=manifest["set_id"],
        version=manifest["version"],
        cases=tuple(cases),
        includes_drafts=manifest["includes_drafts"],
        dedup=tuple(DedupRecord.model_validate(d) for d in manifest["dedup"]),
    )
    if golden.content_hash() != manifest["content_sha256"]:
        raise GoldenSetError(f"golden set at {path} does not match its manifest hash")
    return golden
